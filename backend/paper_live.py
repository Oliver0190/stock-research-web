"""A market-session tick for the paper experiment. Order intent and fill observations are distinct."""
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
import uuid

from backend.live_quotes import fetch_quotes
from backend.market import market_context
from backend.paper_risk import LIVE_VERSION, cents
from backend.paper_agent import PROMPT_VERSION, propose
from backend.paper_benchmark import update_benchmark
from backend.store import encode
from backend.paper_watch import affordable_symbols, update_watch_prices, pending_symbols
from backend.prices import normalize_frame


class LiveSessions:
    """Owned by a single paper worker. Refresh daily reference data once, poll only while open."""
    def __init__(self, paper):
        self.paper=paper
        self.ready=None
        self.checked=set()
        self.lots={}
        self.previous_closes = {}

    def raw(self,symbols):
        data={}
        with ThreadPoolExecutor(max_workers=3) as pool:
            jobs={pool.submit(self.paper.fetcher,s,'paper',''):s for s in symbols}
            for job in as_completed(jobs):
                try:
                    result=job.result()
                    if result['currency'] != self.paper.research.info['currency']:continue
                    normalize_frame(result['rows'])
                    data[jobs[job]]=result
                except Exception:continue
        return data

    def tick(self,ctx):
        p=self.paper
        snapshot=p.snapshot()
        if snapshot['blocked']:return 'blocked'
        symbols=set(p.research.watch_items())|set(snapshot['positions'])|{o['symbol'] for o in snapshot['orders'] if o['status']=='pending'}
        through = ctx['expected_session']
        if ctx['phase']=='closing':
            due = pending_symbols(snapshot, through)
            if snapshot['last_session']==through and not due:
                update_benchmark(p, {})
                return 'already-complete'
            raw = self.raw(symbols | due)
            update_watch_prices(p, raw, through)
            settled = p.settle(raw, through)
            update_benchmark(p, raw)
            return 'settled' if settled else 'incomplete'
        if ctx['phase']!='intraday' or not snapshot['enabled']:return 'closed'
        key=(ctx['today'],tuple(sorted(symbols)),tuple(sorted(snapshot['positions'])))
        if self.ready!=key:
            raw=self.raw(symbols | pending_symbols(snapshot, through))
            update_watch_prices(p, raw, through)
            if not p.settle(raw,ctx['expected_session']):return 'incomplete'
            self.checked=set()
            self.previous_closes = {}
            for s in symbols.intersection(raw):
                v = raw[s]
                previous=[r for r in v['rows'] if r['date']<=ctx['expected_session']]
                today=next((r for r in v['rows'] if r['date']==ctx['today']),None)
                if len(previous)<30 or previous[-1]['date']!=ctx['expected_session']:continue
                flags = v.get('latest_actions') or {}
                if flags.get('date') != ctx['today']:
                    flags = today
                if flags and (flags.get('split') != 0 or flags.get('dividend') != 0):continue
                if s in snapshot['positions'] and not flags:continue
                if p.market == 'A' and s in snapshot['positions']:
                    self.previous_closes[s] = previous[-1]['close']
                self.checked.add(s)
            self.lots=p.fetcher('','lots','')['lots'] if p.market=='HK' else {s:(200 if s.startswith('688') else 100) for s in symbols}
            if self.checked and set(snapshot['positions'])<=self.checked:self.ready=key
        # Slow reference fetches may cross lunch or the close; live_tick checks the clock anew.
        return live_tick(p,lots=self.lots,checked=self.checked,previous_closes=self.previous_closes)


