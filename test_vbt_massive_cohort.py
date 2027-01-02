"""Batch signal outcomes on a run scored with Massive daily prices.

Before this, cohort() refused any run whose meta said price_source=massive, so every run made
after the switch was unbacktestable. The core test is parity: the same basket, dates and bars
through either source must produce the same numbers.
"""
import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import prices as px
from backtests import cohort

RID = "2026-11-25_133104_fmfi_scanner"
ASOF = "2026-11-25"
NOW = dt.datetime.fromisoformat("2026-12-01T15:00:00+00:00")
# close 298 on the entry session, then three sessions of bars to price exits against
BARS = {
    "2026-11-25": dict(o=305, h=320, l=295, c=298),
    "2026-11-27": dict(o=300, h=302, l=299, c=301),
    "2026-11-30": dict(o=301, h=306, l=298, c=299),
    "2026-12-01": dict(o=299, h=320, l=297, c=302),
}


def _run_folder(root, source):
    folder = root / RID
    folder.mkdir()
    meta = {"mode": "close", "strategy": "fmfi_scanner", "status": "ok", "asof": ASOF,
            "finished_utc": "2026-11-25T21:32:00+00:00"}
    if source:
        meta["price_source"] = source
    (folder / "meta.json").write_text(json.dumps(meta))
    (folder / "history_cache.json").write_text(json.dumps(
        {"history": {ASOF: {"ABC": {"o": 305, "h": 320, "c": 298}}}}))
    return folder


def _store(root, bars=BARS, ticker="ABC"):
    store = px.PriceStore(root / "prices", 400)
    idx = {}
    for day, bar in bars.items():
        rows = [dict(T=ticker, o=bar["o"], h=bar["h"], l=bar["l"], c=bar["c"], v=1_000_000)]
        store._write_day(day, rows)
        idx[day] = len(rows)
    store._save_index(idx)
    return store


class BarsBySymbol(unittest.TestCase):
    def test_transposes_the_day_major_store(self):
        with tempfile.TemporaryDirectory() as temp:
            store = _store(Path(temp))
            got = store.bars_by_symbol(["ABC"], BARS)
            self.assertEqual(sorted(got["ABC"]), sorted(BARS))
            self.assertEqual(got["ABC"]["2026-11-27"]["o"], 300)
            self.assertEqual(got["ABC"]["2026-11-25"]["c"], 298)

    def test_keys_use_the_massive_spelling_of_a_class_share(self):
        with tempfile.TemporaryDirectory() as temp:
            store = _store(Path(temp), ticker="BRK.B")
            got = store.bars_by_symbol(["BRK-B"], BARS)   # the run's tickers come from FinViz
            self.assertIn("BRK.B", got)
            self.assertEqual(got["BRK.B"]["2026-11-30"]["c"], 299)

    def test_unstored_days_are_skipped_not_raised(self):
        with tempfile.TemporaryDirectory() as temp:
            store = _store(Path(temp))
            got = store.bars_by_symbol(["ABC"], ["2026-11-26", "2026-11-27", "2030-01-01"])
            self.assertEqual(list(got["ABC"]), ["2026-11-27"])   # 11-26 was Thanksgiving

    def test_a_symbol_with_no_bars_returns_an_empty_map_not_a_missing_key(self):
        with tempfile.TemporaryDirectory() as temp:
            store = _store(Path(temp))
            got = store.bars_by_symbol(["ABC", "NOPE"], BARS)
            self.assertEqual(got["NOPE"], {})

    def test_each_wanted_day_is_read_once_however_many_symbols(self):
        """The point of the day-major read: cost follows sessions, not basket size."""
        with tempfile.TemporaryDirectory() as temp:
            store = _store(Path(temp))
            reads = []
            original = store._read_day
            store._read_day = lambda day, wanted: reads.append(day) or original(day, wanted)
            store.bars_by_symbol([f"S{i}" for i in range(200)] + ["ABC"], BARS)
            self.assertEqual(len(reads), len(BARS))


