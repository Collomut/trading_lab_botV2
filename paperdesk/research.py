"""Research and retrain the hosted paper desk using archived public spot candles."""

import argparse
import csv
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

from paperdesk.model import Model
from paperdesk.strategy import (
    Bar, FEE, FEATURES, HOLD, HOUR, MAX_POSITIONS, RANGE_SCALE, SLIPPAGE, START_CASH, SYMBOLS, WINDOW,
    exit_price, features, plan, sell_rate, units,
)

TRAIN_END = int(datetime(2025, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
TEST_START = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)


def dataset(data):
    series = {}
    for symbol in SYMBOLS:
        with (data / f"{symbol}_1h.csv").open(newline="") as file:
            bars = [Bar(int(row["timestamp_ms"]), *(float(row[key]) for key in
                        ("open", "high", "low", "close", "volume"))) for row in csv.DictReader(file)]
        if any(a.time >= b.time for a, b in zip(bars, bars[1:])):
            raise ValueError(f"Unsorted or duplicate candles: {symbol}")
        series[symbol] = bars
    return series


def examples(series, hold=HOLD, range_scale=RANGE_SCALE):
    btc = series["BTCUSDT"]
    mapping = {bar.time: i for i, bar in enumerate(btc)}
    examples = []
    for symbol, bars in series.items():
        for i in range(WINDOW - 1, len(bars) - hold):
            time = bars[i].time
            btc_index = mapping.get(time, -1)
            if btc_index < WINDOW - 1 or bars[i + hold].time != time + hold * HOUR:
                continue
            vector = features(bars, btc, i, btc_index)
            if vector is None:
                continue
            future = bars[i + 1:i + hold + 1]
            _, stop, target, cost, _ = plan(future[0].open, vector[7] * range_scale)
            for age, bar in enumerate(future, 1):
                result = exit_price(bar, stop, target, age, hold)
                if result:
                    break
            net = result[0] * sell_rate() / cost - 1
            examples.append((future[0].time, symbol, i + 1, vector, net))
    return sorted(examples)


def replay(rows, scores, series, threshold, fee=FEE, slippage=SLIPPAGE, delay=0, baseline=False,
           hold=HOLD, range_scale=RANGE_SCALE):
    # Replay the same closed-candle exits and portfolio limits used by the worker.
    cash, peak, drawdown = START_CASH, START_CASH, 0.0
    profits, live, counts = [], {}, {}
    day, day_open = None, START_CASH
    by_time = {}
    for row, score in zip(rows, scores):
        by_time.setdefault(row[0], []).append((row, score))
    market = {symbol: {bar.time: bar for bar in bars} for symbol, bars in series.items()}
    for time in sorted(by_time):
        closed = set()
        for symbol, (start, amount, cost, stop, target) in list(live.items()):
            previous = market[symbol].get(time - HOUR)
            result = exit_price(previous, stop, target, (time - start) // HOUR, hold) if previous else None
            if result:
                proceeds = amount * result[0] * sell_rate(fee, slippage)
                profit = proceeds - amount * cost
                profits.append(profit)
                counts[symbol] = counts.get(symbol, 0) + 1
                cash += proceeds
                del live[symbol]
                closed.add(symbol)
        equity = cash + sum(amount * market[symbol][time].open * sell_rate(fee, slippage)
                            for symbol, (_, amount, _, _, _) in live.items())
        peak = max(peak, equity)
        drawdown = max(drawdown, 1 - equity / peak)
        if day != time // (24 * HOUR):
            day, day_open = time // (24 * HOUR), equity
        if equity < peak * 0.90 or equity < day_open * 0.98:
            continue
        for row, score in sorted(by_time[time], key=lambda pair: (-pair[1], pair[0][1])):
            _, symbol, index, vector, _ = row
            if len(live) >= MAX_POSITIONS:
                break
            if score < threshold or symbol in live or symbol in closed:
                continue
            if baseline and not (vector[3] > 0 and vector[4] > 0):
                continue
            fill = series[symbol][index].open * (1 + delay)
            _, stop, target, cost, downside = plan(fill, vector[7] * range_scale, fee, slippage)
            amount = units(cash, equity, cost, downside)
            cash -= amount * cost
            live[symbol] = time, amount, cost, stop, target
    last_time = max(by_time)
    for symbol, (_, amount, cost, _, _) in live.items():
        mark = market[symbol][last_time].open
        profits.append(amount * (mark * sell_rate(fee, slippage) - cost))
        counts[symbol] = counts.get(symbol, 0) + 1
    wins = sum(x for x in profits if x > 0)
    losses = -sum(x for x in profits if x < 0)
    return {"trades": len(profits), "profit_factor": round(wins / losses, 4) if losses else None,
            "net_pnl": round(sum(profits), 2), "max_drawdown_pct": round(100 * drawdown, 2),
            "win_rate_pct": round(100 * sum(x > 0 for x in profits) / len(profits), 2) if profits else None,
            "by_symbol": counts}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("data", type=Path)
    cli.add_argument("--out", type=Path, default=Path(__file__).parent)
    cli.add_argument("--hold", type=int, choices=(24, 48, 72), default=HOLD)
    cli.add_argument("--range-scale", type=float, choices=(1.0, 1.5), default=RANGE_SCALE)
    args = cli.parse_args()
    series = dataset(args.data)
    rows = examples(series, args.hold, args.range_scale)
    rules = {"hold": args.hold, "range_scale": args.range_scale}
    matrix = np.array([row[3] for row in rows])
    outcome = np.array([row[4] for row in rows])
    times = np.array([row[0] for row in rows])
    train = times < TRAIN_END - args.hold * HOUR
    validation = np.flatnonzero((times >= TRAIN_END) & (times < TEST_START - args.hold * HOUR))
    test = np.flatnonzero(times >= TEST_START)
    with threadpool_limits(limits=4):
        estimator = HistGradientBoostingRegressor(max_iter=100, max_leaf_nodes=15, min_samples_leaf=250,
                                                   l2_regularization=3, early_stopping=False)
        estimator.fit(matrix[train], outcome[train])
        scores = estimator.predict(matrix)
    valid_rows = [rows[i] for i in validation]
    candidate_thresholds = [0.0005, 0.001, 0.0015, 0.002, 0.0025, 0.003, 0.004, 0.005, 0.006]
    choices = {threshold: replay(valid_rows, scores[validation], series, threshold, **rules)
               for threshold in candidate_thresholds}
    eligible = [t for t in choices if choices[t]["trades"] >= 100]
    threshold = max(eligible or candidate_thresholds, key=lambda t: (choices[t]["net_pnl"], t))
    test_rows = [rows[i] for i in test]
    result = replay(test_rows, scores[test], series, threshold, **rules)
    stressed = replay(test_rows, scores[test], series, threshold, fee=0.0015, slippage=0.001,
                      delay=0.0005, **rules)
    baseline = replay(test_rows, np.zeros(len(test_rows)), series, 0, baseline=True, **rules)
    monthly = {}
    for month in sorted({datetime.fromtimestamp(row[0]/1000, timezone.utc).strftime("%Y-%m") for row in test_rows}):
        indexes = [i for i in test if datetime.fromtimestamp(rows[i][0]/1000, timezone.utc).strftime("%Y-%m") == month]
        monthly[month] = replay([rows[i] for i in indexes], scores[indexes], series, threshold, **rules)
    trees = [[[float(node["value"])] if node["is_leaf"] else
              [int(node["feature_idx"]), float(node["num_threshold"]), int(node["left"]), int(node["right"]), 0]
              for node in stage[0].nodes] for stage in estimator._predictors]
    document = {"format": 1, "features": list(FEATURES), "baseline": float(estimator._baseline_prediction[0, 0]),
                "trees": trees, "threshold": threshold, "label": f"Spot outcome model · {args.hold}h",
                "trained_through": datetime.fromtimestamp(int(times[train][-1])/1000, timezone.utc).isoformat()}
    gate = (choices[threshold]["trades"] >= 100 and choices[threshold]["net_pnl"] > 0
            and result["trades"] >= 100 and (result["profit_factor"] or 0) >= 1.10
            and result["net_pnl"] > 0 and stressed["net_pnl"] > 0 and result["max_drawdown_pct"] <= 10)
    report = {
        "source": "Binance public spot hourly candles", "symbols": list(SYMBOLS), "rule_variant": rules,
        "train_examples": int(sum(train)), "validation_examples": len(validation), "test_examples": len(test),
        "validation": choices[threshold], "holdout": result, "stress": stressed, "baseline": baseline,
        "holdout_through": datetime.fromtimestamp(int(times[-1])/1000, timezone.utc).isoformat(),
        "monthly_independent": monthly, "threshold": threshold, "financial_gate_passed": bool(gate),
        "fee_per_side_bps": FEE * 10000, "slippage_per_side_bps": SLIPPAGE * 10000,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / "model.json"
    path.write_text(json.dumps(document, separators=(",", ":")), encoding="utf-8")
    portable = Model(path)
    for vector, score in zip(matrix[test[::251]], scores[test[::251]]):
        if abs(portable.score(vector) - score) > 1e-10:
            raise ValueError("Export changed model output")
    (args.out / "research.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "monthly_independent"}, indent=2))


if __name__ == "__main__":
    main()
