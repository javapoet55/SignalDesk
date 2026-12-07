"""Multi-day candles sit on the same bar grid as a TradingView chart.

The expected values below were read from TradingView itself, not derived from this code:
  * TV_BAR_STARTS: time("2D") ... time("5D") on AMEX:SPY daily bars (December 2022 to December 2026),
    as days since 1970-01-01, for the sessions around four year ends, the 2025-01-09 market closure
    and early December 2026.
  * LEGN: NASDAQ:LEGN daily bars for the sessions before 2026-12-04, where the 2D chart printed the
    indicator's BB label on the bar dated 2026-11-30 and BBB on the bar dated 2026-12-02 (Hyper Wave 0.66).
"""

import datetime as dt
import unittest

import candle_grid
from paper_trading.market import chart_sessions, exchange

# (daily bar, candle size) -> first day of the TradingView candle that holds it
TV_BAR_STARTS = {
    (19335, 2): 19335, (19338, 2): 19335, (19339, 2): 19339, (19356, 2): 19356, (19360, 2): 19360,
    (19361, 2): 19360, (19353, 3): 19349, (19354, 3): 19349, (19355, 3): 19355, (19356, 3): 19355,
    (19360, 3): 19360, (19354, 4): 19354, (19355, 4): 19354, (19356, 4): 19354, (19356, 5): 19356,
    (19355, 5): 19348, (19719, 2): 19719, (19720, 2): 19719, (19720, 3): 19720, (19719, 3): 19717,
    (19719, 4): 19719, (19720, 4): 19719, (19720, 5): 19713, (19724, 5): 19724, (20087, 2): 20087,
    (20088, 2): 20087, (20090, 2): 20090, (20087, 5): 20087, (20088, 5): 20087, (20088, 3): 20084,
    (20084, 3): 20084, (20088, 4): 20083, (20096, 2): 20096, (20098, 2): 20096, (20098, 5): 20098,
    (20096, 5): 20090, (20453, 3): 20453, (20452, 3): 20448, (20452, 2): 20452, (20453, 2): 20452,
    (20452, 4): 20452, (20453, 4): 20452, (20453, 5): 20446, (20455, 5): 20455, (20791, 2): 20791,
    (20791, 3): 20790, (20791, 4): 20791, (20791, 5): 20789, (20790, 2): 20789, (20789, 2): 20789,
    (20788, 2): 20787, (20787, 2): 20787, (20784, 2): 20782, (20790, 4): 20787, (20790, 5): 20789,
    (20788, 5): 20781, (20789, 3): 20787,
}

