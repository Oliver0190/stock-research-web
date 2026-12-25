"""Corporate actions are verified against the closing book before trading resumes."""
from decimal import Decimal, ROUND_HALF_UP


def pending_actions(state, lookup, day):
    actions = {}
    for symbol, position in state['positions'].items():
        row = lookup[symbol][day]
        dividend, split = row.get('dividend', 0), row.get('split', 0)
        if not dividend and not split:
            continue
        kind = 'split' if split else 'cash_dividend'
        key = f'{symbol}:{day}:{kind}'
        quantity = position['quantity']
        amount = Decimal(str(dividend)) * quantity * 100
        actions[key] = {
            'symbol': symbol, 'ex_date': day, 'kind': kind, 'quantity': quantity,
            'currency': state['currency'], 'per_share': dividend, 'split': split,
            'amount_cents': int(amount.quantize(Decimal('1'), rounding=ROUND_HALF_UP)),
        }
    return actions


def reconcile_actions(state, lookup, day, confirmations):
    actions = pending_actions(state, lookup, day)
    if state['blocked']:
        # A disappearing event or a different date must never unlock a frozen book.
        previous = state.get('pending_actions')
        if not actions or (previous and actions != previous):
            state['message'] = f'{day} 公司行动与待核对记录不符，继续暂停。'
            return False
    if not actions:
        return True
    unconfirmed = [k for k, action in actions.items()
                   if action['kind'] != 'cash_dividend' or action['amount_cents'] <= 0
                   or confirmations.get(k) != action]
    if unconfirmed:
        state.update(blocked=True, enabled=False, pending_actions=actions,
                     message=f'{day} 持仓发生公司行动，等待核对后恢复。')
        for order in state['orders']:
            if order['status'] == 'pending':
                order.update(status='cancelled', result='公司行动待核对')
        return False
    ledger = state.setdefault('corporate_actions', {})
    for key, action in actions.items():
        if key in ledger:
            if ledger[key] != action:
                raise ValueError('Conflicting dividend record')
            continue
        ledger[key] = action
        state['cash_cents'] += action['amount_cents']
    state.pop('pending_actions', None)
    state['blocked'] = False
    return True


def confirmation(view, key, amount_cents):
    event = view.get('pending_actions', {}).get(key)
    if (not view['blocked'] or not event or event['kind'] != 'cash_dividend'
            or event['amount_cents'] != amount_cents or amount_cents <= 0):
        raise ValueError('待确认分红已变化，请刷新后核对。')
    return event
