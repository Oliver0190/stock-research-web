"""Regression tests for model boundaries, restart-safe actions and aligned comparisons."""
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from backend.market import HK
from backend.paper import PaperService
from backend.paper_agent import Plan, check_plan
from backend.paper_benchmark import advance, capital_factors
from backend.paper_context import build_agent_context
from backend.paper_live import live_tick
from backend.service import ResearchService
from backend.store import Store, encode


def answer(plan):
    args = json.dumps(plan, ensure_ascii=False)
    tool = MagicMock()
    tool.id = 'tool'
    tool.function.name = 'submit_plan'
    tool.function.arguments = args
    tool.model_dump.return_value = {'function': {'name': 'submit_plan', 'arguments': args}}
    message = SimpleNamespace(content='', tool_calls=[tool])
    usage = SimpleNamespace(total_tokens=15, prompt_tokens=12, completion_tokens=3, prompt_cache_hit_tokens=4)
    return SimpleNamespace(usage=usage, choices=[SimpleNamespace(message=message)])


class V2Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        r = ResearchService(Store(Path(tmp.name) / 'book.db'), {
            'market': 'HK', 'watchlist': [{'symbol': '02628', 'name': '样本'}], 'llm': {'model':'test'}})
        self.addCleanup(r.close)
        self.now = datetime(2026, 11, 30, 10, 15, tzinfo=HK)
        self.paper = PaperService(r, clock=lambda: self.now, mode='intraday')
        self.addCleanup(self.paper.close)
        self.paper.store.put_snapshot('02628', {'data_date': '2026-11-27', 'complete': True,
            'analysis': {'kline': {'close': 23.26}, 'debug_cents': 7}}, self.now.isoformat())
        with self.paper.transaction() as (state, _):
            state.update(last_session='2026-11-27', cash_cents=7_600_000, enabled=True)
            state['positions']['02628'] = {'name': '样本', 'quantity':1000, 'mark_price':23.26,
                'mark_date':'2026-11-27','cost_cents':2_000_000,'opened_on':'2026-11-27'}
            state['orders'].append({'id':'buy','symbol':'02628','status':'filled','side':'buy',
                'fill_date':'2026-11-27','invalidation':'若收盘跌破支撑则复核'})
        self.check = {'symbol':'02628','note':'原论点仍然成立，价格尚未跌破支撑。','invalidation_triggered':False}
        self.plan = {'summary':'正在验证模拟交易边界','position_checks':[self.check], 'actions':[]}

    def tick(self):
        def quote(*args):
            return {'02628': {'name':'样本','price':24,'previous_close':23.26,'change_pct':3.18,
                              'volume':2000,'at':self.now.isoformat()}}
        with patch.dict('os.environ', {'DEEPSEEK_API_KEY':'test'}):
            return live_tick(self.paper, lots={'02628':1000}, checked={'02628'}, quote_fetch=quote)

    def test_preloaded_lot_correction_and_usage(self):
        action = {'symbol':'02628','side':'sell','quantity':500,'reason':'模拟减仓以降低当前组合的集中风险',
                  'invalidation':'后续报价异常时取消交易'}
        with patch('backend.paper_agent._client') as client:
            create = client.return_value.__enter__.return_value.chat.completions.create
            create.side_effect = [answer({**self.plan, 'actions':[action]}), answer(self.plan)]
            self.assertEqual(self.tick(), 'decided')
            messages = create.call_args.kwargs['messages']
            self.assertNotIn('_cents', encode(messages))
            self.assertNotIn('raw_close', encode(messages))
            self.assertEqual(messages[-1]['role'], 'tool')
            correction = json.loads(messages[-1]['content'])
            self.assertEqual(correction['correction'], 1)
            self.assertEqual(correction['02628']['lot'], 1000)
            self.assertEqual(correction['02628']['sellable_qty'], 1000)
            self.assertIn('交易单位', correction['error'])
        snap = self.paper.snapshot()
        self.assertEqual(len(snap['orders']), 1)
        self.assertEqual(snap['positions']['02628']['last_check']['note'], self.check['note'])
        d = self.paper.decision(snap['decisions'][0]['id'])
        self.assertEqual((d['usage']['total_tokens'], d['usage']['prompt_cache_hit_tokens']), (30, 8))
        self.assertEqual(d['trigger']['changes_pct'], {'02628':3.18})
        self.assertEqual(d['prompt_version'], 'agent-v2.0')
        ctx = d['context']
        pos = ctx['positions']['02628']
        self.assertEqual((ctx['cash'], ctx['equity'], ctx['exposure_pct']), (76000, 100000, 24))
        self.assertEqual((pos['market_value'], pos['position_pct'], pos['unrealized_pnl_pct']), (24000,24,20))
        self.assertEqual((pos['holding_days'],pos['sellable_qty'],pos['snapshot']['max_buy_qty']), (3,1000,0))
        self.assertEqual(pos['entry_conditions'][0]['invalidation'], '若收盘跌破支撑则复核')
        self.assertIn('prior_day_analysis', pos['snapshot'])
        self.assertEqual((pos['snapshot']['live_price'],pos['snapshot']['prior_close']), (24,23.26))

    def test_two_corrections_exhausted_no_quota_spent(self):
        with patch('backend.paper_agent._client') as client:
            create = client.return_value.__enter__.return_value.chat.completions.create
            create.side_effect = [answer({**self.plan, 'position_checks':[]}) for _ in range(3)]
            self.assertEqual(self.tick(), 'model-error')
            self.assertEqual(create.call_count, 3)
        s = self.paper.snapshot()
        self.assertEqual(s['live']['attempts'], 0)
        self.assertEqual(s['decisions'][0]['usage']['total_tokens'],45)
        self.assertNotIn('last_check', s['positions']['02628'])

    def test_close_mode_uses_the_same_lot_validator_and_preloaded_checks(self):
        action = {'symbol':'02628','side':'sell','quantity':500,'reason':'此前的持仓条件已经发生改变',
                  'invalidation':'若报价不连续则取消'}
        record = {'session':'2026-11-27','created_at':self.now.isoformat(),'trigger':{'kind':'daily_close'},
                  'evidence':{'02628':{'name':'样本','symbol':'02628','tradable':True,
                                      'lot':1000,'raw_close':23.26}}, 'trace':[]}
        valid = {**self.plan, 'actions':[{**action, 'quantity':1000}]}
        with patch('backend.paper_agent._client') as client:
            create = client.return_value.__enter__.return_value.chat.completions.create
            create.side_effect = [answer({**self.plan, 'actions':[action]}), answer(valid)]
            self.paper.request_plan(record, self.paper.snapshot())
            messages = create.call_args.kwargs['messages']
            self.assertNotIn('_cents', encode(messages))
            self.assertEqual(json.loads(messages[-1]['content'])['02628']['sellable_qty'], 1000)
        self.assertEqual(record['plan']['actions'][0]['quantity'], 1000)
        self.assertEqual(record['context']['positions']['02628']['snapshot']['close_price'], 23.26)
        self.assertEqual(record['usage']['total_tokens'], 30)

    def test_triggered_hold_requires_reason_and_daily_boundary(self):
        triggered = {**self.check, 'invalidation_triggered':True}
        plan = Plan.model_validate({**self.plan, 'position_checks':[triggered]}).model_dump()
        self.assertTrue(check_plan(plan, {'02628':{}}))
        plan['position_checks'][0]['override_reason'] = '后续公告澄清了此前的经营风险'
        self.assertIsNone(check_plan(plan, {'02628':{}}))
        record = {'session':'2026-11-27','created_at':self.now.isoformat(),'trigger':{'kind':'daily_close'}}
        evidence = {'02628':{'name':'样本','symbol':'02628','tradable':True,'lot':1000,'raw_close':23.26,
                             'financials':{'hidden_cents':123}}}
        ctx, details = build_agent_context(self.paper.snapshot(), evidence, record)
        self.assertNotIn('_cents', encode([ctx,details]))
        self.assertEqual(details['02628']['close_price'],23.26)
        self.assertNotIn('live_price', details['02628'])

    def test_confirmed_dividend_reconciles_only_once_and_never_unlocks_splits(self):
        rows = [{'date':'2026-11-30','open':23,'close':23,'dividend':0.1,'split':0},
                {'date':'2026-12-01','open':22,'close':22,'dividend':0,'split':0}]
        quotes = {'02628':{'rows':rows}}
        self.assertFalse(self.paper.settle(quotes, '2026-12-01'))
        view = self.paper.snapshot()
        key = '02628:2026-11-30:cash_dividend'
        approvals = view['pending_actions']
        self.assertEqual(approvals[key]['amount_cents'], 10000)
        self.assertFalse(self.paper.settle(quotes,'2026-12-01',confirmations={}))
        changed = deepcopy(quotes)
        changed['02628']['rows'][0]['split'] = 2
        self.assertFalse(self.paper.settle(changed, '2026-12-01', confirmations=approvals))
        self.assertTrue(self.paper.snapshot()['blocked'])
        self.assertTrue(self.paper.settle(quotes,'2026-12-01',confirmations=approvals))
        self.assertTrue(self.paper.settle(quotes,'2026-12-01',confirmations=approvals))
        s = self.paper.snapshot()
        self.assertEqual(s['cash_cents'],7_610_000)
        self.assertFalse(s['blocked'])
        self.assertEqual(s['equity'][0]['value_cents'],9_910_000)
        self.assertEqual(s['equity'][-1]['value_cents'],9_810_000)
        self.assertEqual(s['contributed_cents'],10_000_000)

    def test_common_base_contributions_dividends_and_incomplete_data(self):
        book = {'since':'2026-11-27','points':[],'symbols':['X','Y']}
        days = ['2026-11-27','2026-11-30']
        equity = [{'date':days[0], 'value_cents':10000},
                  {'date':days[1], 'value_cents':20000, 'contribution_count':1}]
        factors = capital_factors({'contributions':[{'amount_cents':10000,'equity_before_cents':10000}]})
        quotes = {'X':{'rows':[{'date':days[0],'close':10,'dividend':0,'split':0},
                              {'date':days[1],'close':10,'dividend':1,'split':0}]}}
        index = dict(zip(days,[100,98]))
        self.assertTrue(advance(book,equity,factors,quotes,index,'HK'))
        self.assertFalse(book['points'])
        quotes['Y'] = deepcopy(quotes['X'])
        quotes['Y']['rows'][1]['dividend'] = 0
        for _ in range(2):
            self.assertIsNone(advance(book,equity,factors,quotes,index,'HK'))
        self.assertEqual(book['points'][-1], {'date':days[1],'agent':100,'equal':105,'index':98})

    def test_overview_counts_beyond_400_and_omits_detail(self):
        store = self.paper.store
        with store.connect() as db:
            db.executemany("""INSERT INTO reports VALUES (?, '02628','2026-11-27','2026-11-27',
                'closing','title','body','summary','important','rules','now',NULL,'{}')""",
                [(str(i),) for i in range(405)])
        view = self.paper.research.overview('2026-11-27')
        self.assertEqual(view['stocks'][0]['unread'], 405)
        self.assertNotIn('body', view['reports'][0])
        self.assertNotIn('fundamentals', view['stocks'][0]['snapshot'])
        self.assertEqual(store.report('1')['body'],'body')
