import { escape as e, money, pct, direction, time } from './format.js';
import { markets, routeHref } from './markets.js';
import { chart } from './chart.js';

const amount = value => money(value / 100);
const statuses = {pending:'待成交', filled:'已成交', rejected:'未通过检查', expired:'已到期', cancelled:'已取消', complete:'已完成', running:'研究中', error:'未完成', interrupted:'运行中断'};
const sessionStatuses = {
  observed: '已检查行情', decided: '模型已完成本轮判断', 'no-quotes': '本轮无新报价',
  'no-tradable': '等待可交易行情', 'no-research': '等待研究资料', 'model-error': '模型本轮未完成',
  incomplete: '等待完整行情', 'missing-holding-data': '等待持仓行情核验',
};
const blank = (title, body) => `<div class="empty-state"><h3>${title}</h3><p>${body}</p></div>`;
const stockLink = (market, symbol, name, active) => active.has(symbol)
  ? `<a href="${routeHref(market, 'stock', symbol)}">${e(name || symbol)} <small>${e(symbol)} ↗</small></a>`
  : `<span>${e(name || symbol)} <small>${e(symbol)} · 已移出关注列表</small></span>`;

function watchReview(review, market, active) {
  const horizons = ['1', '3', '5'];
  const rows = review.stocks.map(stock => {
    const cells = horizons.map(h => {
      const point = stock.outcomes[h];
      if (point?.status === 'priced') {
        return `<td class="${direction(point.change_pct)}">${pct(point.change_pct)}<small>收盘 ${money(point.close)}</small></td>`;
      }
      const label = point?.status === 'corporate-action' ? '分红或拆股' : point?.status === 'missing' ? '行情待补' : '待收盘核验';
      return `<td>${label}</td>`;
    }).join('');
    return `<tr><td>${stockLink(market,stock.symbol,stock.name,active)}</td><td>${money(stock.reference)}<small>一手 ${e(stock.lot)} 股</small></td>${cells}</tr>`;
  }).join('');
  return `<article class="paper-entry"><div class="paper-entry-meta"><span>${e(review.session)} · ${e(time(review.created_at))}</span><span>${review.stocks.length} 只</span></div><h3>本轮观望</h3><p>${e(review.summary)}</p><div class="paper-table-wrap"><table class="paper-table"><thead><tr><th>股票</th><th>决策参考价</th>${horizons.map(h => `<th>第 ${h} 日<small>${e(review.targets[h])}</small></th>`).join('')}</tr></thead><tbody>${rows}</tbody></table></div><button class="text-button" data-action="paper-evidence" data-value="${e(review.decision_id)}">回看当时依据 ↗</button></article>`;
}

function sessionActivity(account) {
  const live = account.live;
  if (!account.intraday || !live?.observed_at) return '';
  const decisions = account.decisions.filter(d => d.session === live.day && d.status === 'complete');
  const fills = account.orders.filter(o => o.status === 'filled' && o.fill_date === live.day);
  const last = decisions[0];
  return `<p class="paper-chart-note">最近盘中检查 ${e(live.day)} ${e(time(live.observed_at))} · 有效报价 ${e(live.fresh)}/${e(live.requested)} · 当日决策 ${decisions.length}/3 轮 · 模拟成交 ${fills.length} 笔${last ? ` · ${e(time(last.created_at))} ${last.plan?.actions?.length ? '提出交易方案' : '选择观望'}` : ''}</p>`;
}

