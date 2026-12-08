"""Authenticated V2 web app and single supervised worker."""

import asyncio
import hmac
import json
import logging
import os
import re
import secrets
import time
from contextlib import suppress
from pathlib import Path
from string import Template
from urllib.parse import urlencode, urlsplit

import aiohttp
from aiohttp import web

from paperdesk.ledger import Ledger
from paperdesk.model import Model
from paperdesk.strategy import (
    FEE, FEATURES, HOLD, HOUR, MAX_ALLOCATION, MAX_POSITIONS, RISK_FRACTION, SLIPPAGE, START_CASH, SYMBOLS, sell_rate,
)
from paperdesk.worker import Desk, run_worker, timestamp

HERE = Path(__file__).parent
SESSION = "paperdesk_session"
TEN_HOURS = 36000
PAGES = {
    "/": ("Overview", "overview"),
    "/trade-desk": ("Trade desk", "trade-desk"),
    "/positions": ("Positions", "positions"),
    "/history": ("Trades", "history"),
    "/analytics": ("Analytics", "analytics"),
    "/strategy": ("Strategy", "strategy"),
    "/experiments": ("Experiments", "experiments"),
    "/logs": ("Logs", "logs"),
    "/terms": ("Glossary", "terms"),
}
ASSETS = {"/style.css", "/desk.js", "/charts.js"}
PUBLIC = {"/health", "/ready", "/login", *ASSETS}
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                               "base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    # Native form posts need to retain their Origin for same-origin validation.
    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cache-Control": "no-store",
}


def page_target(path, symbol):
    if isinstance(path, str) and path in PAGES:
        if path == "/trade-desk" and symbol in SYMBOLS:
            return path + "?" + urlencode({"symbol": symbol})
        return path
    return "/"


