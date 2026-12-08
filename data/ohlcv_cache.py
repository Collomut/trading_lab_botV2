"""Local OHLCV cache for the repository's research commands."""

import re
from pathlib import Path
from uuid import uuid4

import pandas as pd


class OHLCVCache:
    def __init__(self, directory):
        self.directory = Path(directory)

    def path(self, symbol, timeframe):
        if not re.fullmatch(r"[A-Z0-9]+/[A-Z0-9]+", symbol) or not re.fullmatch(r"[0-9]+[mhdwM]", timeframe):
            raise ValueError("Invalid spot symbol or timeframe")
        return self.directory / f"{symbol.replace('/', '-')}-{timeframe}.csv"

    def load(self, symbol, timeframe):
        path = self.path(symbol, timeframe)
        if not path.is_file():
            return None
        return pd.read_csv(path, index_col="timestamp", parse_dates=["timestamp"])

    def save(self, symbol, timeframe, frame):
        path = self.path(symbol, timeframe)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(f".{uuid4().hex}.part")
        try:
            frame.to_csv(temporary, index_label="timestamp")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        return path
