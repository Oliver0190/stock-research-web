import test from 'node:test';
import assert from 'node:assert/strict';
import { escape, markdown, safeUrl } from '../frontend/format.js';
import { chart } from '../frontend/chart.js';
import { overview, detail } from '../frontend/views.js';
import { indicatorPlot, indicatorPanels } from '../frontend/indicators.js';
import { parseRoute, draftKey } from '../frontend/markets.js';
import { api } from '../frontend/api.js';
import { newsPanel } from '../frontend/news.js';
import { watchlistRows } from '../frontend/watchlist.js';
import { paperView, evidenceView } from '../frontend/paper.js';

test('paper account routing and requests retain the selected market', async () => {
  assert.deepEqual(parseRoute('#A/paper'), {market:'A',route:'paper',symbol:null});
  assert.deepEqual(parseRoute('#HK/paper'), {market:'HK',route:'paper',symbol:null});
  const saved = globalThis.fetch, urls = [];
  globalThis.fetch = async url => {urls.push(url); return {ok:true,json:async()=>({})};};
  try {
    await api.paper('A'); await api.paperControl(false,'A'); await api.paperRun('A'); await api.paperDecision('test','A');
    assert.equal(urls.length,4);
    assert.ok(urls.every(url=>url.endsWith('market=A')));
  } finally {globalThis.fetch=saved;}
});

test('paper account shows independent cash and escapes model/evidence content', () => {
  const account = {market:'A',currency:'CNY',enabled:false,equity_cents:10000000,cash_cents:10000000,
    pnl_cents:0,return_pct:0,exposure_pct:0,max_drawdown_pct:0,positions:{},orders:[],reviews:[],decisions:[],equity:[],
    message:'<img src=x onerror=alert(1)>',policy:{fee_bps:10,min_fee:5,slippage_bps:5,execution:'下一日',limitations:'模拟'}};
  const html=paperView(account,{stocks:[]});
  assert.ok(html.includes('CNY'));
  assert.ok(html.includes('启动模拟'));
  assert.ok(!html.includes('<img'));
  assert.ok(!html.includes('NaN'));
  assert.ok(paperView(account,{stocks:[]},'reviews').includes('还') || paperView(account,{stocks:[]},'reviews').includes('五个交易日'));
  const evidence=evidenceView({created_at:'2026-11-02',plan:{summary:'<script>alert(1)</script>'},evidence:{note:'<img>'}});
  assert.ok(!evidence.includes('<script>'));
  assert.ok(evidence.includes('&lt;script&gt;'));
});

