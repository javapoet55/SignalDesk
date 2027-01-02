"""The average-volume filter reads Massive's stored daily bars when Massive supplies prices."""
import datetime as dt
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import prices as px
import strategies as sm

HEAD = "ticker,price,market_cap,avg_volume\n"


def store_with(root, days):
    store = px.PriceStore(root / "prices", 400)
    for day, vols in days.items():
        store._write_day(day, [dict(T=t, o=5, h=5, l=5, c=5, v=v) for t, v in vols.items()])
    store._save_index({d: len(v) for d, v in days.items()})
    return store


class MassiveVolume(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.scan = self.root / "2026-12-31_130000"
        self.scan.mkdir()

    def write(self, rows):
        (self.scan / "top_gainers.csv").write_text(HEAD + rows)

    def test_average_is_in_shares_over_the_last_sessions_up_to_the_date(self):
        store = store_with(self.root, {"2026-12-28": {"AAA": 9e9}, "2026-12-29": {"AAA": 1e6},
                                       "2026-12-30": {"AAA": 3e6}, "2026-12-31": {"AAA": 50e6}})
        self.assertEqual(store.average_volumes("2026-12-30", 2), {"AAA": 2e6})  # no later day leaks in
        self.assertEqual(store.average_volumes("2027-01-01", 1), {"AAA": 50e6})  # holiday: last session
        self.assertEqual(store.average_volumes("2020-01-01"), {})

    def test_untraded_days_count_as_zero_but_days_before_listing_do_not(self):
        store = store_with(self.root, {"2026-12-29": {"OLD": 3e6}, "2026-12-30": {"X": 1.0},
                                       "2026-12-31": {"OLD": 3e6, "NEW": 4e6}})
        got = store.average_volumes("2026-12-31")
        self.assertEqual(got["OLD"], 2e6)
        self.assertEqual(got["NEW"], 4e6)

    def test_a_rewritten_day_is_read_again(self):
        store = store_with(self.root, {"2026-12-31": {"AAA": 1.0}})
        store.average_volumes("2026-12-31")
        import os
        store._write_day("2026-12-31", [dict(T="AAA", o=5, h=5, l=5, c=5, v=7)])
        os.utime(store.daily_dir / "2026-12-31.csv.gz", ns=(1, 1))
        self.assertEqual(store.average_volumes("2026-12-31"), {"AAA": 7.0})

    def test_filter_uses_massive_and_ignores_the_finviz_value(self):
        self.write("AAA,5,500,0.01\nBBB,5,500,999999\nBRK-B,5,500,\nGONE,5,500,999999\n")
        vols = {"AAA": 2e6, "BBB": 10.0, "BRK.B": 4e6}
        names = ["AAA", "BBB", "BRK-B", "GONE"]
        for _ in range(2):  # the cached snapshot must not be changed by the first call
            self.assertEqual(sm.filter_scan_tickers(self.scan, names, {"vol_min": 1e6}, volumes=vols),
                             ["AAA", "BRK-B"])
            self.assertEqual(sm.count_matching_tickers(self.scan, names, {"vol_min": 1e6}, volumes=vols), 2)
            self.assertEqual(sm.filter_scan_tickers(self.scan, names, {"vol_min": 1e6}), ["BBB", "GONE"])

    def test_works_on_scans_that_never_recorded_volume(self):
        (self.scan / "top_gainers.csv").write_text("ticker,price,market_cap\nAAA,5,500\nBBB,5,500\n")
        self.assertEqual(sm.filter_scan_tickers(self.scan, ["AAA", "BBB"], {"vol_min": 1e6},
                                                volumes={"AAA": 2e6, "BBB": 5.0}), ["AAA"])

    def test_only_when_massive_supplies_prices_and_a_volume_is_set(self):
        store = store_with(self.root, {"2026-12-31": {"AAA": 2e6}})
        pick = sm.StrategyManager.filter_volumes
        massive = SimpleNamespace(price_source="massive", prices=store)
        self.assertEqual(pick(massive, "2026-12-31", {"vol_min": 1.0}), {"AAA": 2e6})
        self.assertIsNone(pick(massive, "2026-12-31", {"price_min": 1.0}))
        self.assertIsNone(pick(massive, "2020-01-01", {"vol_min": 1.0}))
        self.assertIsNone(pick(SimpleNamespace(price_source="finviz", prices=store), "2026-12-31", {"vol_min": 1.0}))


class RunUsesOnlyTheFilteredList(unittest.TestCase):
    def test_a_whole_market_run_gives_the_strategy_only_qualifying_tickers(self):
        import json
        import test_strategies as ts
        fake = ts.FakeMassive()
        self.addCleanup(fake.close)
        data = Path(tempfile.mkdtemp())
        self.addCleanup(ts.shutil.rmtree, data, True)
        (data / "reports").mkdir()
        st = sm.StrategyManager(data, data / "reports", ts.sv.ZoneInfo("America/Los_Angeles"), {
            "MASSIVE_API_KEY": ts.KEY, "MASSIVE_BASE_URL": fake.url, "MASSIVE_MIN_INTERVAL": "0",
            "PRICE_HISTORY_DAYS": "80", "STRATEGY_TIMEOUT_SEC": "60"}, log=lambda m: None)
        st.client._sleep = lambda s: None
        st.prices.update(st.client, now_utc=ts.FRIDAY_EVENING)
        names = ["S%03d" % i for i in range(60)]
        scan = data / "reports" / "2026-10-23_140000"
        scan.mkdir()
        (scan / "tickers.txt").write_text("Run: 2026-10-23 14:00 PDT\n" + ",".join(names) + "\n")
        (scan / "top_gainers.csv").write_text(HEAD + "".join(f"{n},5,500,1\n" for n in names))
        averages = st.prices.average_volumes("2026-10-23")
        expected = [n for n in names if averages.get(n, 0) >= 1e6]
        self.assertTrue(0 < len(expected) < len(names))

        st.upload_strategy("probe.py", b"def finviz_signals(tickers, asof, cache):\n"
                           b"    return [{'Ticker': t, 'Status': 'BUY'} for t in tickers]\n")
        st.enqueue("probe", scan.name, "close", "manual", filters={"vol_min": "1000000"})
        for _ in range(300):
            done = [m for m in st.results_dir.glob("*/meta.json") if json.loads(m.read_text()).get("status") in ("ok", "error")]
            if done:
                break
            ts.time.sleep(0.1)
        out = done[0].parent
        self.assertEqual(json.loads(done[0].read_text())["status"], "ok", (out / "run.log").read_text()
                         if (out / "run.log").exists() else "")
        got = [line.split(",")[0] for line in (out / "signals.csv").read_text().splitlines()[1:]]
        self.assertEqual(sorted(got), sorted(expected))
        priced = {t for day in json.loads((out / "history_cache.json").read_text())["history"].values() for t in day}
        self.assertEqual(priced - {"SPY"}, set(expected))


if __name__ == "__main__":
    unittest.main()
