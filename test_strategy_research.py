"""Strategy Research: which signals count, how they are scored, and what the page and AI are given."""
import contextlib
import csv
import datetime as dt
import io
import json
import os
import random
import sys
import tempfile
import time
import types
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd

import backtests
import prices as px
import research_copilot as ai
import server as sv
import strategy_research as sr
import strategy_research_page as srp

PT = ZoneInfo("America/Los_Angeles")
NOW = dt.datetime(2026, 12, 31, 22, 0, tzinfo=dt.timezone.utc)   # after the Dec 31 close


def session_days(start, end):
    from paper_trading.market import exchange
    return [s.date().isoformat() for s in exchange().sessions_in_range(start, end)]


DAYS = session_days("2026-10-01", "2026-12-31")


@contextlib.contextmanager
def engine():
    """vbt_service.engine, on the licensed runtime when installed and otherwise on a stand-in that does the
    one thing these jobs ask of it: the return of buying with all cash and selling once, with fees."""
    try:
        import vectorbtpro  # noqa: F401
        from vbt_service import engine as module
        yield module
        return
    except ModuleNotFoundError:
        pass

    class Portfolio:
        @staticmethod
        def from_signals(frame, *, entries, exits, fees, init_cash, cash_sharing):
            assert entries.iloc[0].all() and exits.iloc[1].all() and not cash_sharing
            shares = init_cash / (frame.iloc[0] * (1 + fees))
            return SimpleNamespace(total_return=shares * frame.iloc[1] * (1 - fees) / init_cash - 1)

    vbt = types.ModuleType("vectorbtpro")
    vbt.Portfolio, vbt.__version__ = Portfolio, "stand-in"
    enums = types.ModuleType("vectorbtpro.portfolio.enums")
    enums.TradeStatus = object
    fakes = {"vectorbtpro": vbt, "vectorbtpro.portfolio": types.ModuleType("vectorbtpro.portfolio"), "vectorbtpro.portfolio.enums": enums}
    with patch.dict(sys.modules, fakes):
        sys.modules.pop("vbt_service.engine", None)
        import importlib
        yield importlib.import_module("vbt_service.engine")
    sys.modules.pop("vbt_service.engine", None)
    import vbt_service
    if hasattr(vbt_service, "engine"):
        del vbt_service.engine


class Service:
    """The backtest service in this process: the real request builder and the real engine."""

    def __init__(self, calculate):
        self.calculate, self.jobs, self.batches = calculate, {}, []

    def __call__(self, path, data=None, timeout=12):
        from vbt_service import api
        if path == "/research":
            batch = api.ResearchBatch(**json.loads(json.dumps(data)))
            self.batches.append(batch)
            ids = []
            for scenario in batch.scenarios:
                request = api.research_request(batch, scenario)
                ids.append(str(uuid.uuid4()) if request else None)
                if request:
                    self.jobs[ids[-1]] = dict(result=json.loads(json.dumps(self.calculate(request))), error=None)
            return {"ids": ids}
        if path.startswith("/research?ids="):
            keys = path.split("=")[1].split(",")
            return dict(done=len(keys), total=len(keys), jobs={k: self.jobs[k] for k in keys})
        raise AssertionError(path)


