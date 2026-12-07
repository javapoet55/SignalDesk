"""A backtest can choose which of a strategy's named buy conditions (SIGNALS) it trades."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import backtest_dashboard
import backtests
import strategy_runner
import vectorbt_workspace as vb
from test_vbt_auto_refresh import DAYS, DONE, INFO

# "Buy" fires on the 4th of the month and "BB" on the 5th.
STRATEGY = '''
SIGNALS = ("Buy", "BB")
STATUS_ON = ("Buy",)
def finviz_signals(tickers, day, cache):
    fired = {"Buy": day.endswith("-04"), "BB": day.endswith("-05")}
    return [dict(Ticker=t, Status="BUY" if any(fired[n] for n in STATUS_ON) else "NO SIGNAL",
                 Buy="Yes" if fired["Buy"] else "", BB="Yes" if fired["BB"] else "") for t in tickers]
'''
PLAIN = "def finviz_signals(tickers, day, cache):\n    return []\n"
META = {"s": {"kind": "generic", "file": "s.py", "signals": ["Buy", "BB"], "signals_default": ["Buy"]},
        "plain": {"kind": "generic", "file": "plain.py"}}


def check(body):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "s.py"
        path.write_text(body)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            strategy_runner.cmd_check(path)
        return json.loads(out.getvalue())


class StrategyDeclaresSignals(unittest.TestCase):
    def test_check_reports_the_names_and_the_default(self):
        info = check(STRATEGY)
        self.assertEqual((info["kind"], info["signals"], info["signals_default"]), ("generic", ["Buy", "BB"], ["Buy"]))
        self.assertNotIn("signals", check(PLAIN))

    def test_check_rejects_a_bad_declaration(self):
        self.assertIn("SIGNALS must list 1 to 12 different", check(STRATEGY.replace('("Buy", "BB")', '("Buy", "Buy")'))["error"])
        self.assertIn("SIGNALS must list 1 to 12 different", check(STRATEGY.replace('("Buy", "BB")', '("Buy,BB",)'))["error"])
        self.assertIn("also needs STATUS_ON", check(STRATEGY.replace('STATUS_ON = ("Buy",)', ""))["error"])
        self.assertIn("also needs STATUS_ON", check(STRATEGY.replace('STATUS_ON = ("Buy",)', 'STATUS_ON = ("Sell",)'))["error"])


class ChoiceOnTheForm(unittest.TestCase):
    st = SimpleNamespace(meta=lambda: META)

    def test_names_are_matched_ordered_and_defaulted(self):
        pick = lambda text, rule="s": backtests.buy_signals(self.st, rule, text)
        self.assertEqual(pick(""), ["Buy"])
        self.assertEqual(pick(" bb , BUY, bb"), ["Buy", "BB"])
        self.assertEqual(pick("BB"), ["BB"])
        self.assertEqual(pick("", "plain"), [])
        with self.assertRaisesRegex(ValueError, r"^Unknown buy signal BBB\. This strategy offers: Buy, BB\.$"):
            pick("BBB, bb")
        with self.assertRaisesRegex(ValueError, "single buy condition"):
            pick("Buy", "plain")

    def test_picker_lists_each_strategys_names(self):
        choices = {"s": {"signals": ["Buy", "BB"], "default": ["Buy"]}}
        html = vb.controls([], "custom", {}, [], True, {}, ("plain", "s"), choices)
        self.assertIn("<div class='vb-signals' data-strategy='plain' data-signals='{&quot;s&quot;:", html)
        self.assertIn("name='buy_signals' value='' placeholder='Strategy default' disabled", html)  # "plain" is selected first
        html = vb.controls([], "custom", {}, [], True, {"custom_strategy": "s", "buy_signals": "BB"}, ("plain", "s"), choices)
        self.assertIn("<div class='vb-signals' data-strategy='s' ", html)
        self.assertIn("name='buy_signals' value='BB' placeholder='Strategy default' title=", html)
        self.assertNotIn("vb-signals", vb.controls([], "custom", {}, [], True, {}, ("plain",), {}))
        self.assertIn("form.elements.buy_signals", vb.SCRIPT)


class Submission(unittest.TestCase):
    def submit(self, **fields):
        seen = {}

        def custom_prices(st, strategy, *_):
            return {}, {"strategy": strategy, "asof": "2026-11-30"}

        def custom_dataset(st, history, meta, *_):
            seen["custom"] = meta
            return dict(strategy=meta["strategy"], run="custom", symbol="ABC", bars=[], buy_signals=meta["signals"])

        def dataset(*args, **kwargs):
            seen["saved"] = kwargs
            return dict(strategy="s", run="r", symbol="ABC", bars=[], source="Historical date-range replay")

        class Root:
            def __truediv__(self, other):
                return SimpleNamespace(is_symlink=lambda: False)

        st = SimpleNamespace(results_dir=Root(), meta=lambda: META)
        form = dict(dict(rid="custom", custom_strategy="s", symbols="ABC", holds="5", commission="0",
                         start="2026-11-02", end="2026-11-13"), **fields)
        with (patch.object(backtests, "custom_prices", custom_prices), patch.object(backtests, "custom_dataset", custom_dataset),
              patch.object(backtests, "dataset", dataset), patch.object(vb.sm, "read_meta", lambda _: {"strategy": "s"}),
              patch.object(backtests, "service", lambda path, data=None: seen.setdefault("sent", data) and {"id": "k"})):
            vb.submit_all(st, form, lambda _: ["ABC"])
        return seen

    def test_custom_replay_carries_the_choice(self):
        seen = self.submit(buy_signals="bb, Buy")
        self.assertEqual(seen["custom"]["signals"], ["Buy", "BB"])
        self.assertEqual(seen["sent"]["buy_signals"], ["Buy", "BB"])
        self.assertEqual(self.submit()["custom"]["signals"], [])  # blank: the strategy's own default stays in force
        with self.assertRaisesRegex(ValueError, "Unknown buy signal Sell"):
            self.submit(buy_signals="Sell")

    def test_saved_run_needs_a_date_range_for_a_different_choice(self):
        run = "2026-10-01_000000_daily"
        self.assertEqual(self.submit(rid=run, buy_signals="BB")["saved"]["signals"], ["BB"])
        self.assertNotIn("signals", self.submit(rid=run)["saved"])
        self.assertNotIn("signals", self.submit(rid=run, buy_signals="Buy", start="", end="")["saved"])  # the default
        with self.assertRaisesRegex(ValueError, r"^Choose a date range to pick buy signals\."):
            self.submit(rid=run, buy_signals="BB", start="", end="")


class Replay(unittest.TestCase):
    def replay(self, signals=None, meta=META, fired=None):
        from strategy_runner import main

        def run_inline(args, cwd, log, *_):
            with open(log, "a") as handle, contextlib.redirect_stderr(handle), contextlib.redirect_stdout(handle):
                return main(args), ""

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "s.py").write_text(STRATEGY)
            cache = root / "c.json"
            cache.write_text(json.dumps({"history": {f"2026-11-{d:02d}": {"ABC": {"o": 10, "c": 10}} for d in range(2, 8)}}))
            st = SimpleNamespace(scripts_dir=root, timeout=900, mem_mb=512, meta=lambda: meta)
            request = {"strategy": "s", "asof": "2026-11-30", **({"signals": signals} if signals else {})}
            with patch("strategies.run_sandboxed", side_effect=run_inline), patch("strategies._chown_nobody"):
                extra = {} if fired is None else {"triggers": fired}
                return sorted(backtests.replay(st, request, cache, "ABC", 6, **extra)[0])

    def test_the_chosen_conditions_decide_the_buy_days(self):
        self.assertEqual(self.replay(), ["2026-11-04"])
        self.assertEqual(self.replay(["BB"]), ["2026-11-05"])
        self.assertEqual(self.replay(["Buy", "BB"]), ["2026-11-04", "2026-11-05"])

    def test_each_buy_day_records_the_signal_that_fired(self):
        fired = {}
        self.replay(["Buy", "BB"], fired=fired)
        self.assertEqual(fired, {"ABC": {"2026-11-04": ["Buy"], "2026-11-05": ["BB"]}})
        fired = {}
        self.replay(["BB"], fired=fired)  # "Buy" also fired on the 4th, but it was not chosen
        self.assertEqual(fired, {"ABC": {"2026-11-05": ["BB"]}})

    def test_a_strategy_can_name_the_signals_in_one_field(self):
        mod = SimpleNamespace(SIGNALS=("Buy", "BB", "BBB"), STATUS_ON=("BBB", "Buy"))
        fired = lambda row: strategy_runner.fired_signals(mod, row)
        self.assertEqual(fired({"Triggered": "BBB; Buy; BB"}), ["Buy", "BBB"])  # the strategy's order, active names only
        self.assertEqual(fired({"Triggered": ["BBB"]}), ["BBB"])
        self.assertEqual(fired({"Buy": True, "BBB": "yes", "BB": "Yes"}), ["Buy", "BBB"])
        self.assertEqual(fired({"Buy": "", "BBB": "No"}), [])
        self.assertEqual(strategy_runner.fired_signals(SimpleNamespace(), {"Buy": "Yes"}), [])

    def test_a_name_the_strategy_does_not_offer_is_refused(self):
        with self.assertRaisesRegex(ValueError, "does not offer the chosen buy signals"):
            self.replay(["BBB"])
        stale = {"s": dict(META["s"], signals=["Buy", "BB", "BBB"])}  # saved details are newer than the file
        with self.assertRaisesRegex(ValueError, r"The strategy does not offer the buy signal BBB\."):
            self.replay(["BBB"], stale)


class TradeColumns(unittest.TestCase):
    """Each trade in the report says which signal fired and which price bars it was calculated on."""

    def metrics(self, **info):
        job = {"inputs": dict(INFO, source="Historical date-range replay", **info), "result": DONE, "error": None}
        return job, backtest_dashboard.result_html(job, "/x", metrics_only=True)

    def test_signal_and_bars_follow_the_standard_columns(self):
        # The fixture trade is entered on the 2nd day. With a next-open entry its signal bar is the 1st.
        fired = {"ABC": {DAYS[0]: ["Buy", "BB"], DAYS[1]: ["BBB"]}}
        job, m = self.metrics(buy_signals=["Buy", "BB", "BBB"], signal_triggers=fired, candle_days=2)
        self.assertEqual(m["rows"][0][9:], ["Buy + BB", "2-day"])
        self.assertEqual(vb.trade_headers(job["inputs"])[-2:], ["Signal", "Price bars"])
        html = backtest_dashboard.result_html(job, "/x")
        for text in ("<th scope='col'>Signal</th><th scope='col'>Price bars</th>",
                     "<td class=''>Buy + BB</td><td class=''>2-day</td>", "2-day bars · VectorBT PRO test",
                     "<dt>Price bars</dt><dd>2-day</dd>", "<dt>Buy signals</dt><dd>Buy, BB, BBB</dd>"):
            self.assertIn(text, html)
        csv_text = vb.export("csv", job["inputs"], m).decode("utf-8-sig")
        self.assertEqual(csv_text.splitlines()[0].split(",")[-2:], ["Signal", "Price bars"])
        self.assertEqual(csv_text.splitlines()[1].split(",")[-2:], ["Buy + BB", "2-day"])

        _, m = self.metrics(buy_signals=["Buy", "BB", "BBB"], signal_triggers=fired, entry_basis="signal_close",
                            profit_target_pct=2.0)
        self.assertEqual(m["rows"][0][10:], ["BBB", "Daily"])  # after the target outcome in column 9
        self.assertEqual(len(m["rows"][0]), 12)

    def test_fallbacks(self):
        _, m = self.metrics(buy_signals=["BB"])  # an older backtest: one condition chosen, nothing recorded
        self.assertEqual(m["rows"][0][9:], ["BB", "Daily"])
        _, m = self.metrics(buy_signals=["Buy", "BB"])
        self.assertEqual(m["rows"][0][9:], ["—", "Daily"])
        job, m = self.metrics()  # a strategy with a single buy condition
        self.assertEqual(m["rows"][0][9:], ["Daily"])
        self.assertEqual(vb.trade_headers(job["inputs"])[-1], "Price bars")
        self.assertIn("<small>Daily · VectorBT PRO test</small>", backtest_dashboard.result_html(job, "/x"))


class Report(unittest.TestCase):
    def test_request_model_keeps_the_choice(self):
        from pydantic import ValidationError
        from vbt_service.api import Research

        bars = [dict(day=f"2026-11-0{d}", open=1, close=1, signal=False) for d in range(2, 6)]
        base = dict(run="custom", strategy="s", version="v", symbol="ABC", holds=[5], fee_bps=0, observed_days=4, bars=bars)
        self.assertEqual(Research(**base, buy_signals=["Buy", "BB"]).model_dump()["buy_signals"], ["Buy", "BB"])
        self.assertEqual(Research(**base).model_dump()["buy_signals"], [])
        with self.assertRaises(ValidationError):
            Research(**base, buy_signals=["x"] * 13)
        fired = {"ABC": {"2026-11-03": ["Buy", "BB"]}}
        self.assertEqual(Research(**base, signal_triggers=fired).model_dump()["signal_triggers"], fired)
        self.assertEqual(Research(**base).model_dump()["signal_triggers"], {})
        with self.assertRaises(ValidationError):
            Research(**base, signal_triggers={"ABC": {"Nov 3": ["Buy"]}})


if __name__ == "__main__":
    unittest.main()
