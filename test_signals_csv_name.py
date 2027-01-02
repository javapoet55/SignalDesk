"""A downloaded signals CSV is named after its strategy and the date and time of the run."""
import base64
import http.client
import json
import os
import unittest

from test_server import LiveServer

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

RID = "2027-01-01_130539_nqqe_banker_scanner"
NAME = "nqqe_banker_scanner, 01-Jan-2027 13-05-39 PST.csv"


class SignalsCsvName(unittest.TestCase):
    def setUp(self):
        self.host = LiveServer()
        self.addCleanup(self.host.close)
        self.folder = self.host.app.strategies.results_dir / RID
        self.folder.mkdir(parents=True)
        (self.folder / "signals.csv").write_text("Ticker,Status\nAAA,BUY\n")
        (self.folder / "meta.json").write_text(json.dumps({
            "id": RID, "strategy": "nqqe_banker_scanner", "status": "ok", "mode": "close",
            "started_utc": "2027-01-01T21:05:39+00:00", "finished_utc": "2027-01-01T21:06:00+00:00"}))

    def get(self, name):
        conn = http.client.HTTPConnection("127.0.0.1", self.host.port, timeout=30)
        self.addCleanup(conn.close)
        conn.request("GET", f"/strategies/results/{RID}/{name}",
                     headers={"Authorization": "Basic " + base64.b64encode(b"admin:pw-123").decode()})
        r = conn.getresponse()
        return r, r.read()

    def test_name_and_contents(self):
        r, body = self.get("signals.csv")
        self.assertEqual((r.status, body), (200, b"Ticker,Status\nAAA,BUY\n"))
        self.assertEqual(r.getheader("Content-Disposition"), f'attachment; filename="{NAME}"')
        self.assertIsNone(self.get("meta.json")[0].getheader("Content-Disposition"))

    def test_a_run_without_readable_details_still_gets_its_name(self):
        (self.folder / "meta.json").write_text("{")
        self.assertIn('filename="nqqe_banker_scanner, 2027-01-01_130539.csv"',
                      self.get("signals.csv")[0].getheader("Content-Disposition"))

    @unittest.skipUnless(sync_playwright and os.getenv("PORTAL_BROWSER_TEST"), "optional Chrome suite")
    def test_the_file_chrome_saves_from_every_link(self):
        base = f"http://127.0.0.1:{self.host.port}"
        with sync_playwright() as pw:
            page = pw.chromium.launch(channel="chrome").new_page(viewport={"width": 1500, "height": 1000})
            page.goto(base + "/strategies")
            page.locator("[name=username]").fill("admin")
            page.locator("[name=password]").fill("pw-123")
            page.locator("form.login-form button[type=submit]").click()
            checked = 0
            for url in (f"/strategies?tab=history&rid={RID}", f"/strategies/results/{RID}/"):
                page.goto(base + url)
                links = page.locator("a[href$='/signals.csv']")
                links.first.wait_for(state="attached")
                for i in range(links.count()):
                    with page.expect_download() as got:
                        links.nth(i).evaluate("a => a.click()")
                    self.assertEqual(got.value.suggested_filename, NAME)
                    checked += 1
            self.assertGreaterEqual(checked, 3)
            page.context.browser.close()


if __name__ == "__main__":
    unittest.main()