class World:
    """A results folder and a Massive price store holding made-up prices."""

    def __init__(self, seed=7, symbols=12, root=None):
        self.root = Path(root or tempfile.mkdtemp())
        rng = random.Random(seed)
        self.results_dir = self.root / "results"
        self.results_dir.mkdir(parents=True, exist_ok=True)
        self.prices, self.finviz = px.PriceStore(self.root.parent / (self.root.name + "-prices"), 400), None
        self.bars = {}
        for name in ["SPY"] + [f"S{i:02d}" for i in range(symbols)]:
            close, step = 20 + rng.random() * 80, 0.008 if name == "SPY" else 0.035
            for day in DAYS:
                opened = close * (1 + rng.gauss(0, step / 2))
                close = opened * (1 + rng.gauss(0, step))
                self.bars.setdefault(day, {})[name] = dict(
                    o=round(opened, 2), h=round(max(opened, close) * (1 + rng.random() * step), 2),
                    l=round(min(opened, close) * (1 - rng.random() * step), 2), c=round(close, 2), v=1_000_000)
        self.store()

    def store(self):
        index = {}
        for day, rows in self.bars.items():
            self.prices._write_day(day, [dict(T=s, **b) for s, b in rows.items()])
            index[day] = len(rows)
        self.prices._save_index(index)

    def results(self, limit=None):
        import strategies as sm
        return [sm.read_meta(p) for p in sorted(self.results_dir.iterdir(), reverse=True)]

    def run(self, day, strategy, symbols, clock="133000", closes=None, **meta):
        rid = f"{day}_{clock}_{strategy}"
        folder = self.results_dir / rid
        folder.mkdir()
        local = dt.datetime.fromisoformat(f"{day}T{clock[:2]}:{clock[2:4]}:{clock[4:]}").replace(tzinfo=PT)
        info = dict(id=rid, strategy=strategy, status="ok", mode="close", asof=day, price_source="massive", strategy_sha256="a",
                    started_utc=local.astimezone(dt.timezone.utc).isoformat(), finished_utc=local.astimezone(dt.timezone.utc).isoformat())
        (folder / "meta.json").write_text(json.dumps(dict(info, **meta)))
        with (folder / "signals.csv").open("w", newline="") as fh:
            out = csv.writer(fh)
            out.writerow(["Ticker", "Status", "Close"])
            for s in symbols:
                out.writerow([s, "BUY", (closes or {}).get(s, "")])
            out.writerow(["SPY", "NO SIGNAL", ""])
        return rid


def settings(**extra):
    return dict(dict(strategy="", start="2026-10-01", end="2026-12-31", hold=10, target=10.0, stop=5.0), **extra)


def by_hand(world, symbol, day, hold, target, stop):
    """The exit rule written out again from its description, straight from the made-up prices."""
    i = DAYS.index(day)
    if i + hold >= len(DAYS):
        return None
    buy = world.bars[day][symbol]["c"]
    # Rounded so that a price sitting exactly on a limit counts as reaching it (20 x 1.1 is not 22 in binary).
    up = round(buy * (1 + target / 100), 9) if target else float("inf")
    down = round(buy * (1 - stop / 100), 9) if stop else 0
    for n, d in enumerate(DAYS[i + 1:i + 1 + hold], 1):
        b = world.bars[d][symbol]
        sell = b["o"] if b["o"] <= down or b["o"] >= up else down if b["l"] <= down else up if b["h"] >= up else b["c"] if n == hold else None
        if sell is not None:
            spy = world.bars[d]["SPY"]["c"] / world.bars[day]["SPY"]["c"] - 1
            return (sell / buy - 1) * 100, d, spy * 100