def live_tick(paper, *, lots, checked, quote_fetch=fetch_quotes, monitor_only=False, previous_closes=None):
    now, market = paper.clock(), paper.market
    ctx = market_context(now,market)
    if ctx['phase'] != 'intraday':
        return 'closed'
    state = paper.snapshot()
    if not state['enabled'] or state['blocked']:
        return 'paused'
    items = paper.research.watch_items()
    symbols = set(items) | set(state['positions'])
    quotes = quote_fetch(sorted(symbols),market,now)
    # A request started before the break or close can return after the session ends.
    if market_context(paper.clock(), market)['phase'] != 'intraday':
        return 'closed'
    day = ctx['today']
    with paper.transaction() as (s,db):
        if not s['enabled'] or s['generation'] != state['generation']:
            return 'paused'
        live = s.setdefault('live',{})
        if live.get('day') != day:
            live.clear();live.update(day=day, attempts=0, baseline={}, last_attempt=None)
        live.update(observed_at=now.isoformat(), fresh=len(quotes), requested=len(symbols))
        # Refuse to update any existing position or trade against stale/missing holdings.
        issues = []
        for symbol in s['positions']:
            if symbol not in checked:
                reason = '等待交易历史或当日分红拆股核验'
            elif symbol not in quotes:
                reason = '等待有效盘中报价'
            elif symbol in (previous_closes or {}) and cents(quotes[symbol]['previous_close']) != cents(previous_closes[symbol]):
                reason = '报价昨收与不复权收盘价不一致'
            else:
                continue
            issues.append(f"{symbol} {reason}")
        if issues:
            s['message'] = '；'.join(issues) + '，本轮暂停交易。'
            return 'missing-holding-data'
        for symbol,p in s['positions'].items():
            p.update(mark_price=quotes[symbol]['price'],mark_date=day)
        for order in s['orders']:
            if order['status']!='pending' or order.get('execution')!='intraday':
                continue
            q=quotes.get(order['symbol'])
            if now >= datetime.fromisoformat(order['expires_at']) or order['eligible_session']!=day:
                order.update(status='expired',result='五分钟内未取得可用的新报价')
            elif (not monitor_only and q and order['symbol'] in checked and
                  datetime.fromisoformat(q['at']) > datetime.fromisoformat(order['created_at'])):
                if abs(q['price']/order['reference']-1) > .03 or q.get('at_limit'):
                    order.update(status='expired',result='报价偏离或触及涨跌停，未成交')
                elif q['volume'] > order.get('reference_volume',0):
                    paper.fill(s,order,{'open':q['price']},day)
                    if order['status']=='filled':
                        order.update(fill_at=q['at'],result='后续新报价加固定滑点模拟成交')
        if monitor_only or not quotes:
            s['message']=f'盘中监测：{len(quotes)} / {len(symbols)} 只有新报价。'
            return 'observed' if quotes else 'no-quotes'
        generation=s['generation']
        eligible={sym:q for sym,q in quotes.items() if sym in checked and sym in lots and lots[sym]>0}
        if not eligible:
            s['message']='暂无通过行情与交易单位校验的股票。';return 'no-tradable'
        changes = {}
        for sym, q in eligible.items():
            if live['baseline']:
                ref = live['baseline'].get(sym, q['price'])
                change = (q['price'] / ref - 1) * 100
            else:
                change = q['change_pct']
            if abs(change) >= 2:
                changes[sym] = round(change, 4)
        trigger = {'kind': 'since_decision' if live['baseline'] else 'since_prior_close',
                   'threshold_pct': 2, 'changes_pct': changes}
        if live['attempts'] >= 3:
            s['message'] = '本日已完成 3 轮决策，继续监测行情。'
            return 'observed'
        if not changes:
            s['message'] = '已检查行情，本轮未达到 2% 变动条件。'
            return 'observed'
        if live['last_attempt'] and (now-datetime.fromisoformat(live['last_attempt'])).total_seconds()<1800:
            s['message'] = '已检查行情，距上次模型调用不足 30 分钟。'
            return 'observed'
        if db.execute("SELECT 1 FROM paper_decisions WHERE session=? AND status='running'", (day,)).fetchone():
            return 'observed'
        if paper.agent is propose and not os.environ.get('DEEPSEEK_API_KEY'):
            s['message']='盘中监测已运行，缺少模型密钥，无法生成交易方案。';return 'missing-model-secret'
        data={}
        # A holding without completed research or a verified lot still needs an
        # explicit review. Its quote is usable for valuation only.
        for sym in sorted(set(eligible) | set(s['positions'])):
            q = quotes[sym]
            saved=paper.store.snapshot(sym,ctx['expected_session']) or {}
            if saved.get('data_date') != ctx['expected_session'] or not saved.get('complete'):
                saved = {}
            special = market == 'A' and ('ST' in q['name'].upper() or sym.startswith('689'))
            tradable = bool(saved and sym in eligible and not special)
            if not tradable and sym not in s['positions']:
                continue
            data[sym]={'symbol':sym,'name':q['name'],'tradable':tradable,'live_price':q['price'],'lot':lots.get(sym,0),
                'prior_close': q.get('previous_close'), 'at_limit': bool(q.get('at_limit')),
                'quote_at':q['at'],'quote_volume':q['volume'],'quote_change_pct':q['change_pct'],'price_source':'腾讯证券 · 盘中报价',
                'research_date':saved.get('data_date'),'prior_day_analysis':saved.get('analysis'),'news':((saved.get('fundamentals') or {}).get('news') or [])[:6]}
        if not any(stock['tradable'] for stock in data.values()):
            s['message']='盘中报价已更新，等待上一交易日的已完成研究资料。';return 'no-research'
        live['last_attempt'] = now.isoformat()
        baseline = {sym: q['price'] for sym, q in eligible.items()}
        affordable = affordable_symbols(s, data, market) - {sym for sym, q in eligible.items() if q.get('at_limit')}
        record={'id':uuid.uuid4().hex,'session':day,'created_at':now.isoformat(),'version':LIVE_VERSION,
                'prompt_version':PROMPT_VERSION,'trigger':trigger,
                'execution':'intraday','trace':[],'evidence':data,'plan':None}
        db.execute('INSERT INTO paper_decisions VALUES(?,?,?,?)',(record['id'],day,'running',encode(record)))
    try:
        current=paper.snapshot()
        paper.request_plan(record, current)
        paper.commit_plan(record,data,generation,live=True,baseline=baseline,affordable=affordable)
        return 'decided'
    except Exception as exc:
        record['error']=f'本轮盘中方案未完成（{type(exc).__name__}），没有生成订单，不占决策次数。'
        with paper.transaction() as (s,db):
            db.execute("UPDATE paper_decisions SET status='error',payload=? WHERE id=? AND status='running'",(encode(record),record['id']))
            s['message']=record['error']
        return 'model-error'
