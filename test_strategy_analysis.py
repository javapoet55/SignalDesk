import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
import strategy_analysis as a
import prices
from test_server import LiveServer

class AnalysisTests(unittest.TestCase):
    def test_excludes_signal_day_and_flags_missing(self):
        days = a.sessions('2026-11-25',30)
        self.assertEqual(len(days),31)
        self.assertNotIn('2026-11-21',days)
        bars={d:dict(v=100,c=10) for d in days}
        bars[days[-1]] = dict(v=200,c=12)
        row=a.calculate('A',days[-1],days,bars)
        self.assertEqual(row['average'],100)
        self.assertEqual(row['relative_volume'],2)
        self.assertAlmostEqual(row['period_price_change_percent'],20)
        del bars[days[0]]
        self.assertIsNone(a.calculate('A',days[-1],days,bars)['relative_volume'])

    def test_zero_and_nan_do_not_rank(self):
        self.assertIsNone(a.calculate('A','2026-01-02',['2026-01-01','2026-01-02'],{'2026-01-01':{'v':0},'2026-01-02':{'v':200}})['relative_volume'])
        self.assertIsNone(a.calculate('A','2026-01-02',['2026-01-01','2026-01-02'],{'2026-01-01':{'v':float('nan')},'2026-01-02':{'v':200}})['relative_volume'])

    def test_cache_reuse_fetch_sort_and_buy_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); store=prices.PriceStore(root/'prices')
            folder=root/'run';folder.mkdir()
            (folder/'signals.csv').write_text('Ticker,Status,As_Of\nA,BUY,2026-11-25\nB,BUY,2026-11-25\nC,NO SIGNAL,2026-11-25\n')
            days=a.sessions('2026-11-25',30)
            def fetch(day):
                return [dict(T=s,o=10,h=11,l=9,c=10,v=(v if day==days[-1] else 100)) for s,v in [('A',150),('B',300)]]
            client=SimpleNamespace(grouped_daily=fetch)
            st=SimpleNamespace(prices=store,client=client)
            facts=a.evidence(st,folder,{'strategy':'scanner'},30)
            rows=facts['E2']['rows'];self.assertEqual([r['symbol'] for r in rows],['B','A'])
            self.assertEqual(rows[0]['relative_volume'],3)
            with patch.object(client,'grouped_daily',side_effect=AssertionError('cache must be reused')):
                self.assertEqual(a.evidence(st,folder,{'strategy':'scanner'},30)['E2'],facts['E2'])

    def test_routes_and_controls(self):
        host=LiveServer();self.addCleanup(host.close)
        rid='2026-11-25_120000_scanner'
        folder=host.app.strategies.results_dir/rid;folder.mkdir()
        (folder/'meta.json').write_text(json.dumps(dict(id=rid,status='ok',strategy='scanner',asof='2026-11-25')))
        (folder/'signals.csv').write_text('Ticker,Status\nA,BUY\n')
        res,body=host.request('GET','/strategies/analyze?rid='+rid)
        self.assertEqual(res.status,200);self.assertIn(b'Analyze BUY stocks',body)
        res,_=host.request('GET','/strategies/analyze?rid='+rid,auth=None)
        self.assertEqual(res.status,303)
        res,_=host.request('POST','/strategies/analyze',form={'rid':rid},headers={'Origin':'https://evil.example'})
        self.assertEqual(res.status,403)
        with patch.object(a,'submit') as submit:
            res,_=host.request('POST','/strategies/analyze',form={'rid':rid,'window':'30','question':'Show high volume'},headers={'Origin':f'http://127.0.0.1:{host.port}'})
            self.assertEqual(res.status,303)
            submit.assert_called_once_with(host.app.strategies,rid,30,'Show high volume')
        with self.assertRaises(ValueError):a.load_run(host.app.strategies,'../../etc')

class AnalysisPageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.rid = '2026-11-25_120000_scanner'
        self.st = SimpleNamespace(results_dir=Path(tmp.name))
        self.folder = self.st.results_dir / self.rid
        self.folder.mkdir()
        (self.folder / 'meta.json').write_text(json.dumps({
            'status': 'ok', 'strategy': 'Test <scanner>', 'asof': '2026-11-25',
        }))
        (self.folder / 'signals.csv').write_text('Ticker,Status\nONE,BUY\nTWO,SELL\n')
        self.handler = SimpleNamespace(app=SimpleNamespace(strategies=self.st),
                                       _html=lambda status, body: body)
        self.row = dict(symbol='ONE', date='2026-11-25', volume=200, average=100, relative_volume=2)
        self.facts = {'E2': {'rows': [self.row]}, 'E3': {'bars': 'private-bar-fixture'}}

    def test_initial_page_and_running_state(self):
        page = a.page(self.handler, self.rid)
        self.assertIn('1 BUY signal', page)
        self.assertIn('Nov 25, 2026', page)
        self.assertIn('Test &lt;scanner&gt;', page)
        self.assertIn('name="window"', page)
        self.assertIn('Saved prompts', page)
        self.assertIn('Data &amp; privacy', page)
        self.assertNotIn('http-equiv="refresh"', page)
        with patch.object(a, '_ACTIVE', {self.rid}):
            page = a.page(self.handler, self.rid)
        self.assertIn('http-equiv="refresh"', page)
        self.assertIn('<fieldset disabled>', page)

    def test_existing_result_escapes_text_and_omits_bars(self):
        injection = '</textarea></script><img src=x onerror="alert(1)">'
        state = dict(status='complete', question=injection, answer=injection, window=23, facts=self.facts)
        a.sm._atomic_json(a.state_path(self.folder), state)
        page = a.page(self.handler, self.rid)
        self.assertNotIn(injection, page)
        self.assertNotIn('private-bar-fixture', page)
        js = page.split('<script id="analysis-data" type="application/json">')[1].split('</script>')[0]
        data = json.loads(js)
        self.assertEqual(data['answer'], injection)
        self.assertEqual(data['rows'], [self.row])
        self.assertEqual(data['history'][0]['window'], 23)

    def test_history_is_bounded_and_does_not_duplicate_market_data(self):
        state = {}
        for i in range(15):
            state = dict(status='complete', question=str(i), facts=self.facts, history=a.recent(state))
        history = a.recent(state)
        self.assertEqual(len(history), 10)
        self.assertEqual(history[0], {'question': '14'})
        self.assertEqual(history[-1], {'question': '5'})

    def test_model_selections_are_limited_to_the_run(self):
        reply = dict(answer='ONE [E2]', view='selected', prices=True, symbols=['TWO','ONE','ONE'],
                     rows=[dict(symbol='ONE', volume=999)])
        fields = a.answer_fields(json.dumps(reply), [self.row])
        self.assertEqual(fields, dict(answer='ONE [E2]', view='selected', prices=True, symbols=['ONE']))
        self.assertEqual(a.answer_fields('Old answer', []), {'answer':'Old answer'})
        self.assertEqual(a.answer_fields(json.dumps(reply), [])['view'], 'top')

    def test_structured_answer_followed_by_metrics_only_and_ai_failure(self):
        import io
        import os

        def mock_response(req, timeout):
            payload = json.loads(req.data)
            self.assertFalse(payload['store'])
            self.assertTrue(payload['text']['format']['strict'])
            self.assertEqual(json.loads(payload['input'])['question'], 'Show ONE')
            answer = json.dumps(dict(answer='ONE is at 2× [E2].', view='selected',
                                     symbols=['ONE'], prices=False))
            output = [{'type': 'message', 'content': [{'type': 'output_text', 'text': answer}]}]
            return io.BytesIO(json.dumps(dict(status='completed', output=output)).encode())

        with (
            patch.object(a, 'evidence', return_value=self.facts),
            patch.object(a.threading, 'Thread', side_effect=lambda target, daemon: SimpleNamespace(start=target)),
            patch.dict(os.environ, OPENAI_API_KEY='test-only'),
            patch('urllib.request.urlopen', side_effect=mock_response) as request,
        ):
            a.submit(self.st, self.rid, 30, 'Show ONE')
            first = a.read_state(self.folder)
            self.assertEqual(first['symbols'], ['ONE'])
            self.assertEqual(first['answer'], 'ONE is at 2× [E2].')
            a.submit(self.st, self.rid, 10, '   ')
            self.assertEqual(request.call_count, 1)
            second = a.read_state(self.folder)
            self.assertEqual(second['history'][0]['answer'], first['answer'])
            self.assertNotIn('answer', second)
            request.side_effect = OSError()
            a.submit(self.st, self.rid, 5, 'Retry')
            failed = a.read_state(self.folder)
            self.assertIn('error', failed)
            self.assertEqual(failed['facts'], self.facts)
            self.assertEqual(failed['history'][1]['answer'], first['answer'])