class Dashboard:
    def __init__(self, desk, token, origin, backup_configured):
        if len(token) < 32 or len(token) > 256:
            raise ValueError("DASHBOARD_TOKEN must contain 32–256 characters")
        parsed = urlsplit(origin)
        local = parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1")
        if not (parsed.scheme == "https" and parsed.hostname or local) or parsed.path or parsed.username:
            raise ValueError("Origin must be HTTPS or a local testing address")
        self.desk = desk
        self.db = desk.ledger.db
        self.token = token.encode()
        self.origin = origin
        self.secure_cookie = not local
        self.sessions = {}
        self.attempts = []
        self.backup_configured = backup_configured
        frame = Template((HERE / "desk.html").read_text(encoding="utf-8"))
        self.sign_in = Template((HERE / "login.html").read_text(encoding="utf-8"))
        self.pages = {}
        for path, (title, name) in PAGES.items():
            links = []
            for url, (label, _) in PAGES.items():
                current = ' aria-current="page"' if url == path else ""
                links.append(f'<a href="{url}"{current}>{label}</a>')
            content = (HERE / "pages" / f"{name}.html").read_text(encoding="utf-8")
            self.pages[path] = frame.substitute(title=title, links="".join(links), content=content)

    def app(self):
        application = web.Application(middlewares=[self.authorize], client_max_size=4096)
        application.on_response_prepare.append(self.prepare_headers)
        application.add_routes([
            web.get("/login", self.login_page), web.post("/login", self.login),
            web.post("/logout", self.logout), web.get("/health", self.health), web.get("/ready", self.ready),
            web.get("/api/status", self.status), web.post("/api/control", self.control),
            web.get("/api/candles", self.candles), web.get("/api/activity", self.activity),
            web.get("/backup", self.backup),
        ])
        application.add_routes(web.get(path, self.page) for path in PAGES)
        application.add_routes(web.get(path, self.asset) for path in ASSETS)
        return application

    async def prepare_headers(self, request, response):
        response.headers.update(SECURITY_HEADERS)
        if self.secure_cookie:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"

    @web.middleware
    async def authorize(self, request, handler):
        if request.method == "POST" and request.headers.get("Origin") != self.origin:
            raise web.HTTPForbidden(text="Request origin could not be verified")
        if request.path not in PUBLIC and not self.authenticated(request):
            if request.path in PAGES:
                if request.path == "/":
                    raise web.HTTPSeeOther("/login")
                params = {"next": request.path}
                symbol = request.query.get("symbol")
                if request.path == "/trade-desk" and symbol in SYMBOLS:
                    params["symbol"] = symbol
                raise web.HTTPSeeOther("/login?" + urlencode(params))
            raise web.HTTPUnauthorized()
        return await handler(request)

    def authenticated(self, request):
        session = request.cookies.get(SESSION, "")
        if self.sessions.get(session, 0) > time.monotonic():
            return True
        bearer = request.headers.get("Authorization", "")
        return bearer.startswith("Bearer ") and hmac.compare_digest(bearer[7:].encode(), self.token)

    async def health(self, request):
        return web.json_response({"status": "up", "execution": "paper"})

    async def ready(self, request):
        account = self.db.execute("select heartbeat, feed from account where id=1").fetchone()
        ready = bool(account["heartbeat"] and timestamp() - account["heartbeat"] < 180_000
                     and account["feed"] == "Current")
        return web.json_response({"status": "ready" if ready else "waiting"}, status=200 if ready else 503)

    async def asset(self, request):
        return web.FileResponse(HERE / request.path.lstrip("/"))

    async def page(self, request):
        return web.Response(text=self.pages[request.path], content_type="text/html")

    async def login_page(self, request):
        destination = request.query.get("next")
        destination = destination if destination in PAGES else "/"
        symbol = request.query.get("symbol")
        symbol = symbol if destination == "/trade-desk" and symbol in SYMBOLS else ""
        if self.authenticated(request):
            raise web.HTTPSeeOther(page_target(destination, symbol))
        return web.Response(text=self.sign_in.substitute(destination=destination, symbol=symbol), content_type="text/html")

    async def login(self, request):
        now = time.monotonic()
        self.attempts = [attempt for attempt in self.attempts if now - attempt < 60]
        if len(self.attempts) >= 12:
            raise web.HTTPTooManyRequests(text="Wait a minute before trying again", headers={"Retry-After": "60"})
        self.attempts.append(now)
        form = await request.post()
        key = form.get("token")
        if not isinstance(key, str) or not hmac.compare_digest(key.encode(), self.token):
            raise web.HTTPUnauthorized(text="Invalid access key")
        self.attempts.clear()
        self.sessions = {key: expires for key, expires in self.sessions.items() if expires > now}
        if len(self.sessions) >= 64:
            self.sessions.pop(next(iter(self.sessions)))
        session = secrets.token_urlsafe(32)
        self.sessions[session] = now + TEN_HOURS
        response = web.HTTPSeeOther(page_target(form.get("next"), form.get("symbol")))
        response.set_cookie(SESSION, session, max_age=TEN_HOURS, httponly=True,
                            samesite="Strict", secure=self.secure_cookie, path="/")
        raise response

    async def logout(self, request):
        self.sessions.pop(request.cookies.get(SESSION, ""), None)
        response = web.HTTPSeeOther("/login")
        response.del_cookie(SESSION, path="/")
        raise response

    async def status(self, request):
        account = dict(self.db.execute("select * from account").fetchone())
        positions = [dict(r) for r in self.db.execute("select * from positions order by symbol")]
        trades = [dict(r) for r in self.db.execute("select * from trades order by id desc limit 40")]
        breakdown = [dict(r) for r in self.db.execute(
            """select symbol,count(*) trades,sum(pnl) pnl,sum(case when pnl>0 then 1 else 0 end) wins
               from trades group by symbol order by trades desc, symbol""")]
        signals = []
        for row in self.db.execute("select * from signals where bar=? order by score desc, symbol",
                                   (account["last_bar"],)):
            item = dict(row)
            item["features"] = dict(zip(FEATURES, json.loads(item["features"]))) if item["features"] else {}
            signals.append(item)
        wins, losses, ct, correct = self.db.execute(
            """select coalesce(sum(case when pnl>0 then pnl else 0 end),0),
               -coalesce(sum(case when pnl<0 then pnl else 0 end),0),count(*),
               coalesce(sum(case when pnl>0 then 1 else 0 end),0) from trades""").fetchone()
        series = self.db.execute("select closed, pnl from trades order by closed, id").fetchall()
        balance = START_CASH
        curve = [[series[0][0] - HOUR if series else timestamp(), balance]]
        for row in series:
            balance += row["pnl"]
            curve.append([row["closed"], balance])
        value = account["cash"] + sum(p["units"] * p["mark"] * sell_rate() for p in positions)
        return web.json_response({
            "market": self.desk.market, "symbols": len(SYMBOLS), "account": account,
            "equity": value, "equity_curve": curve[-240:], "start_cash": START_CASH,
            "pnl": wins - losses, "closed_count": ct, "win_rate": correct / ct if ct else None,
            "profit_factor": wins / losses if losses else None,
            "positions": positions, "trades": trades, "signals": signals,
            "backup_configured": self.backup_configured,
            "research": self.desk.research, "model": self.desk.model.document["label"],
            "breakdown": breakdown, "markets": SYMBOLS,
            "policy": {"threshold": self.desk.model.threshold, "hold": HOLD, "positions": MAX_POSITIONS,
                       "allocation": MAX_ALLOCATION, "risk": RISK_FRACTION, "fee": FEE, "slippage": SLIPPAGE},
        })

    async def candles(self, request):
        symbol = request.query.get("symbol", "")
        if symbol not in SYMBOLS:
            raise web.HTTPBadRequest(text="Unknown market")
        bars = self.desk.completed_candles.get(symbol, ())
        return web.json_response({
            "symbol": symbol,
            "bars": [[b.time, b.open, b.high, b.low, b.close, b.volume] for b in bars],
        })

    async def activity(self, request):
        symbol = request.query.get("symbol", "")
        if symbol and symbol not in SYMBOLS:
            raise web.HTTPBadRequest(text="Unknown market")
        query = "select symbol, bar, mark, score, reason from signals"
        args = ()
        if symbol:
            query += " where symbol=?"
            args = (symbol,)
        decisions = self.db.execute(query + " order by bar desc, score desc, symbol limit 96", args)
        events = self.db.execute("select time,event from events order by id desc limit 40")
        return web.json_response({"decisions": [dict(row) for row in decisions],
                                  "events": [dict(row) for row in events]})

    async def control(self, request):
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType()
        try:
            payload = await request.json()
        except ValueError:
            raise web.HTTPBadRequest()
        if not isinstance(payload, dict) or set(payload) != {"paused"} or type(payload["paused"]) is not bool:
            raise web.HTTPBadRequest()
        with self.desk.ledger.transaction() as db:
            db.execute("update account set paused=? where id=1", (payload["paused"],))
            db.execute("insert into events(time,event) values(?,?)",
                       (timestamp(), "Paper entries paused" if payload["paused"] else "Paper entries resumed"))
        return web.json_response({"paused": payload["paused"]})

    async def backup(self, request):
        path = self.desk.ledger.latest_snapshot()
        if path is None or not re.fullmatch(r"paper-\d{8}T\d{6}Z\.sqlite3", path.name):
            raise web.HTTPNotFound()
        return web.FileResponse(path, headers={"Content-Disposition": f'attachment; filename="{path.name}"'})