class Scoring(unittest.TestCase):
    def score(self, world, **extra):
        chosen = settings(**extra)
        with engine() as module, patch.object(backtests, "service", Service(module.calculate)) as service:
            data = sr.collect(world, chosen, sv.signal_tickers, PT, NOW)
            rules = sr.scenarios(chosen)
            ids = service("/research", sr.batch(data, rules))["ids"]
            return sr.summarize(chosen, data, rules, sr._wait(ids))

    def test_every_trade_and_comparison_matches_a_hand_calculation(self):
        world, rng, expected = World(), random.Random(3), []
        for day in DAYS[::3]:
            for strategy in ("alpha", "beta"):
                picks = rng.sample([f"S{i:02d}" for i in range(12)], 4)
                world.run(day, strategy, picks)
                expected += [(strategy, day, s) for s in picks]
        for hold, target, stop in ((10, 10.0, 5.0), (7, None, 4.0), (5, 6.0, None), (12, None, None)):
            with self.subTest(hold=hold, target=target, stop=stop):
                out = self.score(world, hold=hold, target=target, stop=stop)
                got = {(t["strategy"], t["signal_day"], t["symbol"]): t for t in out["trades"]}
                self.assertEqual(set(got), set(expected))
                results = []
                for key in expected:
                    hand = by_hand(world, key[2], key[1], hold, target, stop)
                    if hand is None:
                        self.assertEqual(got[key]["status"], "recent")
                        continue
                    self.assertAlmostEqual(got[key]["ret"], hand[0], places=6)
                    self.assertEqual(got[key]["exit_day"], hand[1])
                    self.assertAlmostEqual(got[key]["spy"], hand[2], places=6)
                    results.append(hand)
                o, wins = out["overall"], sum(r[0] > 0 for r in results)
                self.assertEqual((o["n"], o["won"], o["lost"]), (len(results), wins, len(results) - wins))
                self.assertAlmostEqual(o["win"], 100 * wins / len(results))
                self.assertAlmostEqual(o["avg"], sum(r[0] for r in results) / len(results), places=6)
                self.assertAlmostEqual(o["beat"], 100 * sum(r[0] > r[2] for r in results) / len(results))
                self.assertEqual(sum(o["ends"].values()), o["n"])
                self.assertEqual(sum(r["n"] for r in out["runs"]), o["n"])
                self.assertEqual(sum(s["n"] for s in out["strategies"]), o["n"])
                self.assertEqual(sum(p["n"] for p in out["periods"]["items"]), o["n"])
                for row in out["grid"]:
                    for cell in row["cells"]:
                        hand = [by_hand(world, s, d, hold, row["target"], cell["stop"]) for _, d, s in expected]
                        hand = [h[0] for h in hand if h]
                        self.assertEqual(cell["n"], len(hand))
                        self.assertAlmostEqual(cell["avg"], sum(hand) / len(hand), places=6)
                        self.assertAlmostEqual(cell["win"], 100 * sum(h > 0 for h in hand) / len(hand))
                for h in out["holds"]:
                    hand = [x[0] for _, d, s in expected if (x := by_hand(world, s, d, h["hold"], target, stop))]
                    self.assertEqual(h["n"], len(hand))
                    self.assertAlmostEqual(h["avg"], sum(hand) / len(hand), places=6)

    def test_money_made_without_reaching_the_target_is_a_win(self):
        world = World()
        day = DAYS[0]
        for n, d in enumerate(DAYS[:6]):
            price = 100 + n  # up 1% a day: +5% on day five, short of a 10% target
            world.bars[d]["S00"] = dict(o=price, h=price, l=price, c=price, v=1000)
        world.store()
        world.run(day, "alpha", ["S00"])
        out = self.score(world, hold=5)
        self.assertEqual((out["overall"]["won"], out["overall"]["ends"]["up"]), (1, 1))
        self.assertAlmostEqual(out["trades"][0]["ret"], 5.0)

    def test_a_recent_stop_does_not_count_before_its_holding_period_ends(self):
        world = World()
        day = DAYS[-3]
        for d in DAYS[-2:]:
            world.bars[d]["S00"] = {k: world.bars[day]["S00"]["c"] * 0.8 for k in "ohlc"}
        world.store()
        world.run(DAYS[0], "alpha", ["S01"])
        world.run(day, "alpha", ["S00"])
        out = self.score(world)
        self.assertEqual((out["overall"]["n"], out["overall"]["recent"]), (1, 1))


