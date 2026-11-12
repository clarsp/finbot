import copy,json,unittest
from datetime import datetime,timezone
import analysis_scope as scope
import performance_analysis as performance
import outcome_notifications as outcomes
import workflow_store
import reporting_export
import makemoney as app
import test_two_direction_workflow as fixtures

class AnalysisScopeTests(unittest.TestCase):
    setUp=fixtures.DatabaseTests.setUp
    trade=fixtures.DatabaseTests.trade
    row=fixtures.DatabaseTests.row
    update=fixtures.DatabaseTests.update
    def seed(self):
        tid=self.trade();self.update(tid,status='CLOSED',broker_position_id='removed',realized_pnl=-536.4)
        c=app.get_connection()
        c.execute('INSERT INTO broker_closed_positions VALUES (?,?,?,?,?)',('removed','2026-10-15T13:33:00Z',-536.4,0,'{}'))
        c.execute('INSERT INTO broker_closed_positions VALUES (?,?,?,?,?)',('kept','2026-10-16T13:33:00Z',100,0,'{}'))
        c.execute('INSERT INTO app_settings VALUES (?,?)',(scope.SETTING,json.dumps([{'trade_id':tid,'position_id':'removed'}])))
        c.commit();return c,tid
    def test_all_realized_readers_exclude_position_without_deleting_broker_evidence(self):
        c,tid=self.seed();self.addCleanup(c.close)
        self.assertEqual(outcomes.report(c)['summary']['net_profit'],100)
        self.assertEqual(workflow_store.broker_performance(c)['reported_closed_net_profit'],100)
        self.assertEqual(len(scope.ledger(c)),1)
        self.assertEqual(c.execute('SELECT count(*) FROM broker_closed_positions').fetchone()[0],2)
        self.assertEqual(c.execute('SELECT realized_pnl FROM trades WHERE id=?',(tid,)).fetchone()[0],-536.4)
    def test_new_and_saved_reviews_adjust_period_groups_and_cumulative_idempotently(self):
        c,tid=self.seed();self.addCleanup(c.close)
        start=datetime(2026,10,12,tzinfo=timezone.utc);end=datetime(2026,10,19,tzinfo=timezone.utc)
        evidence=performance.build_evidence(c,start,end)
        self.assertEqual(evidence['summary']['net_profit'],100)
        removed={'trade_id':tid,'position_id':'removed','net_profit':-536.4,'reported_fees':0,'symbol':'META','side':'LONG','policy_cohort':'legacy'}
        kept={**removed,'trade_id':None,'position_id':'kept','net_profit':100,'symbol':'KEEP'}
        old={'window_end':end.isoformat(),'evidence':{'outcomes':[removed,kept],'summary':performance.statistics([removed,kept]),'cumulative_summary':performance.statistics([removed,kept]),'groups':{},'recommendations':['Only 2 old outcomes'],'minimum_sample':20}}
        original=copy.deepcopy(old);adjusted=scope.adjust_review(c,old)
        self.assertEqual(old,original)
        self.assertEqual(adjusted['evidence']['summary']['closed_positions'],1)
        self.assertEqual(adjusted['evidence']['summary']['net_profit'],100)
        self.assertEqual(adjusted['evidence']['cumulative_summary']['net_profit'],100)
        self.assertNotIn('META',adjusted['evidence']['groups']['symbol'])
        self.assertEqual(scope.adjust_review(c,adjusted),adjusted)
        c.execute('INSERT INTO performance_reviews(cadence,period_key,created_at,window_start,window_end,version,evidence) VALUES (?,?,?,?,?,?,?)',('weekly','2026-10-12',end.isoformat(),start.isoformat(),end.isoformat(),'test',json.dumps(old['evidence'])));c.commit()
        self.assertEqual(performance.list_reviews(c)[0]['evidence']['summary']['net_profit'],100)
        self.assertEqual(json.loads(c.execute('SELECT evidence FROM performance_reviews').fetchone()[0]),old['evidence'])
    def test_export_cannot_resurrect_excluded_lifecycle_and_projects_old_reviews(self):
        c,tid=self.seed();path=app.DB_PATH;c.close()
        snapshot=reporting_export.build_snapshot(path,now=datetime(2026,10,20,tzinfo=timezone.utc))
        self.assertFalse(any(str(t['id'])==str(tid) or t.get('broker_position_id')=='removed' for t in snapshot['trades']))
        self.assertFalse(any(str(e['trade_id'])==str(tid) for e in snapshot['events']))
    def test_review_refresh_rebuilds_old_reviews_and_preserves_other_collections(self):
        from scripts.refresh_analysis_reviews import replace_reviews
        c,tid=self.seed();self.addCleanup(c.close)
        c.execute('INSERT INTO performance_reviews(cadence,period_key,created_at,window_start,window_end,version,evidence) VALUES (?,?,?,?,?,?,?)',('weekly','2026-10-12','2026-10-19T00:00:00Z','2026-10-12T00:00:00Z','2026-10-19T00:00:00Z','test',json.dumps({'outcomes':[],'summary':performance.statistics([])})))
        snapshot={'trades':[{'id':99}],'performance_reviews':[]}
        previous={'schema_version':2,'parts':[{'kind':'performance_reviews','period':'2026-10-19'},{'kind':'trades','period':'2026-10-13'}]}
        adjusted,rebuilt=replace_reviews(snapshot,previous,{('configuration','2026-11-12')},c)
        self.assertEqual(adjusted['trades'],snapshot['trades'])
        self.assertEqual(len(adjusted['performance_reviews']),1)
        self.assertIn(('performance_reviews','2026-10-19'),rebuilt)
        self.assertNotIn(('trades','2026-10-13'),rebuilt)
        self.assertEqual(snapshot['performance_reviews'],[])

    def test_invalid_registry_does_not_silently_include_deleted_positions(self):
        c,tid=self.seed();self.addCleanup(c.close)
        c.execute('UPDATE app_settings SET value=? WHERE key=?',('{}',scope.SETTING))
        with self.assertRaises(ValueError):scope.exclusions(c)

if __name__=='__main__':unittest.main()
