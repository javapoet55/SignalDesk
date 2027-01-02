"""Qualified-ticker counts beside each entry in the Ticker source list.

The list prints each scan's raw ticker count, which is not what a run would score once the
optional filters apply -- in January a 5,549-ticker market scan kept zero under one bound. The
governing requirement is that the number shown never disagrees with what a run actually keeps.
"""
import tempfile
import unittest
from pathlib import Path

import strategies as sm

ROWS = ("ticker,price,market_cap,avg_volume\n"
        "AAA,5.00,500M,2.5M\n"     # $5, $500M, 2.5M shares
        "BBB,0.50,10M,100K\n"      # penny, tiny, thin
        "CCC,50.00,3B,10M\n"       # large on every axis
        "DDD,2.00,,5M\n")          # market cap not recorded for this one
TICKERS = ["AAA", "BBB", "CCC", "DDD"]


class QualifiedCounts(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.scan = self.tmp / "2027-01-04_130000"
        self.scan.mkdir()
        (self.scan / "top_gainers.csv").write_text(ROWS)
        sm._parse_scan_snapshot.cache_clear()

    def test_the_count_never_disagrees_with_what_a_run_keeps(self):
        """The one property that matters: same answer as the function the run itself calls."""
        for filters in [{}, {"price_min": 1.0}, {"price_min": 1.0, "cap_min": 20.0},
                        {"vol_min": 1_000_000.0}, {"cap_max": 1000.0},
                        {"price_min": 1.0, "cap_min": 20.0, "vol_min": 1_000_000.0},
                        {"cap_min": 999999.0}]:
            with self.subTest(filters=filters):
                self.assertEqual(sm.count_matching_tickers(self.scan, TICKERS, filters),
                                 len(sm.filter_scan_tickers(self.scan, TICKERS, filters)))

    def test_it_counts_what_the_filters_actually_mean(self):
        self.assertEqual(sm.count_matching_tickers(self.scan, TICKERS, {}), 4)
        self.assertEqual(sm.count_matching_tickers(self.scan, TICKERS, {"price_min": 1.0}), 3)
        self.assertEqual(sm.count_matching_tickers(
            self.scan, TICKERS, {"price_min": 1.0, "cap_min": 20.0}), 2)

    def test_a_ticker_missing_the_filtered_value_is_excluded_as_a_run_would(self):
        """DDD has no market cap, so a cap bound drops it -- matching run behaviour, not a guess."""
        kept = sm.filter_scan_tickers(self.scan, TICKERS, {"cap_min": 1.0})
        self.assertNotIn("DDD", kept)                       # no market cap recorded
        self.assertEqual(sorted(kept), ["AAA", "BBB", "CCC"])  # the other three all clear $1M
        self.assertEqual(sm.count_matching_tickers(self.scan, TICKERS, {"cap_min": 1.0}), 3)

    def test_a_scan_that_cannot_answer_says_so_rather_than_zero(self):
        """'0 qualify' and 'cannot tell' mean very different things when choosing a source."""
        bare = self.tmp / "2027-01-04_140000"
        bare.mkdir()
        self.assertIsNone(sm.count_matching_tickers(bare, TICKERS, {"price_min": 1.0}))

    def test_an_empty_universe_is_reported_as_zero_not_as_unknown(self):
        self.assertEqual(sm.count_matching_tickers(self.scan, TICKERS, {"cap_min": 999999.0}), 0)

    def test_repeated_filter_edits_parse_the_scan_once(self):
        """Every keystroke asks every listed scan; re-reading thousands of rows each time is
        the difference between this being usable and not."""
        for filters in [{"price_min": 1.0}, {"price_min": 2.0}, {"cap_min": 20.0}, {}]:
            sm.count_matching_tickers(self.scan, TICKERS, filters)
        info = sm._parse_scan_snapshot.cache_info()
        self.assertEqual(info.misses, 1)
        self.assertEqual(info.hits, 3)

    def test_a_rewritten_scan_is_re_read_rather_than_served_stale(self):
        self.assertEqual(sm.count_matching_tickers(self.scan, TICKERS, {"price_min": 1.0}), 3)
        (self.scan / "top_gainers.csv").write_text("ticker,price,market_cap,avg_volume\n"
                                                   "AAA,5.00,500M,2.5M\n")
        self.assertEqual(sm.count_matching_tickers(self.scan, TICKERS, {"price_min": 1.0}), 1)

    def test_caching_did_not_make_filter_scan_tickers_share_mutable_state(self):
        """filter_scan_tickers now reads cached dicts; a mutation would corrupt later calls."""
        first = sm.filter_scan_tickers(self.scan, TICKERS, {"price_min": 1.0})
        sm.filter_scan_tickers(self.scan, TICKERS, {"cap_min": 999999.0}, note=lambda _m: None)
        self.assertEqual(sm.filter_scan_tickers(self.scan, TICKERS, {"price_min": 1.0}), first)

    def test_a_half_typed_bound_is_rejected_by_the_parser_not_silently_applied(self):
        """The endpoint falls back to unfiltered counts on these rather than erroring mid-type."""
        for raw in ["-1", "abc", "nan", "inf"]:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    sm.universe_filters({"price_min": raw})

    def test_a_blank_bound_means_no_filter(self):
        self.assertEqual(sm.universe_filters({"price_min": "", "cap_min": "  "}), {})

    def test_finviz_average_volume_is_in_thousands_of_shares(self):
        """Read as single shares, a 1,000,000 minimum excluded all 5,549 US stocks."""
        (self.scan / "top_gainers.csv").write_text(
            "ticker,price,market_cap,avg_volume\n"
            "AAA,5,500,210543.12\nBBB,5,500,1000.00\nCCC,5,500,999.99\nDDD,5,500,\"1,250.50\"\n")
        self.assertEqual(sm.filter_scan_tickers(self.scan, TICKERS, {"vol_min": 1_000_000.0}),
                         ["AAA", "BBB", "DDD"])
        self.assertEqual(sm.filter_scan_tickers(self.scan, TICKERS, {"vol_min": 100_000_000.0}), ["AAA"])
        # Price and market cap keep their own units.
        self.assertEqual(sm.count_matching_tickers(self.scan, TICKERS, {"price_max": 5.0, "cap_max": 500.0}), 4)


if __name__ == "__main__":
    unittest.main()
