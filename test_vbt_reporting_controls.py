import io
import os
import threading
import unittest
from unittest.mock import patch
from xml.etree import ElementTree

import dow_benchmark
from vectorbt_workspace import history_table, history_timestamp, report_data, time_taken, trade_text
from vbt_service.performance import performance


class BacktestHistoryTime(unittest.TestCase):
    def test_pacific_dates_and_daylight_saving(self):
        for value, expected in (
            ("2026-11-27T00:52:11.587990+00:00", "26-NOV-2026 @ 16:52:11 PST"),
            ("2026-07-01T05:01:02Z", "30-JUN-2026 @ 22:01:02 PDT"),
            ("2026-11-01T08:30:00Z", "01-NOV-2026 @ 01:30:00 PDT"),
            ("2026-11-01T09:30:00Z", "01-NOV-2026 @ 01:30:00 PST"),
            ("2026-11-26", "26-NOV-2026"),
            (None, "—"),
        ):
            with self.subTest(value=value):
                self.assertEqual(history_timestamp(value), expected)


class BacktestHistoryPerformance(unittest.TestCase):
    def test_completed_rows_open_their_own_saved_bar_report(self):
        from test_server import LiveServer

        jobs, reports = [], {}
        for i, bars in enumerate((None, 2, 3, 4, 4), 1):
            # The last two rows even share the same bar size and strategy.
            key = f"abc00000-0000-0000-0000-{i:012d}"
            jobs.append(dict(id=key, strategy="scanner", symbol="SOXS", holds=[7], candle_days=bars,
                             compare_bars=[1, 2, 3, 4], status="Completed"))
            info = dict(strategy="scanner", symbol="SOXS", run="sample", holds=[7], fee_bps=0)
            if bars:
                info["candle_days"] = bars
            result = dict(engine="test", parameters=[], days=["2026-05-01", "2026-05-04"],
                          full_period=dict(equity=[100000, 100000 + i * 1000], hold=7, trades=1))
            reports["/jobs/" + key] = dict(inputs=info, result=result, error=None)
        for status in ("Failed", "Queued or running"):
            jobs.append(dict(jobs[0], status=status))

        server = LiveServer()
        self.addCleanup(server.close)
        table = history_table(jobs)
        with patch.dict(os.environ, VBT_SERVICE_URL="http://test.invalid", VBT_SERVICE_TOKEN="fixture"), \
             patch("backtests.service", side_effect=lambda path: jobs if path == "/jobs" else reports[path]):
            for path in ("/strategies/backtests", "/vectorbt?rid=custom"):
                response, body = server.request("GET", path)
                self.assertEqual(response.status, 200)
                self.assertIn(table, body.decode())
            tree = ElementTree.fromstring(table)
            self.assertEqual(tree.findall(".//th")[-1].text, "View results")
            for i, (job, row) in enumerate(zip(jobs, tree.findall(".//tbody/tr"), strict=True), 1):
                cell = row.findall("td")[-1]
                link = cell.find("a")
                if job["status"] != "Completed":
                    self.assertIsNone(link)
                    continue
                self.assertEqual(link.text, "View results")
                self.assertEqual(link.attrib["href"], "/strategies/backtests/" + job["id"])
                response, body = server.request("GET", link.attrib["href"])
                self.assertEqual(response.status, 200)
                bar = f"{job['candle_days']}-day" if job["candle_days"] else "Daily"
                self.assertIn(f"<dt>Price bars</dt><dd>{bar}</dd>", body.decode())
                self.assertIn(f"<small>Total return</small><b>{i}.00%</b>", body.decode())
                self.assertIn("Trades overview", body.decode())

    def test_replay_scores_only_known_target_outcomes(self):
        result = {"full_period": {"equity": [100000, 97000], "fills": [
            {"pnl": 100, "target_hit": True}, {"pnl": 50, "target_hit": False},
            {"pnl": -10, "target_hit": None}]}}
        stats = performance({"profit_target_pct": 2}, result)
        self.assertEqual(stats.win_rate_pct, 50)
        self.assertAlmostEqual(stats.total_return_pct, -3)
        ordinary = performance({}, result)
        self.assertAlmostEqual(ordinary.win_rate_pct, 200 / 3)

    def test_buy_basket_defaults_to_first_hold_and_keeps_partial_valuations(self):
        info = {"dates": ["2026-07-01", "2026-07-02", "2026-07-09"],
                "fee_bps": 0, "close_marks": {"2026-07-01": 1.01}}
        result = {"outcomes": {"A": [0, 10], "B": ["Pending exit", -2]}}
        first = performance(info, result)
        self.assertEqual(first.win_rate_pct, 0)
        self.assertAlmostEqual(first.total_return_pct, 1)
        second = performance(info, result, 1)
        self.assertEqual((second.win_rate_pct, second.total_return_pct), (50, 4))

    def test_missing_and_zero_are_distinct(self):
        job = dict(id="test", strategy="daily", symbol="AAA", status="Queued or running")
        self.assertIn("<td>—</td><td>—</td><td>Queued or running", history_table([job]))
        job.update(status="Completed", win_rate_pct=None, total_return_pct=0)
        self.assertIn("<td>—</td><td>0.00%</td><td>Completed", history_table([job]))


