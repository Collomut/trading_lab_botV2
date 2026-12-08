"""Paginate closed public candles for the repository's research commands."""

from datetime import timezone

import pandas as pd


class OHLCVDownloader:
    def __init__(self, exchange):
        self.exchange = exchange

    def download_to_cache(self, symbol, timeframe, start, end, cache):
        def millis(value):
            return int((value if value.tzinfo else value.replace(tzinfo=timezone.utc)).timestamp() * 1000)

        since, limit = millis(start), millis(end)
        period = self.exchange.parse_timeframe(timeframe) * 1000
        limit = min(limit, self.exchange.milliseconds() // period * period)
        if limit <= since:
            raise ValueError("No fully closed candles in this date range")
        rows = {}
        while since < limit:
            batch = self.exchange.fetch_ohlcv(symbol, timeframe, since=since, limit=1000)
            fresh = [row for row in batch if since <= row[0] < limit]
            if not fresh:
                break
            rows.update((row[0], row) for row in fresh)
            since = max(row[0] for row in fresh) + period
        if not rows:
            raise ValueError("The exchange returned no closed candles in this date range")
        frame = pd.DataFrame([rows[key] for key in sorted(rows)],
                             columns=["timestamp", "open", "high", "low", "close", "volume"])
        frame["timestamp"] = pd.to_datetime(frame["timestamp"], unit="ms", utc=True)
        return cache.save(symbol, timeframe, frame.set_index("timestamp"))