# NASDAQ:LEGN daily high, low, close for the 24 sessions 2026-10-30 .. 2026-12-03, then 2026-12-04
LEGN_DAYS = ["2026-10-30", "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06", "2026-11-09",
             "2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13", "2026-11-16", "2026-11-17", "2026-11-18",
             "2026-11-19", "2026-11-20", "2026-11-23", "2026-11-24", "2026-11-25", "2026-11-27", "2026-11-30",
             "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]
LEGN_OPEN = [22.12, 21.78, 21.22, 22.44, 22.77, 23.09, 23.8, 21.33, 20.67, 19.1, 18.46, 17.36, 16.14, 16.12, 16.3,
             15.95, 15.96, 15.97, 17.32, 17.91, 18.38, 17.45, 18.17, 18.66, 18.31]
LEGN_HIGH = [22.42, 21.79, 21.665, 23.72, 23.98, 23.74, 24.42, 22.85, 20.73, 19.13, 18.61, 17.5, 16.5, 17.057,
             16.42, 16.13, 16.17, 17.69, 17.73, 18.65, 18.38, 18.35, 19.29, 18.95, 20.155]
LEGN_LOW = [21.34, 20.99, 21.12, 21.7, 22.215, 22.565, 22.88, 19.7615, 18.87, 17.8573, 17.385, 15.97, 15.75, 16.03,
            15.73, 15.145, 15.44, 15.87, 16.55, 17.715, 17.12, 17.375, 18.15, 18.14, 18.31]
LEGN_CLOSE = [21.63, 21.1, 21.48, 22.77, 22.54, 23.4, 24.29, 20.41, 19.54, 18.54, 17.5, 15.99, 16.11, 16.25, 16.1,
              15.25, 15.8, 17.68, 17.64, 18.11, 17.7, 18.08, 18.82, 18.48, 19.275]


def epoch_day(day):
    return (dt.date.fromisoformat(day) - dt.date(1970, 1, 1)).days


class TradingViewGrid(unittest.TestCase):
    def test_bar_starts_match_tradingview_for_two_to_five_day_candles(self):
        sessions = chart_sessions("2022-12-09", "2026-12-04")
        self.assertEqual((sessions[0], sessions[-1]), ("2022-01-03", "2026-12-31"))
        checked = 0
        for n in (2, 3, 4, 5):
            start = {}
            for block in candle_grid.session_blocks(sessions, n):
                for day in block:
                    start[epoch_day(day)] = epoch_day(block[0])
            for (day, size), want in TV_BAR_STARTS.items():
                if size == n:
                    self.assertEqual(start[day], want, (n, day))
                    checked += 1
        self.assertEqual(checked, len(TV_BAR_STARTS))

    def test_the_count_restarts_each_year_and_the_last_candle_can_be_short(self):
        sessions = chart_sessions("2022-06-01", "2023-06-01")
        blocks = candle_grid.session_blocks(sessions, 2)
        self.assertIn(["2022-12-30"], blocks)  # 2022 has 251 sessions: the last 2-day candle holds one
        self.assertIn(["2023-01-03", "2023-01-04"], blocks)
        self.assertEqual({len(b) for b in candle_grid.session_blocks(sessions, 1)}, {1})
        with self.assertRaises(ValueError):
            candle_grid.session_blocks(sessions, 0)

    def test_chart_sessions_cover_whole_years_the_calendar_knows(self):
        known_from = exchange().first_session.date()
        early = chart_sessions(known_from.isoformat(), f"{known_from.year + 1}-03-01")
        if known_from > dt.date(known_from.year, 1, 1):  # a partly known first year is left out
            self.assertEqual(early[0][:4], str(known_from.year + 1))
        self.assertEqual(early[0], exchange().sessions_in_range(f"{early[0][:4]}-01-01", f"{early[0][:4]}-01-15")[0]
                         .date().isoformat())
        self.assertEqual(early[-1][:4], str(known_from.year + 1))

    def legn(self, asof):
        history = {d: {"LEGN": {"o": o, "h": h, "l": l, "c": c, "v": 1}}
                   for d, o, h, l, c in zip(LEGN_DAYS, LEGN_OPEN, LEGN_HIGH, LEGN_LOW, LEGN_CLOSE)}
        return candle_grid.candles(history, 2, chart_sessions(LEGN_DAYS[0], asof), asof)

    def test_legn_two_day_candles_are_the_charts(self):
        for asof in ("2026-12-03", "2026-12-04"):  # the scan on 12-04 reports the candle that closed 12-03
            grid = self.legn(asof)
            ends = sorted(grid["history"])
            self.assertEqual(ends[-3:], ["2026-11-27", "2026-12-01", "2026-12-03"], asof)
            self.assertEqual([grid["starts"][d] for d in ends[-3:]], ["2026-11-25", "2026-11-30", "2026-12-02"])
            self.assertEqual(grid["history"]["2026-12-03"]["LEGN"],
                             {"o": 18.17, "h": 19.29, "l": 18.14, "c": 18.48, "v": 2.0})
            self.assertEqual(grid["history"]["2026-12-01"]["LEGN"],
                             {"o": 18.38, "h": 18.38, "l": 17.12, "c": 18.08, "v": 2.0})
        self.assertEqual(self.legn("2026-12-03")["forming"], [])
        self.assertEqual(self.legn("2026-12-04")["forming"], ["2026-12-04", "2026-12-07"])
        self.assertNotIn("2026-12-04", self.legn("2026-12-04")["history"])


if __name__ == "__main__":
    unittest.main()