test('v2 account renders aligned comparisons, confirmation and per-position checks', () => {
  const account = {market:'A',currency:'CNY',enabled:false,blocked:true,intraday:true,initial_cents:10000000,
    equity_cents:10000000,cash_cents:10000000,pnl_cents:0,return_pct:0,exposure_pct:0,max_drawdown_pct:0,
    positions:{},orders:[],reviews:[],equity:[],policy:{fee_bps:10,min_fee:5,slippage_bps:5,prompt_version:'agent-v2.0'},
    pending_actions:{example:{symbol:'002222',quantity:100,kind:'cash_dividend',per_share:0.1,amount_cents:1000}},
    benchmark:{symbols:['002222'],points:[{date:'2026-12-16',agent:100,index:100,equal:100},
      {date:'2026-12-17',agent:100,index:101,equal:99}]},
    decisions:[{version:'paper-live-v2',prompt_version:'agent-v2.0',usage:{total_tokens:30,elapsed_ms:550,calls:[{},{}]},
      plan:{actions:[],position_checks:[{symbol:'002222',invalidation_triggered:true,note:'<script>',override_reason:'<img>'}]},
      trace:[{tool:'submit_plan'}]},{version:'paper-live-v1',plan:{summary:'观察',actions:[]}}]};
  const html = paperView(account,{stocks:[]});
  assert.equal(html.match(/class="chart-line comparison-/g)?.length,3);
  assert.match(html,/沪深 300/);
  assert.match(html,/实验约定 \/ agent-v2.0/);
  assert.match(html,/旧版决策和持仓也计入收益/);
  assert.match(html,/核对并确认分红/);
  assert.doesNotMatch(html,/NaN/);
  const log = paperView(account,{stocks:[]},'decisions');
  assert.match(log,/agent-v2.0 · 2 次请求 · 30 tokens/);
  assert.match(log,/已触发失效条件/);
  assert.match(log,/读取 0 次/);
  assert.doesNotMatch(log,/<script>|<img>/);
});

test('remote content stays text; active URLs are rejected', () => {
  assert.equal(escape('<script>alert(1)</script>'), '&lt;script&gt;alert(1)&lt;/script&gt;');
  assert.equal(safeUrl('javascript:alert(1)'), null);
  assert.equal(safeUrl('data:text/html,hello'), null);
  assert.equal(markdown('**标题**\n<img src=x onerror=alert(1)>'), '<strong>标题</strong><br>&lt;img src=x onerror=alert(1)&gt;');
});
test('flat prices and missing chart data remain valid', () => {
  assert.ok(!chart([{date:'2026-01-01',close:5},{date:'2026-01-02',close:5}]).includes('NaN'));
  assert.ok(chart([]).includes('暂无走势数据'));
});
test('empty initial workspace and empty stock file render without demo values', () => {
  const stock = {symbol:'00700',name:'测试股票',snapshot:null,profile:{note:''},reports:[],unread:0};
  const data = {stocks:[stock],reports:[],dates:[],market:{today:'2026-09-10',expected_session:'2026-09-09',label:'盘中'},selected_date:'2026-09-10',update:{running:false}};
  const state = {route:'overview',day:'',search:'',filter:'all',drafts:{},range:30,kind:'all',openReports:new Set(),closedReports:new Set()};
  assert.ok(overview(data,state).includes('等待首次更新'));
  assert.ok(detail(data,stock,state).includes('暂无研究记录'));
});

test('MACD bars start at zero and extend in the correct direction', () => {
  const html = indicatorPlot([{date:'2026-09-09',dif:1,dea:0,macd_bar:2}, {date:'2026-09-10',dif:-1,dea:0,macd_bar:-2}], 'macd');
  const zero = Number(/indicator-guide zero[^>]*y1="([^"]+)"/.exec(html)[1]);
  const up = /indicator-bar up[^>]*y="([^"]+)"[^>]*height="([^"]+)"/.exec(html);
  const down = /indicator-bar down[^>]*y="([^"]+)"[^>]*height="([^"]+)"/.exec(html);
  assert.ok(Number(up[1]) < zero);
  assert.ok(Math.abs(Number(up[1]) + Number(up[2]) - zero) < .000001);
  assert.equal(Number(down[1]), zero);
  assert.ok(Number(down[2]) > 0);
});

test('KDJ scale contains values outside 0–100 without clipping', () => {
  const html = indicatorPlot([{date:'2026-09-09',k:90,d:50,j:170}, {date:'2026-09-10',k:0,d:60,j:-120}], 'kdj');
  assert.ok(html.includes('J 170.000'));
  assert.ok(html.includes('J -120.000'));
  const path = /indicator-line series-3" d="([^"]+)"/.exec(html)[1];
  const ys = [...path.matchAll(/[ML][\d.]+,([\d.]+)/g)].map(m => Number(m[1]));
  assert.equal(ys.length, 2);
  assert.ok(ys.every(y => y >= 16 && y <= 160));
  assert.ok(ys[0] < ys[1]);
});

test('indicator ranges keep the last reading and missing archives stay explicit', () => {
  const series = Array.from({length:120}, (_,i) => ({date:`day-${i}`,dif:i,dea:i-1,macd_bar:2,k:60,d:50,j:80}));
  const snapshot = {data_date:'2026-09-10',source:'Test',complete:true,indicator_chart:{series,macd:{summary:'<img src=x>',detail:'当前状态'},kdj:{summary:'K 高于 D',detail:'当前状态'}}};
  for (const range of [30,60,120]) {
    const html = indicatorPanels(snapshot, range);
    assert.ok(html.includes(`day-${120-range}`));
    assert.ok(html.includes('119.000'));
    assert.ok(html.includes('&lt;img src=x&gt;'));
    assert.ok(!/NaN|undefined/.test(html));
  }
  assert.ok(indicatorPanels({data_date:'2026-09-09'},60).includes('这份存档尚未保存指标序列'));
  assert.ok(indicatorPanels(null,60).includes('等待首次行情更新'));
});

test('market routes preserve old links and reject mismatched code lengths', () => {
  assert.deepEqual(parseRoute('#stock/00700'), {market:'HK',route:'stock',symbol:'00700'});
  assert.deepEqual(parseRoute('#A/stock/002594'), {market:'A',route:'stock',symbol:'002594'});
  assert.deepEqual(parseRoute('#A/stock/00700'), {market:'A',route:'overview',symbol:null});
  assert.deepEqual(parseRoute('#HK/attention','A'), {market:'HK',route:'attention',symbol:null});
  assert.deepEqual(parseRoute('#overview','A'), {market:'A',route:'overview',symbol:null});
  assert.notEqual(draftKey('HK','002594'),draftKey('A','002594'));
});

test('A-share views use yuan, mainland tickers, scoped links and the correct note', () => {
  const stock = {market:'A',symbol:'002594',display_symbol:'002594.SZ',name:'比亚迪',snapshot:null,profile:{note:''},reports:[],unread:0};
  const data = {stocks:[stock],reports:[],dates:[],market:{id:'A',today:'2026-09-10',expected_session:'2026-09-10',label:'已收盘'},selected_date:'2026-09-10',update:{running:false}};
  const state = {market:'A',route:'overview',day:'',search:'',filter:'all',drafts:{'A:002594':'A 股观察','HK:002594':'不应出现的港股笔记'},range:60,kind:'all',openReports:new Set(),closedReports:new Set()};
  const home=overview(data,state), profile=detail(data,stock,state);
  assert.ok(home.includes('人民币 CNY'));
  assert.ok(home.includes('#A/stock/002594'));
  assert.ok(profile.includes('002594.SZ'));
  assert.ok(profile.includes('A 股观察'));
  assert.ok(!profile.includes('不应出现的港股笔记'));
  assert.ok(!home.includes('HKD') && !profile.includes('HKD'));
});

test('every A-share API request carries its market, with HK as the legacy default', async () => {
  const original=globalThis.fetch, calls=[];
  globalThis.fetch=async (url, options) => { calls.push({url,options}); return {ok:true,json:async()=>({})}; };
  try {
    await api.overview('2026-09-09','A');
    await api.stock('002594','','A');
    await api.refresh('002594','A');
    await api.note('002594','观察','A');
    await api.read('002594','2026-09-10T18:00:00+08:00',['test'],'A');
    await api.watchlist('A');
    await api.addStock('000001','A');
    await api.removeStock('000001','A');
    assert.ok(calls.every(call=>call.url.includes('market=A')));
    assert.ok(calls[0].url.includes('day=2026-09-09'));
    assert.equal(JSON.parse(calls[3].options.body).note,'观察');
    await api.overview('');
    assert.ok(calls.at(-1).url.includes('market=HK'));
  } finally { globalThis.fetch=original; }
});

test('news filters prefer important items and keep routine buybacks accessible', () => {
  const fund={news:[{title:'腾讯财报增长',category:'earnings',importance:'important',category_label:'财报业绩',url:'https://example.com/report'},
    {title:'腾讯连续回购',category:'buyback',importance:'normal',category_label:'日常回购',related_count:8},
    {title:'<script>unsafe</script>',category:'operations',importance:'important',url:'javascript:alert(1)'}]};
  assert.ok(newsPanel(fund).includes('腾讯财报增长'));
  assert.ok(!newsPanel(fund).includes('腾讯连续回购'));
  assert.ok(newsPanel(fund,'all').includes('已合并 8 条'));
  assert.ok(!newsPanel(fund,'earnings').includes('unsafe'));
  assert.ok(newsPanel(fund).includes('&lt;script&gt;'));
  assert.ok(!newsPanel(fund).includes('href="javascript:'));
  assert.ok(newsPanel({news:[fund.news[1]]}).includes('暂无匹配的重要新闻'));
});

test('watchlist manager handles empty lists, escaped names and explicit removal', () => {
  assert.ok(watchlistRows([],'A').includes('输入代码添加'));
  const rows=[{symbol:'000001',name:'<平安银行>'}];
  const normal=watchlistRows(rows,'A'), confirming=watchlistRows(rows,'A','000001');
  assert.ok(normal.includes('&lt;平安银行&gt;'));
  assert.ok(normal.includes('000001.SZ'));
  assert.ok(!normal.includes('确认移除'));
  assert.ok(confirming.includes('历史记录保留'));
  assert.ok(confirming.includes('确认移除'));
});