class BacktestDuration(unittest.TestCase):
    def test_finished_pending_and_legacy_runs(self):
        for elapsed, label in ((0.1, "Less than 1 second"), (1, "1 second"),
                               (29.8, "30 seconds"), (59.8, "1 minute"), (121, "2 minutes 1 second")):
            with self.subTest(elapsed=elapsed):
                self.assertEqual(time_taken({"elapsed_seconds": elapsed}), label)
        self.assertEqual(time_taken(None), "—")
        self.assertEqual(time_taken({"result": None, "error": None}), "In progress")
        self.assertEqual(time_taken({"result": {"engine": "older"}}), "Not recorded")
        self.assertEqual(time_taken({"error": "failed"}), "Not recorded")


class DowBenchmark(unittest.TestCase):
    def test_slow_feed_does_not_block_navigation_or_duplicate_downloads(self):
        started, release = threading.Event(), threading.Event()

        def slow_download():
            started.set()
            if not release.wait(3):
                raise TimeoutError("page waited for benchmark")
            return {"2026-07-01": 50000}

        with patch.object(dow_benchmark, "_download", side_effect=slow_download) as fetch, \
             patch.object(dow_benchmark, "_refresh_at", 0), patch.object(dow_benchmark, "_closes", {}):
            worker = dow_benchmark.refresh_if_due()
            try:
                self.assertTrue(started.wait(1))
                self.assertEqual(dow_benchmark.equity(["2026-07-01"], 100000), [])
                self.assertIs(dow_benchmark.refresh_if_due(), worker)
            finally:
                release.set()
                worker.join(2)
            self.assertEqual(dow_benchmark.equity(["2026-07-01"], 100000), [100000])
            fetch.assert_called_once()

    def test_neutral_start_exact_trading_dates_and_stale_cache(self):
        days = ["2026-07-01", "2026-07-02", "2026-07-06"]
        csv = b"observation_date,DJIA\n2026-07-01,50000\n2026-07-02,50500\n2026-07-03,.\n2026-07-06,51000\n"
        with (
            patch("dow_benchmark._closes", {}),
            patch("dow_benchmark._refresh_at", 0.0),
            patch("dow_benchmark.time.monotonic", return_value=100),
            patch(
                "dow_benchmark.urllib.request.urlopen",
                side_effect=[io.BytesIO(csv), OSError()],
            ) as fetch,
        ):
            dow_benchmark.refresh_if_due().join(2)
            self.assertEqual(
                dow_benchmark.equity(days, 100000), [100000, 101000, 102000]
            )
            self.assertEqual(dow_benchmark.equity([*days, "2026-07-07"], 100000), [])
            self.assertEqual(fetch.call_count, 1)
            with patch("dow_benchmark.time.monotonic", return_value=4000):
                self.assertEqual(dow_benchmark.equity(days, 100000)[-1], 102000)
                worker = dow_benchmark.refresh_if_due()
                if worker:
                    worker.join(2)
                self.assertEqual(fetch.call_count, 2)


class TradeLists(unittest.TestCase):
    def test_pending_and_flat_trades_and_raw_profit_sign(self):
        outcomes = {
            "AAA": [0.000001],
            "BBB": [-0.000001],
            "CCC": [0],
            "DDD": ["Pending exit"],
        }
        info = dict(
            run="sample",
            strategy="sample",
            symbol="4 buys",
            holds=[5],
            dates=["2026-07-01", "2026-07-09"],
            signal_day="2026-06-30",
            fee_bps=0,
            prices={s: [10, 10] for s in outcomes},
        )
        metrics = report_data(
            dict(
                inputs=info, result=dict(engine="test", outcomes=outcomes), error=None
            ),
            "5",
        )
        for group, expected in (
            ("all", {"AAA", "BBB", "CCC"}),
            ("wins", {"AAA"}),
            ("losses", {"BBB"}),
        ):
            contents = trade_text(info, metrics, group)
            actual = {
                line.split("\t")[0]
                for line in contents.splitlines()
                if "\tLong\t" in line
            }
            self.assertEqual(actual, expected)
            self.assertIn("Holding period 5 trading days", contents)
            self.assertIn("2026-07-09", contents)
