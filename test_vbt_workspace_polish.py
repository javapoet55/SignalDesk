"""Price-bar size for replays, the header capital line, skipped-symbol notes and button feedback."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import backtests
import vectorbt_workspace as vb
import candle_grid
from paper_trading.market import chart_sessions
from strategy_runner import replay_daily


class CandleBuilder(unittest.TestCase):
    def history(self, count):
        return {f"2026-10-{d:02d}": {"ABC": {"o": d, "h": d + 2, "l": d - 1, "c": d + 1, "v": 10}, "SPY": {"o": 1, "c": 1}}
                for d in range(1, count + 1)}

    def test_candles_follow_the_exchange_sessions_not_a_tickers_own_days(self):
        history = self.history(10)
        sessions = sorted(history)
        for bar in (history[d]["SPY"] for d in history):
            bar.update(h=1, l=1, v=0)
        grid = candle_grid.candles(history, 4, sessions, sessions[-1])
        # 10-09 and 10-10 end the session list (as a year's last sessions do): a short, complete candle
        self.assertEqual(list(grid["history"]), ["2026-10-04", "2026-10-08", "2026-10-10"])
        self.assertEqual(grid["starts"], {"2026-10-04": "2026-10-01", "2026-10-08": "2026-10-05",
                                          "2026-10-10": "2026-10-09"})
        self.assertEqual(grid["forming"], [])
        self.assertEqual(grid["history"]["2026-10-10"]["ABC"], {"o": 9., "h": 12., "l": 8., "c": 11., "v": 20.})
        self.assertEqual(grid["history"]["2026-10-08"]["ABC"], {"o": 5., "h": 10., "l": 4., "c": 9., "v": 40.})
        self.assertEqual(grid["history"]["2026-10-04"]["SPY"], {"o": 1., "h": 1., "l": 1., "c": 1., "v": 0.})

    def test_missing_prices_do_not_move_a_tickers_boundaries(self):
        history = self.history(8)
        del history["2026-10-03"]["ABC"]
        del history["2026-10-05"]["ABC"]
        grid = candle_grid.candles(history, 4, sorted(history), "2026-10-08", ["ABC"])
        self.assertEqual(list(grid["history"]), ["2026-10-04", "2026-10-08"])
        # built from the bars the ticker has, as on the chart: 10-01, 10-02, 10-04 and 10-06..10-08
        self.assertEqual(grid["history"]["2026-10-04"], {"ABC": {"o": 1., "h": 6., "l": 0., "c": 5., "v": 30.}})
        self.assertEqual(grid["history"]["2026-10-08"], {"ABC": {"o": 6., "h": 10., "l": 5., "c": 9., "v": 30.}})

    def test_the_candle_still_forming_on_the_as_of_day_is_left_out(self):
        history = self.history(8)
        grid = candle_grid.candles(history, 4, sorted(history), "2026-10-07")
        self.assertEqual(list(grid["history"]), ["2026-10-04"])
        self.assertEqual(grid["forming"], ["2026-10-05", "2026-10-06", "2026-10-07", "2026-10-08"])
        self.assertEqual(list(candle_grid.candles(history, 4, sorted(history), "2026-10-08")["history"]),
                         ["2026-10-04", "2026-10-08"])

    def test_a_bar_on_a_day_the_calendar_does_not_list_joins_the_next_sessions_candle(self):
        history = self.history(8)
        sessions = [d for d in sorted(history) if d != "2026-10-05"]  # 10-05 is not a session here
        grid = candle_grid.candles(history, 2, sessions, "2026-10-08", ["ABC"])
        self.assertEqual(list(grid["history"]), ["2026-10-02", "2026-10-04", "2026-10-07", "2026-10-08"])
        self.assertEqual(grid["history"]["2026-10-04"]["ABC"]["c"], 5.)   # 10-03, 10-04 only
        self.assertEqual(grid["history"]["2026-10-07"]["ABC"], {"o": 5., "h": 9., "l": 4., "c": 8., "v": 30.})

    def test_max_candles_keeps_each_tickers_newest(self):
        grid = candle_grid.candles(self.history(8), 2, sorted(self.history(8)), "2026-10-08", max_candles=3)
        self.assertEqual(list(grid["history"]), ["2026-10-04", "2026-10-06", "2026-10-08"])
        self.assertEqual(list(grid["starts"]), ["2026-10-04", "2026-10-06", "2026-10-08"])


class ReplayOnLongerBars(unittest.TestCase):
    STRATEGY = (
        "CANDLE_DAYS = 1\n"
        "def finviz_signals(tickers, day, cache):\n"
        "    days = sorted(cache['history'])\n"
        "    assert days[-1] == day, (days[-1], day)                     # no bar from the future\n"
        "    assert CANDLE_DAYS == 1  # cache already contains the requested candles\n"
        "    assert all(cache['history'][d]['ABC']['v'] == int(CANDLE_LABEL) for d in days)\n"
        "    return [dict(Ticker='ABC', Status='BUY')]\n"
    )

    def run_replay(self, candle_days, asof="2026-07-14"):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "s.py").write_text(self.STRATEGY)
            from paper_trading.market import exchange
            sessions = [s.date().isoformat() for s in exchange().sessions_in_range("2026-06-22", asof)]
            history = {d: {"ABC": {"o": 10, "h": 11, "l": 9, "c": 10, "v": 1}} for d in sessions}
            # the replay is handed whole calendar years, so candles are counted from the year's first session
            (root / "c.json").write_text(json.dumps({"history": history,
                                                     "replay_calendar": chart_sessions("2026-06-22", asof)}))
            args = SimpleNamespace(strategy=str(root / "s.py"), cache=str(root / "c.json"), symbol="ABC", asof=asof,
                                   sessions=sum(d >= "2026-07-01" for d in sessions), output=str(root / "out.json"),
                                   candle_label=str(candle_days), candle_days=candle_days)
            replay_daily(args)
            return json.loads((root / "out.json").read_text())

    def test_signals_only_at_completed_closes_with_daily_prices_between(self):
        daily = self.run_replay(1)
        self.assertEqual(daily["days"], daily["buys"])
        four = self.run_replay(4)
        self.assertEqual(daily["days"], four["days"])
        # 2026's 4-day candles on TradingView's grid end 06-25, 07-01, 07-08, 07-14 (07-03 is a holiday)
        self.assertEqual(four["buys"], ["2026-07-01", "2026-07-08", "2026-07-14"])
        self.assertEqual(self.run_replay(4, asof="2026-07-10")["buys"], ["2026-07-01", "2026-07-08"])

    def test_command_line_accepts_one_to_five(self):
        from strategy_runner import main

        with self.assertRaises(SystemExit):
            main(["replay", "s.py", "--symbol", "A", "--cache", "c", "--asof", "2026-11-13", "--output", "o",
                  "--sessions", "4", "--candle-days", "6"])


class PortalRules(unittest.TestCase):
    def test_parsing(self):
        self.assertEqual([backtests.candle_days(v) for v in (None, "", "1", " 5 ")], [1, 1, 1, 5])
        for bad in ("0", "6", "2.5", "x"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "price bars of 1–5 trading days"):
                backtests.candle_days(bad)

    def test_longer_bars_need_a_date_range_and_a_strategy_that_supports_them(self):
        st = SimpleNamespace(results_dir=Path(tempfile.mkdtemp()))
        fields = dict(rid="2026-10-30_160000_daily", symbols="ALL", holds="5", commission="0", candle_days="3")
        with self.assertRaisesRegex(ValueError, "Choose a date range to use 2–5 day price bars"):
            vb.submit(st, fields, lambda _: ["ABC"])
        manager = SimpleNamespace(meta=lambda: {"s": {"kind": "generic", "file": "s.py"}})
        with self.assertRaisesRegex(ValueError, "only works on daily price bars"):
            backtests.replay(manager, {"strategy": "s", "asof": "2026-10-30"}, None, "ABC", 20, candle_days=3)

    def test_replay_passes_the_bar_size_to_the_runner(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "s.py").write_text("")
            manager = SimpleNamespace(scripts_dir=root, timeout=900, mem_mb=512,
                                      meta=lambda: {"s": {"kind": "generic", "file": "s.py", "candles": True}})
            for days, expected in ((3, ["--candle-label", "3-day", "--candle-days", "3"]), (1, ["--candle-label", "Daily"])):
                with (patch("strategies.run_sandboxed", return_value=(1, "")) as sandbox, patch("strategies._chown_nobody"),
                      self.assertRaises(ValueError)):
                    backtests.replay(manager, {"strategy": "s", "asof": "2026-10-30"}, root / "c.json", "ABC", 20,
                                     **({"candle_days": days} if days > 1 else {}))
                args = sandbox.call_args.args[0]
                self.assertEqual(args[args.index("--candle-label"):], expected)


class PageElements(unittest.TestCase):
    def test_price_bars_replace_the_capital_box(self):
        form = vb.controls([], "", {}, [], True, {})
        self.assertNotIn("Initial Capital", form)
        self.assertIn("<label>Price bars<select name='candle_days'", form)
        self.assertIn("<option value='1' selected>Daily</option><option value='2'>2-day</option>", form)
        self.assertIn("<option value='5'>5-day</option>", form)
        self.assertIn("<option value='3' selected>3-day</option>", vb.controls([], "", {}, [], True, {"candle_days": "3"}))
        self.assertIn("<option value='4' selected>4-day</option>", vb.controls([], "", {"candle_days": 4}, [], True, {}))

    def test_report_shows_bar_size_and_skipped_symbols(self):
        days = [f"2026-10-{d:02d}" for d in (1, 2, 5, 6)]
        fill = dict(entry=days[1], exit=days[2], buy=10, sell=11, pnl=10000.0, pct=10.0, hold=1)
        info = dict(run="r", strategy="daily", symbol="2 symbols", symbols=["ABC", "XYZ"], holds=[1], fee_bps=0,
                    source="Historical date-range replay", candle_days=3,
                    skipped_symbols={"BBCI": "2026-07-01", "AAA": "2026-07-02"})
        job = dict(inputs=info, error=None, result=dict(engine="t", days=days, parameters=[], full_period=dict(
            equity=[100000, 100000, 110000, 110000], hold=1, trades=1, fills=[fill])))
        with patch("dow_benchmark.equity", return_value=[]):
            page = vb.report(job, "abc00000-0000-0000-0000-000000000001", vb.report_data(job, ""), "All")
        self.assertIn("<dt>Price bars</dt><dd>3-day for signals, daily for trades</dd>", page)
        self.assertIn("Skipped 2 symbols without complete daily prices in this range: AAA, BBCI.", page)
        many = vb.skipped_note({f"S{i:02d}": "2026-07-01" for i in range(15)})
        self.assertTrue(many.endswith("S11 and 3 more."), many)
        self.assertEqual(vb.skipped_note({"ONE": "2026-07-01"}),
                         "Skipped 1 symbol without complete daily prices in this range: ONE.")

    def test_request_model_keeps_the_new_fields(self):
        from pydantic import ValidationError
        from vbt_service.api import Research

        bars = [dict(day=f"2026-10-0{d}", open=10, close=10, signal=False) for d in range(1, 5)]
        base = dict(run="r", strategy="s", version="v", symbol="ABC", holds=[1], fee_bps=0, observed_days=4, bars=bars)
        kept = Research(**base, candle_days=3, skipped_symbols={"BBCI": "2026-07-01"}).model_dump()
        self.assertEqual((kept["candle_days"], kept["skipped_symbols"]), (3, {"BBCI": "2026-07-01"}))
        self.assertEqual(Research(**base).model_dump()["candle_days"], 1)
        with self.assertRaises(ValidationError):
            Research(**base, candle_days=6)


if __name__ == "__main__":
    unittest.main()
