"""A backtest can choose which of a strategy's named buy conditions (SIGNALS) it trades."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import backtests
import strategy_runner
import vectorbt_workspace as vb

# "Buy" fires on the 4th of the month and "BB" on the 5th.
STRATEGY = '''
SIGNALS = ("Buy", "BB")
STATUS_ON = ("Buy",)
def finviz_signals(tickers, day, cache):
    fired = {"Buy": day.endswith("-04"), "BB": day.endswith("-05")}
    return [dict(Ticker=t, Status="BUY" if any(fired[n] for n in STATUS_ON) else "NO SIGNAL") for t in tickers]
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
    def replay(self, signals=None, meta=META):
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
                return sorted(backtests.replay(st, request, cache, "ABC", 6)[0])

    def test_the_chosen_conditions_decide_the_buy_days(self):
        self.assertEqual(self.replay(), ["2026-11-04"])
        self.assertEqual(self.replay(["BB"]), ["2026-11-05"])
        self.assertEqual(self.replay(["Buy", "BB"]), ["2026-11-04", "2026-11-05"])

    def test_a_name_the_strategy_does_not_offer_is_refused(self):
        with self.assertRaisesRegex(ValueError, "does not offer the chosen buy signals"):
            self.replay(["BBB"])
        stale = {"s": dict(META["s"], signals=["Buy", "BB", "BBB"])}  # saved details are newer than the file
        with self.assertRaisesRegex(ValueError, r"The strategy does not offer the buy signal BBB\."):
            self.replay(["BBB"], stale)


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


if __name__ == "__main__":
    unittest.main()
