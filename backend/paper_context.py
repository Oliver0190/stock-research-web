"""Only these explicitly projected fields may cross the model boundary."""
from copy import deepcopy
from datetime import date
from decimal import Decimal

from backend.paper_risk import (cents, position_value, reference_price, reserve_buy,
                                sellable_quantity, validate_order)


def without_ledger_units(value):
    if isinstance(value, dict):
        return {k: without_ledger_units(v) for k, v in value.items() if not k.endswith('_cents')}
    if isinstance(value, (list, tuple)):
        return [without_ledger_units(x) for x in value]
    return value


def percent(value, total):
    return round(value * 100 / total, 2) if total else None


def max_buy_qty(state, evidence, symbol, day, live):
    stock = evidence[symbol]
    lot, price = stock['lot'], reference_price(stock)
    if not stock.get('tradable') or not price or lot <= 0:
        return 0
    step = 1 if state['market'] == 'A' and symbol.startswith('688') else lot
    low = 0
    high = min(10_000_000, int(state['cash_cents'] / 100 / price) + 1) // step
    while low < high:
        mid = (low + high + 1) // 2
        action = {'side': 'buy', 'symbol': symbol, 'quantity': max(lot, mid * step)}
        if validate_order(action, state, evidence, state['market'], day, live):
            high = mid - 1
        else:
            low = mid
    return low * step if low * step >= lot else 0


def build_agent_context(state, evidence, record):
    market, day = state['market'], record['session']
    live = record.get('execution') == 'intraday'
    holding = sum(position_value(p) for p in state['positions'].values())
    equity = state['cash_cents'] + holding
    stocks, details, positions = [], {}, {}
    for symbol, stock in sorted(evidence.items()):
        price, lot = reference_price(stock), stock['lot']
        maximum = max_buy_qty(state, evidence, symbol, day, live)
        cost = cents(Decimal(str(price)) * lot) if price and lot else None
        summary = {'symbol': symbol, 'name': stock['name'], 'lot': lot, 'max_buy_qty': maximum,
                   'quantity_step': 1 if market == 'A' and symbol.startswith('688') else lot,
                   'tradable': stock['tradable'] and not stock.get('at_limit', False),
                   'one_lot_cost': cost / 100 if cost else None, 'can_buy_one_lot': maximum >= lot > 0,
                   'one_lot_pct_of_equity': percent(cost, equity) if cost else None}
        if live:
            summary.update(live_price=price, prior_close=stock.get('prior_close'),
                           quote_at=stock['quote_at'], quote_change_pct=round(stock['quote_change_pct'], 2))
        else:
            summary.update(close_price=price, availability=stock.get('availability'))
        stocks.append(summary)
        detail = {**summary, 'price_source': stock.get('price_source'), 'news': stock.get('news', [])}
        if live:
            detail.update(prior_day_analysis=stock.get('prior_day_analysis'), research_date=stock['research_date'])
        else:
            detail.update(close_analysis=stock.get('analysis'), research_date=day,
                          changes=stock.get('changes'), financials=stock.get('financials'))
        details[symbol] = detail
    for symbol, p in state['positions'].items():
        value, cost = position_value(p), p['cost_cents']
        stock = details.get(symbol)
        tradable = stock and stock['tradable']
        available = sellable_quantity(p, day, market) if live else p['quantity']
        if not tradable or (live and any(o['symbol'] == symbol and o['status'] == 'pending' for o in state['orders'])):
            available = 0
        lot = stock['lot'] if stock else 0
        if available and lot:
            if market == 'A' and symbol.startswith('688'):
                available = available if available >= 200 else 0
            else:
                available = available // lot * lot
        positions[symbol] = {
            'name': p['name'], 'quantity': p['quantity'], 'lot': lot, 'sellable_qty': available,
            'holding_days': (date.fromisoformat(day) - date.fromisoformat(p['opened_on'])).days,
            'market_value': value / 100, 'position_pct': percent(value, equity),
            'cost': cost / 100, 'unrealized_pnl': (value - cost) / 100,
            'unrealized_pnl_pct': percent(value - cost, cost),
            'entry_conditions': p.get('entry_conditions', []), 'last_check': p.get('last_check'),
            'snapshot': stock, 'mark_price': p['mark_price'], 'mark_date': p['mark_date'],
        }
    context = {'market': market, 'currency': state['currency'], 'session': day, 'cutoff': record['created_at'],
               'execution': record.get('execution', 'daily'), 'cash': state['cash_cents'] / 100,
               'equity': equity / 100, 'exposure_pct': percent(holding, equity), 'positions': positions,
               'policy': state['policy'], 'trigger': record['trigger'], 'stocks': stocks,
               'recent_reviews': [{k: r.get(k) for k in ('date', 'symbol', 'title', 'body')}
                                  for r in state['reviews'][-5:]]}
    return without_ledger_units(context), without_ledger_units(details)


def plan_error(plan, state, evidence, record):
    """Use identical reservations at submission and commit; fills still check fresh prices."""
    shadow = {'cash_cents': state['cash_cents'], 'positions': deepcopy(state['positions']), 'orders': state['orders']}
    for action in plan['actions']:
        symbol = action['symbol']
        live = record.get('execution') == 'intraday'
        error = validate_order(action, shadow, evidence, state['market'], record['session'], live)
        if error:
            return f'{symbol} {error}，请对照交易单位、最大可买量和可卖量修正。'
        reserve_buy(shadow, action, evidence, state['market'])
    return None
