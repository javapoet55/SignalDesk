"""Strategy Research: how the BUY signals of many saved runs turned out.

The app picks the runs, buys every signal at its signal-day close and hands the daily prices that
followed to VectorBT PRO, which decides when each trade sold and what it returned. Everything on the
page is then counted from those outcomes. The optional AI summary only describes finished numbers.
"""
import csv
import datetime as dt
import io
import json
import logging
import math
import re
import threading
import time
import uuid

import backtests
import prices as px
import research_copilot as ai
import strategies as sm

log = logging.getLogger(__name__)

ID_RE = re.compile(r"[0-9a-f]{32}")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
MAX_TRADES = 5000      # Must match vbt_service.api.ResearchBatch.
MAX_BARS = 150_000     # Trades x sessions sent in one batch.
MAX_DAYS = 400         # Calendar days between the run dates.
MAX_HOLD = 60          # Must match vbt_service.api.ResearchScenario.
COMPARE_HOLDS = (5, 10, 20)
COMPARE_TARGETS = (5.0, 10.0, 15.0, 20.0)
COMPARE_STOPS = (3.0, 5.0, 10.0)
NO_TARGET = 1e9        # A gain no stock reaches. The engine then sells at the stop or on the last day.
FEW_TRADES = 30
KEEP = 30              # Saved researches.
SCORE_LIMIT = 900      # Seconds to wait for the backtest service.
POLL_SECONDS = 2
SKIPPED = {
    "failed": "did not finish successfully",
    "intraday": "used prices from before the close",
    "candles": "used multi-day candles",
    "empty": "had no BUY signals",
}

_LOCK = threading.Lock()
_ACTIVE = {}           # research id -> "score" or "ai", while a thread works on it


# ---------------------------------------------------------------- form

def _percent(text, label, high):
    text = (text or "").strip().rstrip("%").strip()
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or not 0 < value <= high:
        raise ValueError(f"{label}: enter a percentage above 0 and up to {high:g}, or leave it blank.")
    return value


def parse(fields, strategies):
    """The form as checked settings. Raises ValueError with a message for the page."""
    strategy = (fields.get("strategy") or "").strip()
    if strategy and strategy not in strategies:
        raise ValueError("Choose a strategy that has saved runs.")
    start, end = (fields.get("start") or "").strip(), (fields.get("end") or "").strip()
    for day in (start, end):
        try:
            if not DATE_RE.fullmatch(day):
                raise ValueError
            dt.date.fromisoformat(day)
        except ValueError:
            raise ValueError("Choose both run dates.") from None
    if start > end:
        raise ValueError("The from date must be on or before the to date.")
    if (dt.date.fromisoformat(end) - dt.date.fromisoformat(start)).days > MAX_DAYS:
        raise ValueError(f"Choose run dates at most {MAX_DAYS} days apart.")
    try:
        hold = int((fields.get("hold") or "").strip())
    except ValueError:
        hold = 0
    if not 1 <= hold <= MAX_HOLD:
        raise ValueError(f"Sell after: enter 1 to {MAX_HOLD} trading days.")
    return dict(strategy=strategy, start=start, end=end, hold=hold,
                target=_percent(fields.get("target"), "Take profit at", 1000),
                stop=_percent(fields.get("stop"), "Stop loss at", 99))


def scenarios(settings):
    """Every exit rule to score, the chosen one first: (hold, target, stop), None where a limit is off."""
    hold, target, stop = settings["hold"], settings["target"], settings["stop"]
    wanted = [(hold, target, stop)]
    wanted += [(h, target, stop) for h in compare_holds(hold)]
    wanted += [(hold, t, s) for t in compare_limits(COMPARE_TARGETS, target) for s in compare_limits(COMPARE_STOPS, stop)]
    return list(dict.fromkeys(wanted))


def compare_holds(hold):
    return sorted({*COMPARE_HOLDS, hold})