def build():
    origin = os.environ.get("PAPER_ORIGIN") or "https://" + os.environ["RAILWAY_PUBLIC_DOMAIN"]
    if os.environ.get("RAILWAY_ENVIRONMENT_ID"):
        mounts = Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines()
        if not any(line.split()[4] == "/app/data" for line in mounts):
            raise RuntimeError("Railway persistent volume is missing")
    folder = Path(os.environ.get("PAPER_STATE_DIR", "/app/data/paperdesk"))
    if os.environ.get("RAILWAY_ENVIRONMENT_ID") and not folder.resolve().is_relative_to("/app/data"):
        raise RuntimeError("Hosted ledger must live on the persistent volume")
    folder.mkdir(parents=True, exist_ok=True)
    lease = (folder / "worker.lock").open("a")
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(lease.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
    model = Model()
    research = json.loads((HERE / "research.json").read_text(encoding="utf-8"))
    ledger = Ledger(folder / "ledger.sqlite3")
    desk = Desk(ledger, model, research)
    dsn = os.environ.get("PAPER_BACKUP_DATABASE_URL") or os.environ.get("DATABASE_URL")
    dashboard = Dashboard(desk, os.environ.get("DASHBOARD_TOKEN", ""), origin, bool(dsn))
    app = dashboard.app()

    async def lifecycle(application):
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as client:
            task = asyncio.create_task(run_worker(desk, client, dsn))
            try:
                yield
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                ledger.close()
                lease.close()

    app.cleanup_ctx.append(lifecycle)
    return app


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    os.umask(0o077)
    web.run_app(build(), host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), access_log=None)