class Collecting(unittest.TestCase):
    def collect(self, world, **extra):
        return sr.collect(world, settings(**extra), sv.signal_tickers, PT, NOW)

    def test_filters_repeats_and_runs_that_cannot_be_scored(self):
        world = World()
        world.run("2026-10-05", "alpha", ["S00", "S01"], "120000")
        world.run("2026-10-05", "alpha", ["S01", "S02"], "133000", strategy_sha256="b")
        world.run("2026-10-05", "beta", ["S01"])
        world.run("2026-10-06", "alpha", ["S03"], mode="intraday")
        world.run("2026-10-07", "alpha", ["S03"], candles="3d")
        world.run("2026-10-08", "alpha", ["S03"], status="error")
        world.run("2026-10-09", "alpha", [])
        world.run("2026-10-12", "alpha", ["S03"], status="running")
        world.run("2026-11-02", "alpha", ["S03"])
        data = self.collect(world, end="2026-10-31")
        self.assertEqual([(t["strategy"], t["symbol"], t["run"][11:17]) for t in data["trades"]],
                         [("alpha", "S00", "120000"), ("alpha", "S01", "120000"), ("alpha", "S02", "133000"), ("beta", "S01", "133000")])
        self.assertEqual(data["skipped"], dict(intraday=1, candles=1, failed=1, empty=1))
        self.assertEqual((data["duplicates"], data["changed"]), (1, ["alpha"]))
        self.assertEqual({t["strategy"] for t in self.collect(world, strategy="beta")["trades"]}, {"beta"})

    def test_finviz_run_is_used_only_where_its_close_agrees(self):
        world = World()
        close = {s: world.bars["2026-10-05"][s]["c"] for s in ("S00", "S01", "S02")}
        world.run("2026-10-05", "alpha", ["S00", "S01", "S02"], price_source="finviz",
                  closes={"S00": round(close["S00"], 1), "S01": close["S01"] * 10})
        (world.results_dir / "2026-10-05_133000_alpha" / "history_cache.json").write_text(
            json.dumps({"history": {"2026-10-05": {"S02": {"c": close["S02"]}}}}))
        data = self.collect(world)
        self.assertEqual([t["symbol"] for t in data["trades"]], ["S00", "S02"])
        self.assertEqual(data["conflicts"], 1)

    def test_split_is_left_out_and_a_real_crash_is_kept(self):
        world = World()
        for i, d in enumerate(DAYS):
            world.bars[d]["S00"] = dict(o=2 if i < 5 else 20, h=2 if i < 5 else 20, l=2 if i < 5 else 20, c=2 if i < 5 else 20, v=1e6 if i < 5 else 1e5)
            world.bars[d]["S01"] = dict(o=50 if i < 5 else 25, h=50 if i < 5 else 25, l=50 if i < 5 else 25, c=50 if i < 5 else 25, v=1e6 if i != 5 else 3e7)
        world.store()
        world.run(DAYS[2], "alpha", ["S00", "S01"])
        data = self.collect(world)
        self.assertEqual(([t["symbol"] for t in data["trades"]], data["splits"]), (["S01"], 1))

    def test_quiet_days_repeat_the_close_and_a_delisting_stays_unpriced(self):
        raw = {"d0": dict(o=5, h=5, l=5, c=5), "d1": dict(o=6, h=7, l=5, c=6), "d3": dict(o=8, h=8, l=8, c=8)}
        self.assertEqual(sr.finished_bars(raw, ["d0", "d1", "d2", "d3", "d4"]), [[6, 7, 5, 6], [6] * 4, [8] * 4, [None] * 4])

    def test_messages_when_there_is_nothing_to_score(self):
        world = World()
        with self.assertRaisesRegex(ValueError, "No BUY signals"):
            self.collect(world)
        world.run("2026-10-05", "alpha", ["NOPE"])
        with self.assertRaisesRegex(ValueError, "usable price"):
            self.collect(world)
        with patch.object(sr, "MAX_TRADES", 0), self.assertRaisesRegex(ValueError, "too many"):
            self.collect(world)