def compare_limits(standard, own):
    """The standard percentages plus the chosen one, then None for no limit."""
    return sorted({*standard, *([own] if own is not None else [])}) + [None]


# ---------------------------------------------------------------- runs

def run_day(meta, tz):
    """The local calendar day a run started, which is the date Run History shows."""
    try:
        return dt.datetime.fromisoformat(meta["started_utc"]).astimezone(tz).date().isoformat()
    except (KeyError, TypeError, ValueError):
        return str(meta.get("id", ""))[:10]


def skip_reason(meta):
    if meta.get("status") != "ok" or not meta.get("finished_utc") or not meta.get("asof"):
        return "failed"
    if meta.get("mode") != "close":
        return "intraday"
    return "candles" if meta.get("candles", "1d") != "1d" else None


def saved_runs(st):
    """Finished and failed runs, oldest first. Ones still running are left out without comment."""
    return [m for m in reversed(st.results(None)) if sm.RESULT_RE.fullmatch(str(m.get("id", "")))
            and m.get("status") not in ("running", "queued", "unknown") and m.get("strategy")]


def looks_like_split(before, after):
    """True when a one-day price jump is a share split rather than trading.

    Stored days are adjusted only for splits known when each day was downloaded, so a split between
    two stored days appears as a jump by a whole-number ratio. Volume tells the two apart: real
    jumps of this size trade many times the usual volume, while a split only rescales it."""
    try:
        ratio, volume = after["o"] / before["c"], after["v"] / before["v"]
    except (KeyError, TypeError, ZeroDivisionError):
        return False
    up = ratio >= 1
    size = ratio if up else 1 / ratio if ratio > 0 else 0
    whole = round(size)
    if whole < 2 or abs(size / whole - 1) > 0.05:
        return False
    return volume <= 1 if up else volume < 3 * whole


