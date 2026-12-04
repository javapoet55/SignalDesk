import copy,unittest
from unittest.mock import patch
import vectorbt_workspace as vb
from test_vbt_workspace_fixes import cohort_job,summary,KEY
class TestPendingResults(unittest.TestCase):
 def job(self,completed=0):
  job=cohort_job(profit_target_pct=2.0,exit_on_target=True,entry_basis='signal_close',completed_sessions=completed)
  job['inputs'].update(holds=[7],signal_day='2026-12-03',dates=['2026-12-03','2026-12-14'],prices={'ABC':[100,None]})
  job['result'].update(outcomes={'ABC':['Pending exit']},target_hits={'ABC':[None]},target_fills={},days=['2026-12-03'],equity=[100000])
  return job
 def test_pending_not_presented_as_completed_or_zero_performance(self):
  job=self.job();before=copy.deepcopy(job);m=vb.report_data(job,'')
  with patch('dow_benchmark.equity',return_value=[]):html=vb.report(job,KEY,m,'All')
  self.assertIn('Awaiting exit prices',html);self.assertIn('1 pending · 0 closed',html)
  self.assertIn('No later trading session has completed',html);self.assertIn('open Date Range',html)
  self.assertNotIn('Backtest completed',html)
  self.assertIn('—',html.split('Total Return',1)[1].split('</article>',1)[0])
  self.assertEqual(job,before);self.assertEqual(m['total'],0)
 def test_later_pending_sessions_do_not_claim_no_elapsed_days(self):
  note=summary(self.job(2));self.assertNotIn('No later trading session',note);self.assertIn('not reached an observable exit',note)