class Form(unittest.TestCase):
    def test_bad_input_is_explained(self):
        good = dict(strategy="alpha", start="2026-10-01", end="2026-10-31", hold="10", target="10", stop="5%")
        self.assertEqual(sr.parse(good, {"alpha"})["stop"], 5)
        self.assertIsNone(sr.parse(dict(good, target=" "), {"alpha"})["target"])
        for change, message in ((dict(strategy="x"), "saved runs"), (dict(start=""), "both run dates"), (dict(start="2026-02-31"), "both run dates"),
                                (dict(start="2026-11-01"), "on or before"), (dict(start="2025-09-25"), "at most 400 days"), (dict(hold="61"), "1 to 60"), (dict(hold="x"), "1 to 60"),
                                (dict(target="-3"), "above 0"), (dict(target="nan"), "above 0"), (dict(stop="100"), "up to 99")):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, message):
                sr.parse(dict(good, **change), {"alpha"})

    def test_default_dates_end_yesterday_and_start_three_months_earlier(self):
        for today, dates in (("2027-01-02", ("2026-10-01", "2027-01-01")), ("2026-06-01", ("2026-02-28", "2026-05-31")), ("2026-12-31", ("2026-09-30", "2026-12-30"))):
            self.assertEqual(srp.default_dates(today), dates)
        heading = lambda start: srp.title(dict(settings=settings(start=start)), str)
        self.assertEqual((heading("2025-11-25"), heading("2026-10-01")), ("All strategies, Nov 25, 2025 to Dec 31, 2026", "All strategies, Oct 1 to Dec 31, 2026"))
        sr.parse(dict(strategy="", start="2025-09-26", end="2026-10-31", hold="5"), set())   # exactly 400 days

    def test_all_scenarios_fit_one_batch(self):
        rules = sr.scenarios(settings(hold=33, target=7.5, stop=1.5))
        self.assertEqual(rules[0], (33, 7.5, 1.5))
        self.assertEqual(len(rules), len(set(rules)))
        self.assertLessEqual(len(rules), 40)


class Numbers(unittest.TestCase):
    def test_numbers_missing_from_the_evidence_are_reported(self):
        facts = {"E2": dict(win_rate="43%", trades=1102, average="−0.2%")}
        self.assertEqual(ai.unmatched_numbers(["43% of 1,102 trades won, averaging −0.2%. There are 3 reasons."], facts), [])
        self.assertEqual(ai.unmatched_numbers(["About 57% lost, or 628."], facts), ["57", "628"])
        self.assertEqual(ai.unmatched_numbers(["Nothing at 15%."], facts, "What about 15%?"), [])

    def test_reasoning_models_get_room_to_answer(self):
        self.assertEqual(ai._limits("gpt-4.1-mini"), (1400, 45))
        self.assertEqual(ai._limits("gpt-6-astra"), (16000, 240))


SUMMARY = dict(headline="These signals are explained here.", sections=[dict(title=t, text=f"About {t.lower()} <b>x</b>.") for t in ai.SUMMARY_SECTIONS])


@contextlib.contextmanager
def site(tmp=None):
    """The real web server over made-up runs, with the backtest service and OpenAI replaced."""
    from test_server import LiveServer
    host = LiveServer(tmp=tmp)
    st = host.app.strategies
    world = World(root=st.root)
    st.prices, rng = world.prices, random.Random(5)
    for day in DAYS[::2]:
        for strategy in ("ssl_hybrid", "nqqe_banker_scanner", "fmfi_scanner"):
            world.run(day, strategy, rng.sample([f"S{i:02d}" for i in range(12)], 5))
    host.app.clock = lambda: NOW
    answers = []

    def openai(instructions, content, schema=None):
        answers.append(content)
        return "test-model", json.dumps(SUMMARY) if schema else "The answer is 987%."

    env = dict(VBT_SERVICE_URL="http://vbt", VBT_SERVICE_TOKEN="t", OPENAI_API_KEY="test")
    collect = sr.collect
    try:
        with engine() as module, patch.object(backtests, "service", Service(module.calculate)), patch.dict(os.environ, env), \
                patch.object(ai, "_request", openai), patch.object(sr, "collect", lambda *a: collect(*a, now=NOW)):
            yield host, answers
            settle()
    finally:
        host.close()


def settle():
    deadline = time.monotonic() + 60
    while sr._ACTIVE and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not sr._ACTIVE