def positive(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0 else None


def recorded_closes(st, run):
    """{symbol: signal-day close} as a FinViz-priced run saw it: its CSV's Close column, else its saved prices."""
    directory = st.results_dir / run["id"]
    closes = {}
    for row in sm.read_csv(directory / "signals.csv", directory)[1]:
        try:
            closes[(row.get("Ticker") or "").strip().upper()] = positive(float(row.get("Close") or ""))
        except ValueError:
            continue
    if any(not closes.get(symbol) for symbol in run["symbols"]):
        cache = directory / "history_cache.json"
        try:
            quotes = json.loads(cache.read_text()).get("history", {}).get(run["asof"], {}) if sm.regular_file(cache, directory) else {}
        except (OSError, ValueError):
            quotes = {}
        for symbol in run["symbols"]:
            for name in (symbol, symbol.replace("-", "."), symbol.replace(".", "-")):
                closes[symbol] = closes.get(symbol) or positive((quotes.get(name) or {}).get("c"))
    return closes


def same_price(a, b):
    """Two sources agree on a close. Half a cent covers a source that rounds to the cent."""
    return math.isclose(a, b, rel_tol=0.005, abs_tol=0.0051)


def finished_bars(raw, days):
    """[open, high, low, close] for each day. A day without trading repeats the last close, as long as the
    stock trades again afterwards. Days after its last trade stay empty, so a halted or delisted stock is
    reported as unpriced instead of looking flat."""
    last = max((d for d in days[1:] if positive(raw.get(d, {}).get("c"))), default=None)
    bars, close = [], raw[days[0]]["c"]
    for day in days[1:]:
        bar = raw.get(day) or {}
        if positive(bar.get("c")):
            close = bar["c"]
            bars.append([positive(bar.get(k)) for k in ("o", "h", "l", "c")])
        else:
            bars.append([close] * 4 if last and day < last else [None] * 4)
    return bars


def collect(st, settings, signal_tickers, tz, now=None):
    """Every distinct BUY signal in the date range with the finished daily bars that followed it.

    All runs are priced from the Massive store, which covers every stock on every stored day. A run that
    was scored on FinViz prices is only used where its recorded close agrees with Massive's for that day."""
    now = now or dt.datetime.now(dt.timezone.utc)
    from paper_trading.market import exchange

    calendar = exchange()
    sessions = max(compare_holds(settings["hold"]))
    skipped, runs, seen, versions, duplicates = {}, [], set(), {}, 0
    for meta in saved_runs(st):
        day = run_day(meta, tz)
        if not settings["start"] <= day <= settings["end"] or settings["strategy"] not in ("", meta["strategy"]):
            continue
        reason = skip_reason(meta)
        symbols = [] if reason else list(dict.fromkeys(s.strip().upper() for s in signal_tickers(st.results_dir / meta["id"])))
        reason = reason or (None if symbols else "empty")
        if reason:
            skipped[reason] = skipped.get(reason, 0) + 1
            continue
        fresh = [s for s in symbols if (meta["strategy"], meta["asof"], s) not in seen]
        seen.update((meta["strategy"], meta["asof"], s) for s in fresh)
        duplicates += len(symbols) - len(fresh)
        if meta.get("strategy_sha256"):
            versions.setdefault(meta["strategy"], set()).add(meta["strategy_sha256"])
        runs.append(dict(id=meta["id"], strategy=meta["strategy"], day=day, asof=meta["asof"],
                         source=meta.get("price_source", "finviz"), symbols=fresh, repeats=len(symbols) - len(fresh)))
    if not any(run["symbols"] for run in runs):
        raise ValueError("No BUY signals from completed daily runs in this date range. Widen the dates or choose another strategy.")
    count = sum(len(run["symbols"]) for run in runs)
    if count > MAX_TRADES or count * sessions > MAX_BARS:
        raise ValueError(f"That is {count:,} BUY signals, which is too many to score at once. Choose a shorter date range or one strategy.")
    stored = set(st.prices.trading_days())
    if not stored:
        raise ValueError("No Massive daily prices are stored yet. Update prices on the Strategies tab, then try again.")

    # Each stored file holds one session for every stock, so read each needed day once for all runs.
    for run in runs:
        run["days"] = []
        if calendar.is_session(run["asof"]):
            entry = calendar.date_to_session(run["asof"])
            window = calendar.sessions_in_range(entry, calendar.session_offset(entry, sessions))
            run["days"] = [s.date().isoformat() for s in window if calendar.session_close(s) <= now and s.date().isoformat() <= max(stored)]
    bars = st.prices.bars_by_symbol({"SPY"}.union(*(run["symbols"] for run in runs)), {d for run in runs for d in run["days"]})
    spy = {day: bar["c"] for day, bar in bars.get("SPY", {}).items() if positive(bar.get("c"))}

    trades, unpriced, splits, conflicts = [], 0, 0, 0
    for run in runs:
        days = run.pop("days")
        recorded = recorded_closes(st, run) if run["source"] != "massive" and run["symbols"] else {}
        for symbol in run["symbols"]:
            raw = bars.get(px.to_massive_symbol(symbol), {})
            entry = positive(raw.get(run["asof"], {}).get("c"))
            if not days or entry is None:
                unpriced += 1
                continue
            if run["source"] != "massive" and not (recorded.get(symbol) and same_price(recorded[symbol], entry)):
                conflicts += 1
                continue
            known = [raw[d] for d in days if d in raw]
            if any(looks_like_split(a, b) for a, b in zip(known, known[1:])):
                splits += 1
                continue
            trades.append(dict(strategy=run["strategy"], run=run["id"], run_day=run["day"], signal_day=run["asof"],
                               symbol=symbol, entry=entry, days=days[1:], bars=finished_bars(raw, days)))
    if not trades:
        raise ValueError("None of these BUY signals have a usable price for their signal day, so there is nothing to score.")
    return dict(trades=trades, spy=spy, runs=[{k: v for k, v in run.items() if k != "symbols"} for run in runs],
                skipped=skipped, duplicates=duplicates, unpriced=unpriced, splits=splits, conflicts=conflicts,
                changed=sorted(name for name, shas in versions.items() if len(shas) > 1))


# ---------------------------------------------------------------- scoring

def batch(data, rules):
    return dict(trades={str(i): dict(entry=t["entry"], bars=t["bars"]) for i, t in enumerate(data["trades"])},
                scenarios=[dict(hold=h, target=NO_TARGET if t is None else t, stop=s) for h, t, s in rules], fee_bps=0)


def outcome_values(result):
    """{trade number: return in percent, or the reason there is none}. The engine lists one value per
    holding period, and each research scenario has exactly one."""
    return {key: values[0] for key, values in (result or {}).get("outcomes", {}).items()}


def score_trades(data, result, hold):
    """Each trade under the chosen rule, with SPY over the same days."""
    outcomes, fills = outcome_values(result), (result or {}).get("target_fills", {})
    rows = []
    for i, trade in enumerate(data["trades"]):
        row = {k: trade[k] for k in ("strategy", "run", "run_day", "signal_day", "symbol", "entry")}
        value, fill = outcomes.get(str(i)), fills.get(str(i))
        if len(trade["bars"]) < hold:
            row["status"] = "recent"
        elif not isinstance(value, (int, float)) or not fill:
            row["status"] = "unpriced"
        else:
            exit_day = trade["days"][int(fill["exit"]) - 1]
            first, last = data["spy"].get(trade["signal_day"]), data["spy"].get(exit_day)
            row.update(status="closed", ret=value, sell=fill["sell"], exit_day=exit_day, held=fill["hold"], why=fill["reason"],
                       spy=(last / first - 1) * 100 if first and last else None)
        rows.append(row)
    return rows


def finish_day(signal_day, hold):
    """The session at whose close a trade from this signal day completes its holding period."""
    from paper_trading.market import exchange

    calendar = exchange()
    return calendar.session_offset(calendar.date_to_session(signal_day), hold).date().isoformat()


def mean(values):
    return sum(values) / len(values) if values else None


def stats(rows):
    """Counts over scored trades. A win is any trade sold above its buy price."""
    closed = [r for r in rows if r["status"] == "closed"]
    wins, losses = [r["ret"] for r in closed if r["ret"] > 0], [r["ret"] for r in closed if r["ret"] <= 0]
    compared = [r for r in closed if r["spy"] is not None]
    ends = {"target": 0, "up": 0, "down": 0, "stop": 0}
    for r in closed:
        ends[r["why"] if r["why"] != "time" else "up" if r["ret"] > 0 else "down"] += 1
    n = len(closed)
    return dict(buys=len(rows), n=n, won=len(wins), lost=len(losses), recent=sum(r["status"] == "recent" for r in rows),
                unpriced=sum(r["status"] == "unpriced" for r in rows), win=100 * len(wins) / n if n else None,
                ratio=len(wins) / len(losses) if losses else None, avg=mean([r["ret"] for r in closed]),
                avg_win=mean(wins), avg_loss=mean(losses), spy=mean([r["spy"] for r in compared]),
                beat=100 * sum(r["ret"] > r["spy"] for r in compared) / len(compared) if compared else None, ends=ends)


def brief(result):
    """Win rate and average return of a comparison scenario."""
    values = [v for v in outcome_values(result).values() if isinstance(v, (int, float))]
    return dict(n=len(values), win=100 * sum(v > 0 for v in values) / len(values) if values else None, avg=mean(values))


def periods(rows):
    """Results by week of run date, or by month when the range is long."""
    def monday(day):
        d = dt.date.fromisoformat(day)
        return (d - dt.timedelta(days=d.weekday())).isoformat()

    monthly = len({monday(r["run_day"]) for r in rows}) > 16
    groups = {}
    for r in rows:
        groups.setdefault(r["run_day"][:7] + "-01" if monthly else monday(r["run_day"]), []).append(r)
    return dict(unit="month" if monthly else "week",
                items=[dict(start=key, **{k: v for k, v in stats(groups[key]).items() if k in ("n", "win", "avg", "recent")}) for key in sorted(groups)])


def summarize(settings, data, rules, results):
    """Everything the page, the downloads and the AI evidence need, from the finished jobs."""
    hold, target, stop = settings["hold"], settings["target"], settings["stop"]
    scored = dict(zip(rules, results))
    rows = score_trades(data, results[0], hold)
    by_strategy, by_run = {}, {}
    for r in rows:
        by_strategy.setdefault(r["strategy"], []).append(r)
        by_run.setdefault(r["run"], []).append(r)
    return dict(
        overall=stats(rows), trades=rows,
        strategies=[dict(name=name, runs=sum(run["strategy"] == name for run in data["runs"]), **stats(group))
                    for name, group in sorted(by_strategy.items())],
        runs=[dict(run, **stats(by_run.get(run["id"], []))) for run in reversed(data["runs"])],
        periods=periods(rows),
        holds=[dict(hold=h, **brief(scored.get((h, target, stop)))) for h in compare_holds(hold)],
        grid=[dict(target=t, cells=[dict(stop=s, **brief(scored.get((hold, t, s)))) for s in compare_limits(COMPARE_STOPS, stop)])
              for t in compare_limits(COMPARE_TARGETS, target)],
        engine=next((r["engine"] for r in results if r and r.get("engine")), ""),
        **{k: data[k] for k in ("skipped", "duplicates", "unpriced", "splits", "conflicts", "changed")},
    )


# ---------------------------------------------------------------- saved research

def folder(st):
    return st.root / "research"


def load(st, key):
    path = folder(st) / f"{key}.json"
    if not ID_RE.fullmatch(key or "") or not sm.regular_file(path, folder(st)):
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save(st, record):
    folder(st).mkdir(parents=True, exist_ok=True)
    sm._atomic_json(folder(st) / f"{record['id']}.json", record)


def saved(st):
    """IDs of saved researches, newest first."""
    try:
        paths = [p for p in folder(st).iterdir() if p.suffix == ".json" and ID_RE.fullmatch(p.stem)]
        return [p.stem for p in sorted(paths, key=lambda p: p.stat().st_mtime, reverse=True)]
    except OSError:
        return []


def _prune(st):
    for key in saved(st)[KEEP:]:
        (folder(st) / f"{key}.json").unlink(missing_ok=True)


def active(key):
    with _LOCK:
        return _ACTIVE.get(key)


def _start(key, kind, work):
    with _LOCK:
        if _ACTIVE:
            raise ValueError("Another research is still being worked on. Try again when it finishes.")
        _ACTIVE[key] = kind

    def run():
        try:
            work()
        finally:
            with _LOCK:
                _ACTIVE.pop(key, None)

    threading.Thread(target=run, daemon=True, name=f"research-{kind}").start()


def _wait(ids):
    """The finished jobs of a batch, in order. A scenario that had no finished trades stays None."""
    real = [i for i in ids if i]
    if not real:
        return [None] * len(ids)
    deadline, failures = time.monotonic() + SCORE_LIMIT, 0
    while time.monotonic() < deadline:
        try:
            reply = backtests.service("/research?ids=" + ",".join(real), timeout=60)
            failures = 0
        except ValueError:
            failures += 1
            if failures >= 5:
                raise
            reply = {}
        if reply.get("jobs"):
            jobs = reply["jobs"]
            bad = next((jobs[i]["error"] for i in real if jobs.get(i, {}).get("error")), None)
            if bad:
                raise ValueError("VectorBT PRO could not score these trades: " + bad)
            return [jobs[i]["result"] if i else None for i in ids]
        time.sleep(POLL_SECONDS)
    raise ValueError("VectorBT PRO is taking too long. It may be busy or stopped. Try again in a few minutes.")


def submit(st, fields, signal_tickers, tz):
    """Check the form, then score in the background. Returns the new research's ID."""
    settings = parse(fields, {m["strategy"] for m in saved_runs(st)})
    record = dict(id=uuid.uuid4().hex, created=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                  settings=settings, status="running")

    def work():
        try:
            data = collect(st, settings, signal_tickers, tz)
            rules = scenarios(settings)
            try:
                ids = backtests.service("/research", batch(data, rules), timeout=120)["ids"]
            except backtests.JobNotFound:
                raise ValueError("The backtest service is still updating to support research. Try again in a few minutes.") from None
            record.update(status="done", results=summarize(settings, data, rules, _wait(ids)))
        except ValueError as err:
            record.update(status="error", error=str(err))
        except Exception:
            log.exception("research %s failed", record["id"])
            record.update(status="error", error="The research could not be completed. The server log has the details.")
        save(st, record)
        _prune(st)

    save(st, record)
    try:
        _start(record["id"], "score", work)
    except ValueError:
        (folder(st) / f"{record['id']}.json").unlink(missing_ok=True)
        raise
    return record["id"]


# ---------------------------------------------------------------- AI summary

def pct(value):
    return "—" if value is None else f"{value:.0f}%"


def signed(value):
    if value is None:
        return "—"
    shown = f"{abs(value):.1f}%"
    return shown if shown == "0.0%" else ("−" if value < 0 else "+") + shown


def rule_text(settings):
    parts = []
    if settings["target"] is not None:
        parts.append(f"at a {settings['target']:g}% profit")
    if settings["stop"] is not None:
        parts.append(f"at a {settings['stop']:g}% loss")
    days = f"{settings['hold']} trading day{'' if settings['hold'] == 1 else 's'}"
    return "Sell " + (" or ".join(parts) + f", otherwise at the close after {days}" if parts else f"at the close after {days}")


def evidence(record, names):
    """The finished numbers, already rounded the way the page shows them. Nothing for the model to calculate."""
    s, r = record["settings"], record["results"]

    def figures(x):
        return dict(finished_trades=x["n"], won=x["won"], lost=x["lost"], win_rate=pct(x["win"]), average_return=signed(x["avg"]),
                    average_win=signed(x["avg_win"]), average_loss=signed(x["avg_loss"]),
                    wins_per_loss=None if x["ratio"] is None else round(x["ratio"], 2),
                    spy_average_same_days=signed(x["spy"]), trades_beating_spy=pct(x["beat"]), too_recent_to_count=x["recent"])

    o = r["overall"]
    closed = sorted((t for t in r["trades"] if t["status"] == "closed"), key=lambda t: t["ret"])
    show = lambda t: dict(stock=t["symbol"], strategy=names(t["strategy"]), signal_day=t["signal_day"], sold=t["exit_day"],
                          result=signed(t["ret"]), spy=signed(t["spy"]), why={"target": "hit profit target", "stop": "hit stop loss", "time": "holding period ended"}[t["why"]])
    both = s["target"] is not None and s["stop"] is not None
    return {
        "E1 settings": dict(strategy=names(s["strategy"]) if s["strategy"] else "All strategies", run_dates=f"{s['start']} to {s['end']}",
                            exit_rule=rule_text(s), entry="Bought at the signal day's closing price", costs="Before trading fees",
                            win_means="Sold above the buy price",
                            break_even_win_rate=f"about {100 * s['stop'] / (s['stop'] + s['target']):.0f}% if every trade hit a limit" if both else None),
        "E2 overall": figures(o),
        "E3 why trades sold": {k: dict(trades=o["ends"][e], share=pct(100 * o["ends"][e] / o["n"]) if o["n"] else "—")
                               for k, e in (("hit profit target", "target"), ("time ran out, in profit", "up"), ("time ran out, at a loss", "down"), ("hit stop loss", "stop"))},
        "E4 strategies": [dict(strategy=names(x["name"]), runs=x["runs"], **figures(x)) for x in r["strategies"]],
        f"E5 by {r['periods']['unit']} of run date": [dict(starting=p["start"], finished_trades=p["n"], win_rate=pct(p["win"]), average_return=signed(p["avg"])) for p in r["periods"]["items"]],
        "E6 other holding periods": [dict(trading_days=h["hold"], finished_trades=h["n"], win_rate=pct(h["win"]), average_return=signed(h["avg"])) for h in r["holds"]],
        "E7 other profit and loss limits": [dict(take_profit="off" if g["target"] is None else f"{g['target']:g}%", stop_loss="off" if c["stop"] is None else f"{c['stop']:g}%",
                                                 win_rate=pct(c["win"]), average_return=signed(c["avg"])) for g in r["grid"] for c in g["cells"]],
        "E8 best trades": [show(t) for t in reversed(closed[-8:])],
        "E9 worst trades": [show(t) for t in closed[:8]],
        "E10 coverage": dict(runs=len(r["runs"]), could_not_be_priced=r["unpriced"] + o["unpriced"], left_out_as_share_splits=r["splits"], left_out_as_price_mismatch=r["conflicts"],
                             repeat_signals_counted_once=r["duplicates"], strategies_whose_code_changed=[names(x) for x in r["changed"]]),
    }


def submit_ai(st, key, question, names):
    """Write the summary, or answer a question about it, in the background."""
    record = load(st, key)
    if not record or record.get("status") != "done":
        raise ValueError("Run a research first.")
    question = (question or "").strip()
    if len(question) > 1200:
        raise ValueError("Keep the question to 1,200 characters.")
    if not record["results"]["overall"]["n"]:
        raise ValueError("There are no finished trades to summarize yet.")

    def work():
        facts = evidence(record, names)
        record.pop("ai_error", None)
        try:
            if question:
                model, answer = ai.research_answer(facts, question)
                record.setdefault("questions", []).append(dict(question=question, answer=answer, model=model, unmatched=ai.unmatched_numbers([answer], facts, question)))
                record["questions"] = record["questions"][-10:]
            else:
                model, summary = ai.research_summary(facts)
                record["summary"] = dict(summary, model=model, unmatched=ai.unmatched_numbers(
                    [summary["headline"], *(p["text"] for p in summary["sections"])], facts))
        except ValueError as err:
            record["ai_error"] = str(err)
        except Exception:
            log.exception("research summary %s failed", key)
            record["ai_error"] = "The AI summary could not be written. The results above are not affected."
        save(st, record)

    _start(key, "ai", work)


# ---------------------------------------------------------------- downloads

WHY = {"target": "Hit profit", "stop": "Hit stop", "time": "Time up"}
STATUS = {"recent": "Too recent", "unpriced": "Price missing"}


def export_csv(record, names):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Strategy", "Run Date", "Signal Date", "Ticker", "Buy Price", "Sell Date", "Sell Price", "Days Held", "Return %", "SPY Return %", "Result", "Why Sold"])
    for t in record["results"]["trades"]:
        closed = t["status"] == "closed"
        writer.writerow([names(t["strategy"]), t["run_day"], t["signal_day"], t["symbol"], round(t["entry"], 4)]
                        + ([t["exit_day"], round(t["sell"], 4), t["held"], round(t["ret"], 3), "" if t["spy"] is None else round(t["spy"], 3),
                            "Won" if t["ret"] > 0 else "Lost", WHY[t["why"]]] if closed else ["", "", "", "", "", STATUS[t["status"]], ""]))
    return out.getvalue().encode()


def filename(record, names, kind, ext):
    s = record["settings"]
    name = re.sub(r"[^\w .-]+", " ", names(s["strategy"]) if s["strategy"] else "All strategies").strip()
    return f"{name} research {kind} {s['start']} to {s['end']}.{ext}"
