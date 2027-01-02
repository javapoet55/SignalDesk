"""Offline checks for all three builder paths, including the real strategy runner."""
import base64
import http.client
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import backtests
import builder_rules as rules
import server
import strategies as sm
import strategy_builder as builder
from test_server import LiveServer, _REAL_PROTECTED_CHANGE_LABEL
from test_strategies import make_scan, wait_idle


SOURCE = b'''def finviz_signals(tickers, asof, cache):
    return [dict(Ticker=t, Status="BUY" if t != "WAIT" else "NO SIGNAL") for t in tickers]
'''


def rule(metric="price", op="gt", value=5, period=1, upper=0):
    return dict(metric=metric, op=op, value=value, period=period, upper=upper)


def layer(*items, match="all"):
    return dict(match=match, rules=list(items))


def wait(st, job):
    for _ in range(200):
        result = builder.result(st, job)
        if not result.get("pending"):
            return result
        time.sleep(.05)
    raise AssertionError("Builder job timed out")


class Filters(unittest.TestCase):
    def test_ssl_hybrid_example_excludes_today_from_volume_and_ignores_future(self):
        history = {f"{i:03}": {"A": {"c": 5 + i / 10, "v": 500000}} for i in range(201)}
        history["199"]["A"]["v"] = 1000001
        history["200"]["A"] = {"c": 0, "v": 0}
        config = rules.validate(layer(rule("price", "between", 5, 1, 100),
                                      rule("rvol", "gt", 2, 30), rule("rsi", "gt", 50, 14),
                                      rule("sma", "gt", 0, 200), rule("avgvol", "gte", 500000, 30)))
        result = rules.evaluate(history, "199", ["A", "A", "NONE"], [config])
        self.assertEqual(result["matches"], ["A"])
        self.assertEqual([r["remaining"] for r in result["steps"]], [2, 1, 1, 1, 1, 1])
        self.assertIn("insufficient data", result["excluded"][0]["reason"])
        history["199"]["A"]["v"] = 1000000
        self.assertFalse(rules.evaluate(history, "199", ["A"], [config])["matches"])
        del history["180"]["A"]
        self.assertFalse(rules.evaluate(history, "199", ["A"], [layer(rule("avgvol", "gt", 1, 30))])["matches"])

    def test_any_cannot_bypass_parent_and_handles_class_shares(self):
        history = {"day": {"A": {"c": 10}, "B": {"c": 15}, "C.D": {"c": 20}}}
        parent = layer(rule("price", "gte", 15))
        child = layer(rule("price", "lt", 12), rule("price", "gt", 15), match="any")
        result = rules.evaluate(history, "day", ["A", "B", "C-D"], [parent, child])
        self.assertEqual((result["total"], result["matches"]), (2, ["C-D"]))
        self.assertEqual([r["remaining"] for r in result["steps"]], [2, 0, 1])

    def test_no_code_malformed_or_nonfinite_rules(self):
        for r in [rule("exec"), rule(op="=="), rule(period=-1), rule(value=float("nan")),
                  rule(value=True), rule(period=253), rule("rsi", value=101), rule("sma", "between"),
                  dict(rule(), code="print(1)"), rule("price", "between", 10, upper=5)]:
            with self.subTest(r=r), self.assertRaises(ValueError):
                rules.validate(layer(r))

    def test_no_status_csv_and_whole_script_status_agree(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "signals.csv").write_text("Ticker,Price\nA,10\nB,2\n")
            (out / "ticker_status.csv").write_text("Ticker,Status\nA,SIGNAL\nB,SIGNAL\n")
            rules.filter_files(out, {"day": {"A": {"c": 10}, "B": {"c": 2}}},
                               "day", [layer(rule())], sm.read_csv)
            self.assertEqual(server.signal_tickers(out), ["A"])
            self.assertIn("B,FILTERED OUT", (out / "ticker_status.csv").read_text())