class Page(unittest.TestCase):
    FORM = dict(strategy="", start="2026-10-01", end="2026-12-31", hold="10", target="10", stop="5")

    def test_research_summary_questions_and_downloads(self):
        with site() as (host, answers):
            get = lambda path: host.request("GET", path)
            post = lambda path, form: host.request("POST", path, form=form)
            r, body = get(srp.PATH)
            self.assertEqual(r.status, 200)
            self.assertIn(b"aria-current='page'><svg", body)
            self.assertNotIn(b"Win rate by", body)

            r, _ = post(srp.PATH + "/run", self.FORM)
            self.assertEqual(r.status, 303)
            link = r.getheader("Location")
            settle()
            record = sr.load(host.app.strategies, link.split("=")[1])
            self.assertEqual(record["status"], "done", record.get("error"))
            o = record["results"]["overall"]
            html = get(link)[1].decode()
            for text in (f"<strong>{sr.pct(o['win'])}</strong>", f"{o['won']:,} won, {o['lost']:,} lost", "Ssl hybrid", "Write AI summary", "About 33% needed"):
                self.assertIn(text, html)
            self.assertIn("name='start' type='date' value='2026-10-01'", html)
            opened = get(srp.PATH)[1].decode()   # the newest research opens by itself, with fresh dates in the form
            self.assertIn(f"{o['won']:,} won, {o['lost']:,} lost", opened)
            self.assertIn("name='start' type='date' value='2026-09-30'", opened)
            self.assertIn("name='end' type='date' value='2026-12-30'", opened)

            r, _ = post(srp.PATH + "/ai", dict(id=record["id"]))
            self.assertEqual(r.status, 303)
            settle()
            self.assertEqual(answers[0]["E2 overall"]["win_rate"], sr.pct(o["win"]))
            post(srp.PATH + "/ai", dict(id=record["id"], question="Which <week> was worst?"))
            settle()
            html = get(link)[1].decode()
            self.assertIn("These signals are explained here.", html)
            self.assertIn("&lt;b&gt;x&lt;/b&gt;", html)
            self.assertIn("Which &lt;week&gt; was worst?", html)
            self.assertIn("Check before relying on this: 987 does not appear", html)

            r, body = get(link + "&download=csv")
            self.assertIn("All strategies research trades 2026-10-01 to 2026-12-31.csv", r.getheader("Content-Disposition"))
            rows = list(csv.DictReader(io.StringIO(body.decode())))
            self.assertEqual(sum(x["Result"] == "Won" for x in rows), o["won"])
            self.assertEqual(sum(x["Result"] == "Lost" for x in rows), o["lost"])
            self.assertEqual(sum(x["Result"] == "Too recent" for x in rows), o["recent"])
            r, body = get(link + "&download=report")
            self.assertIn(b"These signals are explained here.", body)
            self.assertNotIn(b"<form", body)
            self.assertNotIn(b"<script", body)

    def test_mistakes_and_failures_are_shown_on_the_page(self):
        with site() as (host, _):
            r, body = host.request("POST", srp.PATH + "/run", form=dict(self.FORM, target="-1"))
            self.assertEqual(r.status, 400)
            self.assertIn(b"Take profit at: enter a percentage above 0", body)
            self.assertIn(b"value='-1'", body)
            self.assertEqual(host.request("GET", srp.PATH + "?id=" + "0" * 32)[0].status, 404)
            self.assertEqual(host.request("GET", srp.PATH + "?id=../x")[0].status, 404)
            self.assertEqual(host.request("POST", srp.PATH + "/ai", form={})[0].status, 400)
            self.assertEqual(host.request("POST", srp.PATH + "/run", auth=None, form=self.FORM)[0].status in (302, 303, 401), True)
            with patch.object(backtests, "service", side_effect=ValueError("The backtest service is unavailable.")):
                r, _ = host.request("POST", srp.PATH + "/run", form=self.FORM)
                settle()
            self.assertIn(b"The backtest service is unavailable.", host.request("GET", r.getheader("Location"))[1])

    def test_no_finished_trades_says_when_the_first_will_finish(self):
        with site() as (host, _):
            r, _ = host.request("POST", srp.PATH + "/run", form=dict(self.FORM, start="2026-12-29"))
            settle()
            html = host.request("GET", r.getheader("Location"))[1].decode()
            self.assertIn("No trades have finished yet. The oldest BUY signal here is from Dec 30", html)
            self.assertIn("ends at the close on Jan 14, 2027", html)   # Jan 1 is a holiday

    def test_interrupted_research_says_so(self):
        with site() as (host, _):
            key = "a" * 32
            sr.save(host.app.strategies, dict(id=key, created="2026-12-31T00:00:00+00:00", settings=settings(), status="running"))
            self.assertIn(b"interrupted by a restart", host.request("GET", srp.PATH + "?id=" + key)[1])


