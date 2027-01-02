"""Deterministic daily entry filters shared by signal runs and historical replay."""
import csv
import hashlib
import json
import math

METRICS = {"price": "Stock price", "rvol": "Relative volume", "rsi": "RSI",
           "sma": "Daily close", "avgvol": "Avg. volume", "volume": "Volume",
           "change": "Price change (%)"}
OPS = {"gt": "Above", "gte": "At least", "lt": "Below", "lte": "At most", "between": "Between"}
BUY = {"BUY", "BUY SIGNAL", "SIGNAL"}


def version(source, builder=None):
    digest = hashlib.sha256(source)
    if builder:
        digest.update(b"\0" + json.dumps(builder, sort_keys=True).encode())
    return digest.hexdigest()[:12]


def validate(layer):
    if not isinstance(layer, dict) or layer.get("match") not in ("all", "any"):
        raise ValueError("Choose Match all or Match any.")
    rules = layer.get("rules")
    if not isinstance(rules, list) or not 1 <= len(rules) <= 12:
        raise ValueError("Add between 1 and 12 entry rules.")
    clean = []
    for r in rules:
        if not isinstance(r, dict) or r.keys() != {"metric", "op", "period", "value", "upper"}:
            raise ValueError("Invalid rule format.")
        metric, op, n = r["metric"], r["op"], r["period"]
        if not isinstance(metric, str) or metric not in METRICS or not isinstance(op, str) or op not in OPS:
            raise ValueError("Unsupported daily indicator or comparison.")
        if type(n) is not int or not 1 <= n <= 252 or (metric in ("price", "volume") and n != 1):
            raise ValueError("Use 1–252 sessions, or 1 for price and volume.")
        if metric == "sma" and op == "between":
            raise ValueError("Compare the close with a single moving average.")
        low, high = r["value"], r["upper"]
        for v in (low, high):
            if type(v) not in (int, float) or not (-1e15 <= v <= 1e15):
                raise ValueError("Enter finite numeric thresholds.")
        if op == "between" and high < low:
            raise ValueError("The upper limit must be at least the lower limit.")
        for v in ([low, high] if op == "between" else [low]):
            if (metric != "change" and v < 0) or (metric == "rsi" and v > 100):
                raise ValueError("Check the threshold for " + METRICS[metric] + ".")
        clean.append(dict(r, upper=high if op == "between" else 0, value=0 if metric == "sma" else low))
    return {"match": layer["match"], "rules": clean}


def history_needed(layers):
    return max((r["period"] + 1 for layer in layers for r in layer["rules"]), default=1)


def label(r):
    m, n = r["metric"], r["period"]
    name = METRICS[m] + (f" ({n})" if m in ("rvol", "avgvol", "rsi", "change") else "")
    sign = {"gt": ">", "gte": "≥", "lt": "<", "lte": "≤", "between": "between"}[r["op"]]
    target = f"SMA ({n})" if m == "sma" else f"{r['value']:,}"
    if r["op"] == "between":
        target += f" and {r['upper']:,}"
    return f"{name} {sign} {target}"


def _number(bar, key):
    v = bar.get(key)
    if type(v) not in (float, int) or not 0 <= v < 1e20:
        raise ValueError("Missing price or volume")
    return v


def _measure(bars, metric, n):
    today = bars[-1]
    if metric == "volume":
        return _number(today, "v"), None
    close = _number(today, "c")
    if metric == "price":
        return close, None
    if len(bars) < n + (metric != "sma"):
        raise ValueError("Incomplete window")
    if metric in ("rvol", "avgvol"):
        mean = math.fsum(_number(b, "v") for b in bars[-n-1:-1]) / n
        return (mean if metric == "avgvol" else _number(today, "v") / mean), None
    if metric == "sma":
        return close, math.fsum(_number(b, "c") for b in bars[-n:]) / n
    if metric == "change":
        return 100 * (close / _number(bars[-n-1], "c") - 1), None
    # Wilder RSI, seeded from the first n changes in the continuous series.
    start = next((i + 1 for i in range(len(bars)-1, -1, -1) if not bars[i]), 0)
    closes = [_number(b, "c") for b in bars[start:]]
    if len(closes) <= n:
        raise ValueError("Incomplete RSI window")
    gain = loss = 0
    for i, (a, b) in enumerate(zip(closes, closes[1:]), 1):
        k = min(i, n)
        gain += (max(b-a, 0) - gain) / k
        loss += (max(a-b, 0) - loss) / k
    return (100 * gain / (gain + loss) if gain + loss else 50), None


def evaluate(history, day, symbols, layers):
    """A derived strategy may narrow, never widen, its parent's BUY set."""
    dates = sorted(d for d in history if d <= day)
    picks = list(dict.fromkeys(symbols))
    base = len(picks)
    steps, excluded = [], []
    for layer in layers:
        base = len(picks)
        steps = [{"remaining": base, "removed": 0}]
        excluded = []
        surviving = []
        every = layer["match"] == "all"
        for rule in layer["rules"]:
            steps.append({"condition": label(rule), "remaining": 0})
        for symbol in picks:
            current = history.get(day, {})
            key = next((s for s in (symbol, symbol.replace("-", "."), symbol.replace(".", "-"))
                        if s in current), None)
            bars = [history[d].get(key, {}) for d in dates] if key else []
            keep = every
            reasons = []
            for r, step in zip(layer["rules"], steps[1:]):
                try:
                    value, target = _measure(bars, r["metric"], r["period"])
                    threshold = r["value"] if target is None else target
                    passed = {"gt": value > threshold, "gte": value >= threshold,
                              "lt": value < threshold, "lte": value <= threshold,
                              "between": threshold <= value <= r["upper"]}[r["op"]]
                    reason = step["condition"] + f" (actual {value:,.4g})"
                except (IndexError, ValueError, ZeroDivisionError):
                    passed = False
                    reason = step["condition"] + " (insufficient data)"
                if not passed:
                    reasons.append(reason)
                keep = (keep and passed) if every else (keep or passed)
                step["remaining"] += int(keep)
            if keep:
                surviving.append(symbol)
            else:
                excluded.append({"symbol": symbol, "reason": "; ".join(reasons)})
        for prev, step in zip(steps, steps[1:]):
            step["removed"] = prev["remaining"] - step["remaining"] if every else base - step["remaining"]
        picks = surviving
    return {"asof": day, "total": base, "steps": steps, "matches": picks, "excluded": excluded}


def filter_files(folder, history, day, layers, read_csv):
    fields, rows = read_csv(folder / "signals.csv", folder)
    if "Ticker" not in fields:
        raise ValueError("The base strategy must return a Ticker column.")

    def ticker(row):
        return (row.get("Ticker") or "").strip().upper()

    def buy(row):
        return "Status" not in row or (row.get("Status") or "").strip().upper() in BUY

    preview = evaluate(history, day, [ticker(r) for r in rows if ticker(r) and buy(r)], layers)
    allowed = set(preview["matches"])
    for name in ("signals.csv", "ticker_status.csv"):
        path = folder / name
        if name != "signals.csv":
            fields, rows = read_csv(path, folder)
            if not fields:
                continue
        with path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fields)
            writer.writeheader()
            for row in rows:
                if buy(row) and ticker(row) not in allowed:
                    if "Status" not in fields:
                        continue
                    row["Status"] = "FILTERED OUT"
                    if "Detail" in fields:
                        row["Detail"] = "Excluded by entry rules"
                writer.writerow(row)
    return preview