class MassiveCohort(unittest.TestCase):
    def test_a_massive_run_is_no_longer_refused(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _run_folder(root, "massive")
            manager = SimpleNamespace(results_dir=root, finviz=None, prices=_store(root))
            got = cohort(manager, RID, [2, 1], 0, lambda _: ["ABC"], now=NOW, target=2)
            self.assertEqual(got["prices"]["ABC"], [298, None])
            self.assertEqual(got["completed_sessions"], 2)

    def test_it_matches_the_finviz_path_bar_for_bar(self):
        """Parity is the real requirement: same basket, same dates, same numbers."""
        def finviz_result(root):
            _run_folder(root, None)           # no price_source -> defaults to finviz
            (root / "ABC.csv").write_text(
                "Date,Open,High,Low,Close\n"
                + "".join(f"{d},{b['o']},{b['h']},{b['l']},{b['c']}\n"
                          for d, b in BARS.items() if d != ASOF))
            manager = SimpleNamespace(results_dir=root, finviz=SimpleNamespace(cache_dir=root))
            return cohort(manager, RID, [2, 1], 0, lambda _: ["ABC"], now=NOW, target=2)

        def massive_result(root):
            _run_folder(root, "massive")
            manager = SimpleNamespace(results_dir=root, finviz=None, prices=_store(root))
            return cohort(manager, RID, [2, 1], 0, lambda _: ["ABC"], now=NOW, target=2)

        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            fv, mv = finviz_result(Path(a)), massive_result(Path(b))
        for field in ("prices", "target_bars", "target_days", "completed_sessions",
                      "dates", "elapsed", "holds", "close_marks"):
            with self.subTest(field=field):
                self.assertEqual(fv[field], mv[field])

    def test_a_finviz_run_still_works_unchanged(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _run_folder(root, "finviz")
            (root / "ABC.csv").write_text("Date,Open,High,Low,Close\n2026-11-27,300,302,299,301\n")
            manager = SimpleNamespace(results_dir=root, finviz=SimpleNamespace(cache_dir=root),
                                      prices=None)
            got = cohort(manager, RID, [1], 0, lambda _: ["ABC"], now=NOW)
            self.assertEqual(got["prices"]["ABC"][0], 298)


class CohortRefusals(unittest.TestCase):
    def _cohort(self, manager, root):
        return cohort(manager, RID, [1], 0, lambda _: ["ABC"], now=NOW)

    def test_a_massive_run_with_an_empty_store_says_so_and_what_to_do(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _run_folder(root, "massive")
            manager = SimpleNamespace(results_dir=root, finviz=None,
                                      prices=px.PriceStore(root / "empty", 400))
            with self.assertRaises(ValueError) as err:
                self._cohort(manager, root)
            self.assertIn("Massive", str(err.exception))
            self.assertIn("Update prices", str(err.exception))

    def test_a_finviz_run_without_finviz_names_the_run_s_own_source(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _run_folder(root, "finviz")
            manager = SimpleNamespace(results_dir=root, finviz=None, prices=_store(root))
            with self.assertRaises(ValueError) as err:
                self._cohort(manager, root)
            self.assertIn("FinViz", str(err.exception))

    def test_an_unknown_price_source_is_refused_rather_than_guessed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _run_folder(root, "somethingelse")
            manager = SimpleNamespace(results_dir=root, finviz=SimpleNamespace(cache_dir=root),
                                      prices=_store(root))
            with self.assertRaises(ValueError) as err:
                self._cohort(manager, root)
            self.assertIn("somethingelse", str(err.exception))

    def test_the_old_blanket_refusal_is_gone(self):
        """The exact message that made every post-switch run unbacktestable."""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _run_folder(root, "massive")
            manager = SimpleNamespace(results_dir=root, finviz=None, prices=_store(root))
            try:
                self._cohort(manager, root)
            except ValueError as err:
                self.assertNotIn("require a Finviz daily-price run", str(err))


if __name__ == "__main__":
    unittest.main()