export function paperView(account, data, tab = 'account') {
  if (!account) return blank('载入模拟账户', '正在读取本地账本。');
  const market = account.market, info = markets[market], p = account.policy;
  const active = new Set(data.stocks.map(s => s.symbol));
  const orders = [...account.orders].reverse(), decisions = account.decisions, reviews = [...account.reviews].reverse();
  const principal = amount(account.contributed_cents ?? account.initial_cents);
  const enabled = account.enabled;
  const cloudSessions = account.cloud && account.intraday;
  const watchHours = market === 'A' ? '09:00–12:00、13:00–15:30' : '09:30–12:00、13:00–16:00';
  const sampledAt = 'cloud_sampled_at' in account ? account.cloud_sampled_at
    : sessionStatuses[account.cloud_status] && account.live?.observed_at;
  const sampleAge = Date.now() - Date.parse(sampledAt);
  const recentSample = !account.cloud_stale && sampleAge >= 0 && sampleAge < 8 * 60000;
  let accountLabel = enabled ? '已启用' : '已暂停';
  if (enabled && cloudSessions) accountLabel = recentSample ? '盯盘中' : '自动盯盘已启用';
  if (account.blocked) accountLabel = '待核对';
  const tabs = [['account','账户'],['decisions','决策日志'],['orders','模拟成交'],['reviews','复盘']];
  let content;
  if (tab === 'decisions') {
    content = decisions.length ? decisions.map(d => `<article class="paper-entry"><div class="paper-entry-meta"><span>${e(d.session)} · ${e(account.intraday && d.status === 'error' ? '未完成 · 不计入有效轮次' : statuses[d.status] || d.status)}</span><span>${e(d.model || '—')} / ${e(d.version)}</span></div><h3>${d.plan?.actions.length ? `${d.plan.actions.length} 项交易提议` : d.plan ? '继续观察' : '本轮记录'}</h3><p>${e(d.plan?.summary || d.error || '正在读取资料；中断的运行不会自动下单。')}</p>${decisionDetails(d)}${(d.plan?.actions || []).map(a => `<div class="paper-thesis"><strong>${a.side === 'buy' ? '买入' : '卖出'} ${e(a.symbol)} · ${a.quantity} 股</strong><p>${e(a.reason)}</p><small>验证条件 · ${e(a.invalidation)}</small></div>`).join('')}<div class="paper-entry-meta"><span>${e(time(d.created_at))} · 读取 ${d.trace?.filter(t => t.tool === 'read_stock').length || 0} 次个股资料</span><button class="text-button" data-action="paper-evidence" data-value="${e(d.id)}">查看原始依据 ↗</button></div></article>`).join('')
      : blank('从第一份判断开始', '启动后，Agent 会读取资料并记录交易或继续观察的理由。没有模型密钥时会明确提示。');
  } else if (tab === 'orders') {
    content = orders.length ? `<div class="paper-table-wrap"><table class="paper-table"><thead><tr><th>股票 / 方向</th><th>数量</th><th>计划日期</th><th>成交价</th><th>费用</th><th>结果</th></tr></thead><tbody>${orders.map(o => `<tr><td>${stockLink(market,o.symbol,o.name,active)}<small>${o.side === 'buy' ? '买入' : '卖出'}</small></td><td>${o.quantity}</td><td>${e(o.eligible_session)}</td><td>${o.fill_price ? money(o.fill_price) : '—'}</td><td>${o.fee_cents != null ? amount(o.fee_cents) : '—'}</td><td><strong>${e(statuses[o.status])}</strong><small>${e(o.result)}</small></td></tr>`).join('')}</tbody></table></div>`
      : blank('还没有订单', account.intraday ? '决策后须等到新的有效报价才能模拟成交。' : '决策会先保存，最早在下一交易日模拟成交。未通过检查的提议也会保留。');
  } else if (tab === 'reviews') {
    const watches = [...(account.watch_reviews || [])].reverse();
    const watchSection = account.intraday ? `<section><h2>观望股票后续表现</h2><p class="paper-intro">按每轮已查阅、可买一手且未提议交易的股票，比较第 1、3、5 个交易日收盘与当时参考价的涨跌。价格变化未扣交易成本。</p>${watches.length ? watches.map(w => watchReview(w, market, active)).join('') : blank('暂无符合条件的观望记录', '完成决策后，符合条件的股票会出现在这里。')}</section><h2>交易与决策复盘</h2>` : '';
    content = `${watchSection}<p class="paper-intro">每笔卖出与每轮决策后的第五个交易日留下复盘。先记录事实，再验证原因；待验证建议不会直接改动策略。</p>${reviews.length ? reviews.map(r => `<article class="paper-entry"><div class="paper-entry-meta"><span>${e(r.date)} · ${e(r.status)}</span><span>${e(r.symbol || '')}</span></div><h3>${e(r.title)}</h3><p>${e(r.body)}</p><div class="paper-thesis"><small>下一步验证</small><p>${e(r.suggestion)}</p></div><button class="text-button" data-action="paper-evidence" data-value="${e(r.decision_id)}">回看当时依据 ↗</button></article>`).join('') : blank('让判断留下可比较的记录', '产生交易或积累五个交易日后，这里会出现复盘。亏损本身不会被当成错误原因。')}`;
  } else {
    const positions = Object.entries(account.positions);
    content = `<div class="paper-account-grid"><section class="panel"><div class="panel-heading"><h2>资产轨迹</h2><span class="subtle">${e(info.currency)} · ${e(account.last_session || '尚未开始')}</span></div>${account.equity.length > 1 ? chart(account.equity.map(x => ({date:x.date,close:x.value_cents/100})), {label:'模拟账户总资产'}) : blank(principal, '累计投入 · 满两个结算日后显示资产曲线')}<div class="paper-chart-note">总资产含追加本金。收益率与回撤已剔除入金影响。最大回撤 ${money(account.max_drawdown_pct)}%。估值以最新成功记账日为准。</div></section><aside class="paper-rules"><div class="eyebrow">实验约定 / ${e(p.prompt_version || p.version || 'V1')}</div><h2>先把每一步记清楚</h2><dl><div><dt>累计投入</dt><dd>${principal} ${e(info.currency)}</dd></div><div><dt>单只 / 总仓位</dt><dd>20% / 80%</dd></div><div><dt>最多持仓</dt><dd>5 只 · 仅做多</dd></div><div><dt>每边模拟费用</dt><dd>${p.fee_bps / 100}% · 最低 ${p.min_fee}</dd></div><div><dt>每边滑点</dt><dd>${p.slippage_bps / 100}%</dd></div><div><dt>开盘偏离保护</dt><dd>超过 3% 取消</dd></div></dl><p>${e(p.execution)}</p><small>${e(p.limitations)}</small><p>${account.cloud ? (account.intraday ? '交易时段由 GitHub 采样，约每分钟一次。' : '收盘任务由 GitHub 执行。') : '自动运行依赖本机服务保持开启。'}两个账户分别记账、分别启动。</p></aside></div>${comparison(account)}<section class="panel"><div class="panel-heading"><h2>当前持仓 <span class="count-label">${positions.length}</span></h2><span class="subtle">持仓 ${money(account.exposure_pct)}%</span></div>${positions.length ? `<div class="paper-table-wrap"><table class="paper-table"><thead><tr><th>股票</th><th>持股数</th><th>含费用均价</th><th>参考市值</th><th>浮动盈亏</th></tr></thead><tbody>${positions.map(([s,v]) => `<tr><td>${stockLink(market,s,v.name,active)}<small>估值 ${e(v.mark_date)}</small></td><td>${v.quantity}</td><td>${money(v.cost_cents / v.quantity / 100)}</td><td>${amount(v.value_cents)}</td><td class="${direction(v.value_cents-v.cost_cents)}">${amount(v.value_cents-v.cost_cents)}</td></tr>`).join('')}</tbody></table></div>` : blank('目前为空仓', 'Agent 可以选择等待。资金不会为了展示效果而自动买入。')}</section>`;
  }
  return `<div class="page-heading"><div><div class="eyebrow">PAPER ACCOUNT <span>·</span> ${account.intraday ? '盘中模拟 ·' : ''} ${e(info.name)} / ${e(info.currency)}</div><h1>模拟交易</h1></div><div class="heading-actions"><span class="paper-state ${enabled ? 'active' : ''}">${accountLabel}</span><button class="button" data-action="paper-run" ${account.running || account.blocked ? 'disabled' : ''}>${account.running ? '处理中…' : enabled ? '执行一轮' : '更新账本'}</button><button class="button primary" data-action="paper-control" data-value="${enabled ? 'pause' : 'start'}" ${account.blocked ? 'disabled' : ''}>${enabled ? '暂停模拟' : '启动模拟'}</button></div></div><p class="paper-intro">一份独立的 ${e(info.currency_label)} 虚拟账本。从现有研究出发，记录判断、执行与结果。</p>${sessionActivity(account)}${dividendHistory(account)}<div class="update-banner ${account.blocked ? 'warning' : ''}" role="status">${account.running ? '<span class="spinner small"></span>' : ''}<span>${account.cloud ? `GitHub 云端 · ${e(account.cloud_updated_at)} · ${e(sessionStatuses[account.cloud_status] || account.cloud_status || '')}${account.cloud_stale ? ' · 离线缓存' : ''} · ` : ''}${e(account.message)}</span></div>${account.cloud ? `<p class="paper-chart-note">${cloudSessions ? `交易日 ${watchHours} · ` : ''}云端关注 ${account.cloud_watch_count} 只。修改本机自选后，<button class="text-button" data-action="paper-sync">同步关注列表</button>。<a href="${e(account.cloud_actions)}" target="_blank" rel="noopener">查看云端任务 ↗</a></p>` : ''}<section class="metric-grid paper-metrics" aria-label="模拟账户资产"><div class="metric-card featured"><div class="metric-label">总资产 · ${e(info.currency)}</div><div class="metric-value">${amount(account.equity_cents)}</div><div class="metric-note">累计投入 ${principal}</div></div><div class="metric-card"><div class="metric-label">可用虚拟现金</div><div class="metric-value">${amount(account.cash_cents)}</div><div class="metric-note">待成交买单将在执行时再次检查余额</div></div><div class="metric-card"><div class="metric-label">累计收益</div><div class="metric-value ${direction(account.pnl_cents)}">${pct(account.return_pct)}</div><div class="metric-note">${amount(account.pnl_cents)} ${e(info.currency)}</div></div></section><div class="paper-tabs" aria-label="模拟账户视图">${tabs.map(([id,label]) => `<button class="filter ${tab === id ? 'selected' : ''}" data-action="paper-tab" data-value="${id}" aria-pressed="${tab === id}">${label}</button>`).join('')}</div>${content}<dialog id="paper-evidence-dialog" class="paper-evidence-dialog" aria-labelledby="paper-evidence-title"></dialog>`;
}

