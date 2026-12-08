"""Shared, causal feature and fill rules for the V2 paper strategy."""

from dataclasses import dataclass
from math import isfinite, log
from statistics import fmean

HOUR = 3_600_000
WINDOW = 73
HOLD = 72
RANGE_SCALE = 1.5
SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "ADAUSDT", "DOGEUSDT", "LINKUSDT")
FEE = 0.001
SLIPPAGE = 0.0005
RISK_FRACTION = 0.0035
MAX_ALLOCATION = 0.15
MAX_POSITIONS = 2
START_CASH = 10_000.0
FEATURES = ("return_1h", "return_4h", "return_12h", "return_24h", "return_72h",
            "distance_from_24h_mean", "distance_from_72h_mean", "relative_range_24h",
            "volume_ratio", "close_in_24h_range", "body", "btc_return_24h", "btc_return_72h")


@dataclass(frozen=True)
class Bar:
    time: int
    open: float
    high: float
    low: float
    close: float
    volume: float

    def __post_init__(self):
        if self.time < 0 or self.time % HOUR:
            raise ValueError("Unaligned candle")
        if not all(isfinite(x) for x in (self.open, self.high, self.low, self.close, self.volume)):
            raise ValueError("Non-finite candle")
        if not 0 < self.low <= min(self.open, self.close) <= max(self.open, self.close) <= self.high:
            raise ValueError("Invalid candle prices")
        if self.volume < 0:
            raise ValueError("Invalid candle volume")


def features(bars, benchmark, index, btc_index):
    history = bars[index - WINDOW + 1:index + 1]
    btc = benchmark[btc_index - WINDOW + 1:btc_index + 1]
    if len(history) != WINDOW or len(btc) != WINDOW or history[-1].time != btc[-1].time:
        return None
    if any(series[-1].time - series[0].time != (WINDOW - 1) * HOUR for series in (history, btc)):
        return None
    last = history[-1]
    recent = history[-24:]
    close = last.close
    high, low = max(b.high for b in recent), min(b.low for b in recent)
    mean_range = fmean(b.high - b.low for b in recent) / close
    return [
        *(log(close / history[-1 - lag].close) for lag in (1, 4, 12, 24, 72)),
        log(close / fmean(b.close for b in recent)),
        log(close / fmean(b.close for b in history[-72:])),
        mean_range,
        log(max(last.volume, 1e-12) / max(fmean(b.volume for b in recent), 1e-12)),
        (close - low) / (high - low) if high > low else 0.5,
        log(close / last.open),
        log(btc[-1].close / btc[-25].close),
        log(btc[-1].close / btc[-73].close),
    ]


def plan(open_price, relative_range, fee=FEE, slippage=SLIPPAGE):
    entry = open_price * (1 + slippage)
    cost = entry * (1 + fee)
    stop = open_price * (1 - min(0.025, max(0.006, 1.35 * relative_range)))
    sell_multiplier = (1 - slippage) * (1 - fee)
    downside = cost - stop * sell_multiplier
    target = (cost + 1.5 * downside) / sell_multiplier
    return entry, stop, target, cost, downside


def exit_price(bar, stop, target, age, hold=HOLD):
    if bar.open <= stop:
        return bar.open, "stop gap"
    if bar.low <= stop:
        return stop, "stop"
    if bar.high >= target:
        return target, "target"
    if age >= hold:
        return bar.close, "time limit"
    return None


def units(cash, equity, cost, downside):
    return min(cash / cost, equity * MAX_ALLOCATION / cost, equity * RISK_FRACTION / downside)


def sell_rate(fee=FEE, slippage=SLIPPAGE):
    return (1 - slippage) * (1 - fee)
