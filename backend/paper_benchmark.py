"""Close-to-close benchmarks, frozen at the first documented watchlist."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from math import isfinite

from backend.market import calendar, instrument


def capital_factors(state):
    factors = [1.0]
    for event in state.get('contributions', []):
        before = event['equity_before_cents']
        factors.append(factors[-1] * (before / (before + event['amount_cents'])))
    return factors


def advance(book, equity, factors, quotes, index, market):
    """Append only complete sessions. Missing data neither changes weights nor advances the base."""
    previous = book['points'][-1]['date'] if book['points'] else None
    bars = {s: {r['date']: r for r in quotes.get(s, {}).get('rows', [])} for s in book['symbols']}
    for point in equity:
        day = point['date']
        if day < book['since'] or (previous and day <= previous):
            continue
        if previous and day != calendar(market).next_session(previous).date().isoformat():
            return f'{day} 之前的账本日线不连续'
        level = index.get(day)
        if not level or not isfinite(level) or level <= 0:
            return f'{day} 指数收盘价待补'
        rows = {}
        for symbol, series in bars.items():
            row = series.get(day)
            if not row or any(not isinstance(row.get(k), (int, float)) or not isfinite(row[k])
                              for k in ('close', 'dividend', 'split')) or row['close'] <= 0 or row['dividend'] < 0:
                return f'{day} {symbol} 收盘价或公司行动待补'
            if row['split']:
                return f'{day} {symbol} 拆并股待核对'
            rows[symbol] = row
        adjusted = point['value_cents'] * factors[point.get('contribution_count', 0)]
        if not previous:
            book.update(base_agent=adjusted, base_index=level,
                        prices={s: r['close'] for s, r in rows.items()}, dividends=dict.fromkeys(rows, 0.0))
        else:
            for s, r in rows.items():
                book['dividends'][s] += r['dividend']
        equal = sum((r['close'] + book['dividends'][s]) / book['prices'][s] for s, r in rows.items()) / len(rows)
        book['points'].append({'date': day, 'agent': round(100 * adjusted / book['base_agent'], 5),
                               'index': round(100 * level / book['base_index'], 5), 'equal': round(100 * equal, 5)})
        previous = day
    return None


def seed_benchmark(paper, seed):
    symbols = sorted({instrument(s, paper.market)['symbol'] for s in seed['symbols']})
    if not symbols:
        return
    with paper.transaction() as (state, _):
        state.setdefault('benchmark', {'since': seed['since'], 'symbols': symbols, 'points': []})


def update_benchmark(paper, quotes):
    view = paper.snapshot()
    if not view['equity']:
        return
    if 'benchmark' not in view:
        # With no dated list, begin prospectively. Never use today's stocks to explain old results.
        seed_benchmark(paper, {'since': paper.clock().date().isoformat(),
                               'symbols': list(paper.research.watch_items())})
        view = paper.snapshot()
    book = deepcopy(view.get('benchmark'))
    if not book or view['equity'][-1]['date'] < book['since']:
        return
    if book['points'] and book['points'][-1]['date'] >= view['equity'][-1]['date']:
        return
    prices = dict(quotes)
    index = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = {pool.submit(paper.fetcher, '', 'index', ''): None}
        for symbol in set(book['symbols']) - prices.keys():
            jobs[pool.submit(paper.fetcher, symbol, 'comparison', '')] = symbol
        for job in as_completed(jobs):
            symbol = jobs[job]
            try:
                result = job.result()
                if symbol is None:
                    index = result['closes']
                elif result.get('currency') == view['currency']:
                    prices[symbol] = result
            except (ValueError, RuntimeError, OSError, KeyError):
                continue
    book['issue'] = advance(book, view['equity'], capital_factors(view), prices, index, paper.market)
    with paper.transaction() as (state, _):
        if state.get('benchmark') == view['benchmark']:
            state['benchmark'] = book