export function evidenceView(record) {
  return `<div class="panel-heading"><h2 id="paper-evidence-title">当时的判断依据</h2><button class="button" data-action="paper-close">关闭</button></div><p>${e(record.created_at)} · ${e(record.model || '—')} · ${e(record.version)}</p><p>${e(record.plan?.summary || record.error || '运行记录')}</p><p class="subtle">这里保存的是当时读取的数据，不会用后来的新闻覆盖。查询详情包含行情来源、交易单位、研究日期和新闻。</p><pre>${e(JSON.stringify({prompt:record.prompt_version,trigger:record.trigger,usage:record.usage,plan:record.plan,context:record.context,queries:record.trace,evidence:record.evidence},null,2))}</pre>`;
}

function dividendHistory(account) {
  const waiting = Object.entries(account.pending_actions || {});
  const booked = Object.values(account.corporate_actions || {});
  if (!waiting.length && !booked.length) return '';
  const rows = waiting.map(([key, entry]) => {
    const confirm = entry.kind === 'cash_dividend' && entry.amount_cents > 0;
    const label = confirm
      ? `${entry.quantity} 股 × ${e(entry.per_share)} · 税前 ${amount(entry.amount_cents)} ${e(entry.currency)}`
      : '拆并股或金额异常，需人工核对';
    return `<p>${e(entry.ex_date)} · ${e(entry.symbol)}　${label}
      ${confirm ? `<button class="text-button" data-action="paper-dividend" data-value="${e(key)}">核对并确认分红</button>` : ''}</p>`;
  });
  for (const entry of booked.reverse()) {
    rows.push(`<p>${e(entry.ex_date)} · ${e(entry.symbol)}　税前现金分红 +${amount(entry.amount_cents)} ${e(entry.currency)} · 已入账</p>`);
  }
  return `<div class="paper-chart-note">${rows.join('')}</div>`;
}

