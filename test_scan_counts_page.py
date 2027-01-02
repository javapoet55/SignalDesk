"""The qualified-ticker count inside the Optional ticker filters box, in a real browser.

The first version passed its unit tests and was still invisible: the number was appended to
text that the Ticker source box clips. These tests therefore look at the rendered page.
"""
import os
import unittest

import strategies as sm
from test_server import LiveServer

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None

HEAD = "ticker,price,market_cap,avg_volume\n"


def add_scan(reports, stamp, rows, market=False):
    folder = reports / stamp
    folder.mkdir(parents=True)
    (folder / "top_gainers.csv").write_text(HEAD + "".join(",".join(r) + "\n" for r in rows))
    (folder / "tickers.txt").write_text(f"Run: {stamp}\n" + ",".join(r[0] for r in rows) + "\n")
    if market:
        (folder / sm.MARKET_MARKER).write_text("{}")


@unittest.skipUnless(sync_playwright and os.getenv("PORTAL_BROWSER_TEST"), "optional Chrome suite")
class CountInsideTheFilterBox(unittest.TestCase):
    def test_typing_a_filter_shows_how_many_qualify(self):
        host = LiveServer()
        self.addCleanup(host.close)
        reports = host.app.settings.reports_dir
        add_scan(reports, "2099-01-01_120000", [("AAA", "5", "500M", "2M"), ("BBB", "0.5", "10M", "1M"),
                                                ("CCC", "50", "3B", "9M")])
        add_scan(reports, "2099-01-01_130000", [("M%d" % i, str(i), "500M", "2M") for i in range(1, 11)],
                 market=True)
        add_scan(reports, "2099-01-01_110000", [("BIG", "5", "500M", "210543.12"), ("MID", "5", "500M", "1000.00"),
                                                ("LOW", "5", "500M", "999.99")])
        add_scan(reports, "2099-01-01_100000", [("OLD", "5", "500M", ""), ("OLE", "5", "500M", "")])
        url = f"http://127.0.0.1:{host.port}/strategies"
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome")
            page = browser.new_page(viewport={"width": 1400, "height": 900}, color_scheme="dark")
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url)
            page.locator("[name=username]").fill("admin")
            page.locator("[name=password]").fill("pw-123")
            page.locator("form.login-form button[type=submit]").click()
            page.goto(url)
            line = page.locator(".run-filters #qualified")      # inside the filter box
            source = page.locator("#go select[name=scan]")
            price = page.locator(".run-filters [name=price_min]")
            for box in page.locator(".run-filters input").all():
                box.fill("")

            source.select_option("2099-01-01_120000")
            expect(line).to_have_text("3 of 3 tickers qualify")
            price.fill("1")
            expect(line).to_have_text("2 of 3 tickers qualify")
            page.locator(".run-filters [name=cap_min]").fill("1000")
            expect(line).to_have_text("1 of 3 tickers qualify")
            page.locator(".run-filters [name=cap_min]").fill("")

            # FinViz's own format: a bare average volume is in thousands of shares.
            volume = page.locator(".run-filters [name=vol_min]")
            source.select_option("2099-01-01_110000")
            price.fill("")
            volume.fill("1000000")
            expect(line).to_have_text("2 of 3 tickers qualify")
            source.select_option("2099-01-01_100000")
            expect(line).to_contain_text("2 of 2 tickers qualify. A filter was ignored")
            volume.fill("")

            # With Massive prices the same filter reads Massive's stored share volumes.
            st = host.app.strategies
            st.price_source = "massive"
            st.prices._write_day("2098-12-31", [dict(T=t, o=5, h=5, l=5, c=5, v=v) for t, v in
                                                (("OLD", 2e6), ("OLE", 10))])
            st.prices._save_index({"2098-12-31": 2})
            volume.fill("1000000")
            expect(line).to_have_text("1 of 2 tickers qualify. Average volume: Massive, last 63 trading days.")
            volume.fill("")
            price.fill("1")

            # Sources that build their list later use the newest scan of the same kind.
            source.select_option("fresh")
            expect(line).to_contain_text("About 2 of 3 tickers qualify (based on the Thu Jan 01, 12:00 scan")
            source.select_option("market")
            expect(line).to_contain_text("About 10 of 10 tickers qualify (based on the Thu Jan 01, 13:00 scan")
            price.fill("6")
            expect(line).to_contain_text("About 5 of 10 tickers qualify")

            page.locator(".run-filters [name=price_max]").fill("2")
            expect(line).to_have_text("Stock price minimum cannot exceed its maximum.")
            page.locator(".run-filters [name=price_max]").fill("")
            expect(line).to_contain_text("About 5 of 10 tickers qualify")

            # Rendered in full, at desktop and phone widths.
            for width in (1400, 390):
                page.set_viewport_size({"width": width, "height": 900})
                line.scroll_into_view_if_needed()
                self.assertTrue(line.is_visible())
                self.assertTrue(line.evaluate("e => e.scrollWidth <= e.clientWidth"), width)
                inside = page.evaluate("""() => {const a=document.querySelector('#qualified').getBoundingClientRect(),
                    b=document.querySelector('.run-filters').getBoundingClientRect();
                    return a.left>=b.left&&a.right<=b.right+1&&a.top>=b.top&&a.bottom<=b.bottom+1}""")
                self.assertTrue(inside, width)
                if os.getenv("SHOT"):
                    page.locator(".top2").screenshot(path=f"{os.environ['SHOT']}-{width}.png")
            self.assertEqual(errors, [])
            browser.close()


if __name__ == "__main__":
    unittest.main()
