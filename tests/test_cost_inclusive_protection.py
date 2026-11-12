import asyncio
import json
import unittest
from datetime import datetime,timezone
from unittest.mock import MagicMock
import position_policy
import trading_workflow
from broker_recovery import RecoveryManager

class NewEntryProtectionTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime(2026,11,11,12,tzinfo=timezone.utc)
        self.trade={'id':1,'broker_position_id':'p','side':'LONG','quantity':1,'broker_fill_units':1,'policy_json':'{}'}
        self.position={'position_id':'p','instrument_id':1,'side':'LONG','open_rate':100,'units':1,'amount':50,'stop_loss_price':98,'take_profit_price':110,'unrealized_pnl':1}
        self.rate={'bid':101,'ask':101.1,'date':self.now.isoformat()}
        self.risk={'max_planned_loss_spend_pct':.1,'max_planned_loss_margin_pct':.1,'minimum_reward_risk':1,'protection_slippage_bps':10}
        self.execution={'max_order_spend_usd':200,'max_order_units':5}
    def test_mu_is_rejected_even_with_twenty_dollar_sizing(self):
        result=trading_workflow.size_order(side='SHORT',entry=681.87,atr=57.3935634068,equity=105000,cash=100000,leverage=2,positions=[],risk_rules={**self.risk,'stop_atr_multiple':1.5},execution_rules=self.execution)
        self.assertLessEqual(result['cost_inclusive_stop_risk'],20)
        self.assertTrue(any('actual committed margin' in reason for reason in result['execution_reasons']))
    def test_cost_inclusive_reward_risk_uses_loss_costs_in_denominator(self):
        result=trading_workflow.size_order(side='LONG',entry=100,atr=2,equity=10000,cash=10000,leverage=2,positions=[],risk_rules={**self.risk,'stop_atr_multiple':1.5,'target_reward_risk':1.5},execution_rules=self.execution)
        gate=result['economic_gate']
        self.assertAlmostEqual(gate['net_reward_risk'],gate['estimated_net_target_profit']/gate['estimated_stop_loss_with_costs'])
    def test_net_profit_floor_tightens_both_trailing_directions(self):
        for side,price,best in [('LONG',104,105),('SHORT',96,95)]:
            trade={**self.trade,'side':side,'policy_json':json.dumps({'atr14':10,'profit_trailing_policy_version':2,'protection_policy_version':1,'profit_protection_costs':2})}
            pos={**self.position,'side':side,'unrealized_pnl':4}
            result=position_policy.trailing_evidence(trade,pos,{'bid':price,'ask':price},best_price=best,rules={'profit_trailing_arming_basis':'atr'},now=self.now)
            # Use an armed ATR peak, then verify the floor is never behind net breakeven.
            result=position_policy.trailing_evidence(trade,pos,{'bid':price,'ask':price},best_price=112 if side=='LONG' else 88,rules={'profit_trailing_arming_basis':'atr'},now=self.now)
            self.assertGreaterEqual(result['trigger_price'],103) if side=='LONG' else self.assertLessEqual(result['trigger_price'],97)

class RiskCloseGuardTests(unittest.TestCase):
    def test_retired_guard_supersedes_without_broker_reads(self):
        manager=RecoveryManager(lambda:None,lambda *args:None,{'enforce_cost_inclusive_protection':True},clock=lambda:0)
        action={'position_id':'p'};trade={'id':1}
        adapter=MagicMock();adapter.get_positions.return_value={'available':False}
        self.assertFalse(asyncio.run(manager.authorize_risk_close(action,trade,adapter)))
        adapter.get_positions.assert_not_called()


class DurableRiskCloseTests(unittest.TestCase):
    def setUp(self):
        import test_broker_recovery as fixture
        fixture.RecoveryTests.setUp(self)
        self.manager.rules['enforce_cost_inclusive_protection']=True
        self.adapter.get_positions.return_value={'available':True,'positions':[self.p]}
        self.adapter.get_rate.return_value={'bid':100,'ask':100.1,'date':datetime.fromtimestamp(self.now,timezone.utc).isoformat()}
    # Reuse isolated-database helpers without inheriting unrelated tests.
    def trade(self,*a,**kw):
        import test_two_direction_workflow as f
        return f.DatabaseTests.trade(self,*a,**kw)
    def row(self,*a,**kw):
        import test_two_direction_workflow as f
        return f.DatabaseTests.row(self,*a,**kw)
    def update(self,*a,**kw):
        import test_two_direction_workflow as f
        return f.DatabaseTests.update(self,*a,**kw)
    def request(self):
        return asyncio.run(self.manager.request_close(self.t,self.p,self.adapter,'risk_protection:policy_breach'))
    def test_retired_risk_close_never_submits(self):
        self.request();self.request()
        self.adapter.close_position.assert_not_called()
        self.assertEqual(self.row(self.tid)['status'],'OPEN')
        self.assertIsNone(self.manager.get(self.tid,'close'))


class MaintenanceRolloutTests(unittest.TestCase):
    setUp=DurableRiskCloseTests.setUp
    trade=DurableRiskCloseTests.trade
    row=DurableRiskCloseTests.row
    update=DurableRiskCloseTests.update
    def test_legacy_trade_is_not_rewritten_by_retired_rollout(self):
        import makemoney as app
        self.rules['position_manager'].update(enforce_cost_inclusive_protection=True,profit_trailing_enabled=False)
        self.rules['risk_manager'].update(minimum_reward_risk=1,max_planned_loss_margin_pct=.1)
        self.p.update(stop_loss_price=98,take_profit_price=110)
        self.update(self.tid,stop_loss_price=98,take_profit_price=110)
        self.adapter.get_rate.return_value={'bid':100,'ask':100.1,'date':datetime.now(timezone.utc).isoformat()}
        before=self.row(self.tid)['config_json']
        asyncio.run(app._manage_etoro_demo_positions(self.settings))
        row=self.row(self.tid);saved=json.loads(row['policy_json'])
        self.assertNotIn('protection_policy_version',saved)
        self.assertNotIn('protection_rollout',saved)
        self.assertNotIn('profit_protection_costs',saved)
        self.assertEqual(row['config_json'],before)
        self.adapter.close_position.assert_not_called()

    def test_held_policy_breach_does_not_close(self):
        import makemoney as app
        self.rules['position_manager'].update(enforce_cost_inclusive_protection=True)
        self.rules['risk_manager'].update(minimum_reward_risk=1,max_planned_loss_margin_pct=.1)
        self.p.update(stop_loss_price=90,take_profit_price=110)
        self.update(self.tid,stop_loss_price=90,take_profit_price=110)
        self.adapter.get_rate.return_value={'bid':100,'ask':100.1,'date':datetime.now(timezone.utc).isoformat()}
        asyncio.run(app._manage_etoro_demo_positions(self.settings))
        self.adapter.close_position.assert_not_called()
        self.assertEqual(self.row(self.tid)['status'],'OPEN')

if __name__=='__main__':unittest.main()