function decisionDetails(d) {
  const usage = d.usage;
  const checks = d.plan?.position_checks || [];
  const changes = Object.entries(d.trigger?.changes_pct || {}).map(([s, v]) => `${e(s)} ${pct(v)}`);
  const source = d.trigger?.kind === 'since_decision' ? '较上轮' : '较昨收';
  const trigger = changes.length ? source + ' ' + changes.join('、') : '收盘研究';
  const tokens = usage?.total_tokens == null ? '用量未返回' : `${usage.total_tokens} tokens${usage.incomplete ? '（部分）' : ''}`;
  return `${usage ? `<div class="paper-chart-note">${e(d.prompt_version)} · ${usage.calls.length} 次请求 · ${e(tokens)} · ${(usage.elapsed_ms / 1000).toFixed(1)} 秒<br>${trigger}</div>` : ''}
    ${checks.length ? `<details class="position-review"><summary>持仓复核 · ${checks.length} 只</summary>
      ${checks.map(c => `<p><strong>${e(c.symbol)} · ${c.invalidation_triggered ? '已触发失效条件' : '未触发'}</strong>　${e(c.note)}
      ${c.override_reason ? `<br>调整依据　${e(c.override_reason)}` : ''}</p>`).join('')}</details>` : ''}`;
}

function comparison(account) {
  const book = account.benchmark;
  if (!book) return '';
  const points = book.points || [];
  const series = [['agent', '模拟仓'], ['index', account.market === 'A' ? '沪深 300' : '恒生指数'], ['equal', '自选等权']];
  const heading = '<h2>同期净值对照</h2>';
  const history = '<p class="paper-chart-note">曲线按账户连续计算。若期间升级过策略，旧版决策和持仓也计入收益。</p>';
  const issue = book.issue ? `<p class="paper-chart-note">${e(book.issue)}，对照曲线等待补齐。</p>` : '';
  if (points.length < 2) return `<section class="panel">${heading}${issue || '<p class="paper-chart-note">等待第二个共同结算日。</p>'}</section>`;
  const last = points.at(-1);
  const values = points.flatMap(p => series.map(([key]) => p[key]));
  const low = Math.min(...values), high = Math.max(...values);
  const span = Math.max(high - low, 0.1);
  const y = v => (203 - (v - low) / span * 184).toFixed(2);
  const x = i => (12 + i / (points.length - 1) * 680).toFixed(2);
  const grid = Array.from({length:5}, (_, i) => {
    const val = low + span * i / 4;
    return `<line class="chart-grid" x1="12" x2="696" y1="${y(val)}" y2="${y(val)}"/><text class="chart-label" x="705" y="${Number(y(val)) + 4}">${money(val)}</text>`;
  }).join('');
  const lines = series.map(([key]) => {
    const path = points.map((p, i) => `${i ? 'L' : 'M'}${x(i)} ${y(p[key])}`).join(' ');
    return `<path class="chart-line comparison-${key}" d="${path}"/>`;
  }).join('');
  const legend = series.map(([key, name]) => `<span class="comparison-${key}">${name}　<strong>${pct(last[key] - 100)}</strong></span>`).join('');
  return `<section class="panel comparison"><div class="panel-heading">${heading}<span class="subtle">共同起点 100 · 收盘</span></div>
    <div class="comparison-legend">${legend}</div>
    <svg viewBox="0 0 765 220" role="img" aria-label="模拟仓、市场指数和期初自选等权组合的同期净值">${grid}${lines}</svg>
    <div class="chart-dates"><span>${e(points[0].date)}</span><span>${e(last.date)}</span></div>${issue}${history}
    <p class="paper-chart-note">模拟仓已扣模拟费用与滑点，并剔除追加资金影响。市场使用价格指数。自选组合按起点的 ${book.symbols.length} 只股票等额买入，支持小数股，固定持有，税前现金分红留存，不计交易费用。后续自选变动不追溯。</p></section>`;
}
