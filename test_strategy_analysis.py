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
