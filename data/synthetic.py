"""Generate deterministic candles for tests and local strategy experiments."""

import numpy as np
import pandas as pd


def generate_ohlcv(n=6000, seed=7):
    rng = np.random.default_rng(seed)
    index = np.arange(n)
    drift = 0.0003 + np.sin(index / 240) * 0.0011
    close = 100 * np.exp(np.cumsum(drift + rng.normal(0, 0.006, n)))
    opened = np.concatenate(([100.0], close[:-1]))
    width = rng.uniform(0.0005, 0.005, n)
    return pd.DataFrame({"open": opened, "high": np.maximum(opened, close) * (1 + width),
                         "low": np.minimum(opened, close) * (1 - width), "close": close,
                         "volume": rng.lognormal(8, 0.6, n)},
                        index=pd.date_range("2020-01-01", periods=n, freq="h", tz="UTC"))