class StrategyCopies(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        st = self.st = sm.StrategyManager(root, root / "scans", ZoneInfo("America/Los_Angeles"), {}, lambda m: None)
        self.assertFalse(st.sandbox_error, st.sandbox_error)
        make_scan(st.reports_dir, "2026-10-30_170000", ["A", "B", "WAIT"])
        self.cache = {"history": {f"2026-10-{d}": {"A": {"c": d - 24}, "B": {"c": 2}, "WAIT": {"c": 15}}
                                  for d in range(27, 31)}, "tickers": ["A", "B", "WAIT"]}
        st.prices.trading_days = lambda: sorted(self.cache["history"])
        st.prices.build_cache = lambda *a, **kw: (self.cache, {})
        self.name = st.import_new("ssl_hybrid.py", SOURCE)
        self.original = st.meta()[self.name]
        self.data = dict(layer(rule()), base=self.name, version=self.original["sha256"])

    def test_import_reuse_collision_and_invalid_upload(self):
        st = self.st
        self.assertEqual(st.import_new("ssl_hybrid.py", SOURCE), self.name)
        self.assertEqual(st.import_new("ssl_hybrid.py", SOURCE + b"\n"), "ssl_hybrid_2")
        with self.assertRaises(ValueError):
            st.import_new("bad.py", b"invalid =")
        with self.assertRaises(ValueError):
            builder.save(st, self.name, self.data)
        with self.assertRaisesRegex(ValueError, "changed"):
            builder.save(st, "stale", dict(self.data, version="other"))
        self.assertEqual(st.meta()[self.name], self.original)
        self.assertEqual((st.scripts_dir / "ssl_hybrid.py").read_bytes(), SOURCE)

    def test_create_from_scan_or_extend_existing_without_saving_preview(self):
        for name, picks in [("", ["A", "WAIT"]), (self.name, ["A"])]:
            job = builder.action(self.st, dict(self.data, base=name, action="preview"))
            result = wait(self.st, job["job"])
            self.assertEqual(result["matches"], picks)
            self.assertEqual(self.st.results(), [])
            self.assertEqual(list(self.st.meta()), [self.name])
        builder.save(self.st, "from_scan", dict(self.data, base=""))
        self.assertEqual(self.st.meta()["from_scan"]["builder"]["base"], "")

    def test_saved_copy_run_replay_and_restore(self):
        st = self.st
        name = builder.save(st, "filtered", self.data)
        saved = st.meta()[name]
        self.assertNotEqual(saved["sha256"], self.original["sha256"])
        self.assertEqual(st.meta()[self.name], self.original)
        self.assertEqual((st.scripts_dir / saved["file"]).read_bytes(), SOURCE)
        st.delete_strategy(self.name)
        st.delete_strategy(name)
        st.restore_strategy("trash", next(r["id"] for r in st.archive_entries("trash") if r["name"] == name))
        self.assertEqual(st.meta()[name]["builder"], saved["builder"])
        st.enqueue(name, "latest", "close", "manual")
        wait_idle(st, timeout=10)
        run, = st.results()
        self.assertEqual(run["status"], "ok", run)
        folder = st.results_dir / run["id"]
        self.assertEqual(server.signal_tickers(folder), ["A"])
        buys, _, version, _ = backtests.replay(st, run, folder / "history_cache.json", ["A", "WAIT"], 4)
        self.assertEqual(buys, {"A": {"2026-10-30"}, "WAIT": set()})
        self.assertEqual(version, saved["sha256"])


class AI(unittest.TestCase):
    def test_astra_schema_and_no_code_in_prompt_or_report(self):
        answer = dict(layer(rule()), summary="Above $5", clarification="")
        with patch.dict(os.environ, {"OPENAI_API_KEY": "fake", "RESEARCH_OPENAI_MODEL": ""}), \
                patch("research_copilot.urllib.request.urlopen") as http:
            http.return_value.__enter__.return_value.read.return_value = json.dumps({
                "status": "completed", "output": [{"type": "message", "content": [
                    {"type": "output_text", "text": json.dumps(answer)}]}]}).encode()
            data = builder.generate({"prompt": "over $5", "base": "ssl_hybrid", "source": "secret"})
            self.assertEqual(data["rules"], [rule()])
            payload = json.loads(http.call_args.args[0].data)
            self.assertEqual(payload["model"], "gpt-6.2-astra")
            self.assertTrue(payload["text"]["format"]["strict"])
            self.assertFalse(payload["store"])
            self.assertNotIn("secret", payload["input"])
        with patch.object(builder.ai, "_request", return_value=("astra", "Report")) as ask:
            builder.report(dict(asof="day", base="base", match="all", matches=["SECRET"], steps=[], excluded=[]))
            self.assertNotIn("SECRET", str(ask.call_args))
            builder.explain({}, SOURCE)
            self.assertIn("finviz_signals", str(ask.call_args))

    def test_requires_consent_and_rejects_unsupported_model_output(self):
        with self.assertRaises(ValueError):
            builder.action(None, {"action": "explain"})
        for response in ["bad", '{"summary":"x","clarification":"Use a daily price."}',
                         json.dumps(dict(layer(rule("exec")), summary="x"))]:
            with patch.object(builder.ai, "_request", return_value=("astra", response)), self.assertRaises(ValueError):
                builder.generate({"prompt": "run this"})


class BuilderRoutes(unittest.TestCase):
    def test_multipart_import_and_actions(self):
        host = LiveServer()
        self.addCleanup(host.close)

        def post(route, data, mime="application/json"):
            conn = http.client.HTTPConnection("127.0.0.1", host.port, timeout=30)
            conn.request("POST", builder.PATH + route, data, headers={
                "Authorization": "Basic " + base64.b64encode(b"admin:pw-123").decode(), "Content-Type": mime})
            response = conn.getresponse()
            body = response.read()
            conn.close()
            return response, body

        body = (b'--edge\r\nContent-Disposition: form-data; name="file"; filename="ssl_hybrid.py"\r\n'
                b'Content-Type: application/octet-stream\r\n\r\n' + SOURCE + b'\r\n--edge--\r\n')
        mime = "multipart/form-data; boundary=edge"
        self.assertIn("ssl_hybrid.py", _REAL_PROTECTED_CHANGE_LABEL(builder.PATH + "/upload", body, mime))
        response, _ = post("/upload", body, mime)
        self.assertEqual(response.getheader("Location"), builder.PATH + "?upload=ssl_hybrid")
        st = host.app.strategies
        version = st.meta()["ssl_hybrid"]["sha256"]
        data = dict(base="ssl_hybrid", version=version)
        response, body = post("/action", json.dumps(dict(data, action="code")))
        self.assertEqual(json.loads(body)["text"], SOURCE.decode())
        self.assertEqual(post("/action", b'{"action":"explain"}')[0].status, 400)
        with patch.object(builder.ai, "_request", return_value=("astra", "Daily BUY rule")):
            _, body = post("/action", json.dumps(dict(data, action="explain", consent=True)))
            job = json.loads(body)["job"]
            wait(st, job)
            _, body = post("/action", json.dumps(dict(action="poll", job=job)))
            self.assertEqual(json.loads(body)["text"], "Daily BUY rule")
        self.assertEqual(post("/action", b'{"action":"preview","scan":"../oops"}')[0].status, 400)

    def test_authenticated_builder_and_save(self):
        host = LiveServer()
        self.addCleanup(host.close)
        path = builder.PATH
        self.assertIn(host.request("GET", path, auth=None)[0].status, (303, 401))
        response, page = host.request("GET", path + "?upload=%3C/script%3E")
        self.assertEqual(response.status, 200)
        self.assertIn("connect-src 'self'", response.getheader("Content-Security-Policy"))
        for text in (b"Create with AI", b"Use existing strategy", b"Upload Python strategy", b"Explain with AI"):
            self.assertIn(text, page)
        self.assertNotIn(b'"upload": "</script>', page)
        self.assertIn(path.encode(), host.request("GET", "/strategies")[1])
        form = {"name": "fresh", "draft": json.dumps(dict(layer(rule()), base=""))}
        self.assertTrue(_REAL_PROTECTED_CHANGE_LABEL(path + "/save", b"name=fresh", ""))
        for route in ("save", "upload", "action"):
            self.assertEqual(host.request("POST", path + "/" + route, form=form,
                                          headers={"Origin": "https://outside.invalid"})[0].status, 403)
        response, _ = host.request("POST", path + "/save", form=form)
        self.assertEqual(response.status, 303)
        self.assertEqual(response.getheader("Location"), path + "?saved=fresh")
        self.assertEqual(host.request("POST", path + "/save", form=form)[0].status, 400)
        st = host.app.strategies
        version = st.meta()["fresh"]["sha256"]
        self.assertIn(b"Stock price", host.request("GET", path + "?saved=fresh")[1])
        existing = {"backtest": "yes", "draft": json.dumps(dict(base="fresh", version=version, rules=[]))}
        with patch.object(st, "enqueue") as enqueue:
            response, _ = host.request("POST", path + "/save", form=existing)
            self.assertIn("saved=fresh&token=", response.getheader("Location"))
            self.assertEqual(enqueue.call_args.args[:3], ("fresh", "latest", "close"))
        self.assertEqual(list(st.meta()), ["fresh"])
