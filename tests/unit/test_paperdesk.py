"""Exercise normal worker, failure, authentication, and recovery paths."""

import asyncio
import sqlite3
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer

from paperdesk.ledger import Ledger
from paperdesk.model import Model
from paperdesk.restore import restore
from paperdesk.server import Dashboard
from paperdesk.strategy import Bar, HOUR, SYMBOLS, exit_price, features, plan, sell_rate
from paperdesk.worker import Desk

ORIGIN = "https://example.test"
KEY = "long-local-test-key-" * 3


def market(now, low=99.8, high=100.2):
    bars = [Bar(now - i * HOUR, 100, high, low, 100, 300) for i in range(74, -1, -1)]
    return {symbol: bars for symbol in SYMBOLS}


def test_model_features_and_costed_barriers():
    now = 500 * HOUR
    bars = market(now)["BTCUSDT"]
    vector = features(bars, bars, 73, 73)
    changed = bars[:-1] + [Bar(now, 100, 200, 50, 100, 900)]
    assert features(changed, changed, 73, 73) == vector
    assert isinstance(Model().score(vector), float)
    _, stop, target, cost, downside = plan(100, .01)
    assert abs((target * sell_rate() - cost) / downside - 1.5) < 1e-10
    assert exit_price(Bar(now, 100, 110, 90, 100, 100), stop, target, 1) == (stop, "stop")
    assert exit_price(Bar(now, 90, 91, 89, 90, 100), stop, target, 1) == (90, "stop gap")


def test_worker_deduplication_exit_after_restart_and_restore(tmp_path):
    now = 500 * HOUR
    path = tmp_path / "paper.sqlite3"
    model = SimpleNamespace(threshold=0.001, score=lambda _: 0.002)
    ledger = Ledger(path)
    desk = Desk(ledger, model, {})
    desk.tick(market(now), now + 1000)
    desk.tick(market(now), now + 2000)
    assert ledger.db.execute("select count(*) from positions").fetchone()[0] == 2
    assert ledger.db.execute("select count(*) from signals").fetchone()[0] == len(SYMBOLS)
    ledger.close()
    ledger = Ledger(path)
    with ledger.transaction() as db:
        db.execute("update account set paused=1 where id=1")
    desk = Desk(ledger, model, {})
    desk.tick(market(now + HOUR, low=90, high=110), now + HOUR + 1000)
    assert ledger.db.execute("select count(*) from positions").fetchone()[0] == 0
    assert ledger.db.execute("select count(*) from trades where pnl<0 and reason='stop'").fetchone()[0] == 2
    desk.tick(market(now + HOUR, low=90, high=110), now + HOUR + 20_000)
    assert ledger.db.execute("select count(*) from trades").fetchone()[0] == 2
    snapshot = ledger.snapshot(now + HOUR + 30_000)
    recovery = tmp_path / "recovered.sqlite3"
    restore(snapshot, recovery)
    restored = sqlite3.connect(recovery)
    assert restored.execute("pragma integrity_check").fetchone()[0] == "ok"
    assert restored.execute("select cash,paused from account").fetchone() == tuple(
        ledger.db.execute("select cash,paused from account").fetchone())
    restored.close()
    ledger.close()


def test_missing_feed_and_late_cycle_prevent_entries(tmp_path):
    now = 500 * HOUR
    ledger = Ledger(tmp_path / "paper.sqlite3")
    model = SimpleNamespace(threshold=0.001, score=lambda _: 0.002)
    desk = Desk(ledger, model, {})
    feeds = market(now)
    desk.tick({"BTCUSDT": feeds["BTCUSDT"]}, now)
    assert "Degraded" in ledger.db.execute("select feed from account").fetchone()[0]
    desk.tick(feeds, now + 7 * 60_000)
    assert ledger.db.execute("select count(*) from positions").fetchone()[0] == 0
    assert ledger.db.execute("select count(*) from signals where reason like 'Missed%'").fetchone()[0] == len(SYMBOLS)
    ledger.close()


def test_web_auth_origin_controls_and_protected_snapshot(tmp_path):
    async def exercise():
        ledger = Ledger(tmp_path / "paper.sqlite3")
        desk = Desk(ledger, Model(), {})
        dashboard = Dashboard(desk, KEY, ORIGIN, False)
        ledger.snapshot(500 * HOUR)
        auth = {"Authorization": f"Bearer {KEY}"}
        async with TestClient(TestServer(dashboard.app())) as client:
            response = await client.get("/health")
            assert response.status == 200 and "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
            assert (await client.get("/ready")).status == 503
            assert (await client.get("/api/status")).status == 401
            assert (await client.get("/backup")).status == 401
            assert (await client.get("/", allow_redirects=False)).status == 303
            login_page = await client.get("/login")
            assert login_page.headers["Referrer-Policy"] == "same-origin"
            assert (await client.post("/login", data={"token": KEY})).status == 403
            for origin in ("null", "https://example.invalid"):
                assert (await client.post("/login", data={"token": KEY}, headers={"Origin": origin})).status == 403
            assert (await client.post("/login", data={"token": "bad"}, headers={"Origin": ORIGIN})).status == 401
            login = await client.post("/login", data={"token": KEY}, headers={"Origin": ORIGIN}, allow_redirects=False)
            assert login.status == 303
            assert all(flag in login.headers["Set-Cookie"] for flag in ("HttpOnly", "Secure", "SameSite=Strict"))
            assert (await client.post("/api/control", json={"paused": True}, headers=auth)).status == 403
            authorized = auth | {"Origin": ORIGIN}
            index = await client.get("/", headers=auth)
            assert index.headers["Referrer-Policy"] == "same-origin"
            assert (await client.post("/logout", headers=auth | {"Origin": "null"})).status == 403
            assert (await client.post("/api/control", json={"paused": 1}, headers=authorized)).status == 400
            assert (await client.post("/api/control", json={"paused": True}, headers=authorized)).status == 200
            assert (await (await client.get("/api/status", headers=auth)).json())["account"]["paused"] == 1
            downloaded = await client.get("/backup", headers=auth)
            assert downloaded.status == 200 and (await downloaded.read()).startswith(b"SQLite format 3")
        ledger.close()

    asyncio.run(asyncio.wait_for(exercise(), timeout=25))
