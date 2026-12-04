import json,unittest
from test_server import LiveServer
class TestResultBuyTxtLink(unittest.TestCase):
 def test_link_placement_and_all_unique_buy_tickers(self):
  srv=LiveServer();self.addCleanup(srv.close)
  rid='2026-12-03_120054_fmfi_scanner';folder=srv.app.strategies.results_dir/rid;folder.mkdir()
  (folder/'meta.json').write_text(json.dumps(dict(strategy='fmfi_scanner',status='ok',asof='2026-12-02')))
  (folder/'signals.csv').write_text('Ticker,Status,Close\nAAA,BUY,10\nBBB,NO SIGNAL,20\nCCC,BUY SIGNAL,30\nAAA,BUY,10\nDDD,ERROR,40\nEEE,SIGNAL,50\n')
  url=f'/strategies/results/{rid}/signal_tickers.txt'
  response,body=srv.request('GET',f'/strategies/results/{rid}/');self.assertEqual(response.status,200)
  page=body.decode();start=page.index("<div class='infoline'>");end=page.index('</div>',start)
  info=page[start:end]
  self.assertIn("class='buy-tickers-txt'",info);self.assertIn("href='"+url+"'",info);self.assertIn('>TXT</a>',info)
  response,body=srv.request('GET',url)
  self.assertEqual(body,b'AAA,CCC,EEE\n');self.assertEqual(response.getheader('Content-Type'),'text/plain; charset=utf-8')
  self.assertIn('inline;',response.getheader('Content-Disposition'))
  response,_=srv.request('GET',url,auth=None);self.assertEqual(response.status,303)