@unittest.skipUnless(os.environ.get("PORTAL_BROWSER_TEST") == "1", "opt-in browser check")
class Browser(unittest.TestCase):
    def test_whole_flow_in_chrome(self):
        from playwright.sync_api import sync_playwright
        shots = os.environ.get("SCREENSHOT_DIR")
        with site() as (host, _), sync_playwright() as p:
            chrome = p.chromium.launch(channel="chrome")
            page = chrome.new_page(viewport=dict(width=1440, height=1000), http_credentials=dict(username="admin", password="pw-123"))
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            base = f"http://127.0.0.1:{host.port}"
            page.goto(base + "/login")
            page.fill("input[name=username]", "admin")
            page.fill("input[name=password]", "pw-123")
            page.click("button[type=submit]")
            page.goto(base + "/strategies")
            page.click(".studio-tabs a:has-text('Research')")
            page.wait_for_url("**" + srp.PATH)
            dates = lambda: (page.input_value("[name=start]"), page.input_value("[name=end]"), page.input_value("#sr-days"))
            self.assertEqual(dates(), ("2026-09-30", "2026-12-30", "91"))
            page.fill("#sr-days", "60")
            self.assertEqual(dates(), ("2026-10-31", "2026-12-30", "60"))
            page.fill("[name=start]", "2026-12-01")
            self.assertEqual(dates()[2], "29")
            page.fill("#sr-days", "401")
            self.assertEqual(dates()[0], "2026-12-01")
            page.click("text=Run research")
            self.assertFalse(page.evaluate("document.getElementById('sr-days').checkValidity()"))
            self.assertTrue(page.url.endswith(srp.PATH), "401 days must not be submitted")
            page.fill("#sr-days", "400")
            self.assertEqual(dates()[0], "2025-11-25")
            page.click("text=Run research")
            page.wait_for_selector("text=Win rate by week", timeout=30000)
            page.click("text=Write AI summary")
            page.wait_for_selector("text=These signals are explained here.", timeout=30000)
            page.click("#runs nav a:has-text('Older')")
            page.wait_for_selector("#runs >> text=Showing")
            page.locator("#runs tbody a").nth(2).click()
            self.assertEqual(page.locator("#runs tbody tr").nth(2).get_attribute("class"), "sr-on")
            with page.expect_download() as got:
                page.click("text=Download report")
            self.assertTrue(got.value.suggested_filename.endswith(".html"))
            if shots:
                got.value.save_as(Path(shots) / "report.html")
            for theme, width in (("dark", 1440), ("light", 1440), ("dark", 390)):
                page.set_viewport_size(dict(width=width, height=900))
                page.evaluate("t => { document.documentElement.dataset.theme = t }", theme)
                over = page.evaluate("document.documentElement.scrollWidth - innerWidth")
                self.assertLessEqual(over, 0, f"{theme} {width} scrolls sideways")
                if shots:
                    page.screenshot(path=str(Path(shots) / f"research-{theme}-{width}.png"), full_page=True)
            self.assertEqual(errors, [])
            chrome.close()


if __name__ == "__main__":
    unittest.main()
