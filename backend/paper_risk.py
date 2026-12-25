"""Shared paper-ledger arithmetic, order restrictions and reservation checks."""
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

VERSION = "paper-v2"
LIVE_VERSION = "paper-live-v2"


def cents(value):
    return int((Decimal(str(value)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def position_value(position):
    return cents(Decimal(str(position["mark_price"])) * position["quantity"])


def reference_price(stock):
    return stock.get("live_price", stock.get("raw_close"))


def contributions_through(state, cutoff=None):
    return [entry for entry in state.get('contributions', [])
            if cutoff is None or datetime.fromisoformat(entry['at']) <= cutoff]


def contributed_cents(state, cutoff=None):
    return state['initial_cents'] + sum(entry['amount_cents'] for entry in contributions_through(state, cutoff))


def fee(notional, market):
    return max(500, int((Decimal(notional) * (Decimal(".002") if market == "HK" else Decimal(".001")))
                       .quantize(Decimal("1"), rounding=ROUND_HALF_UP)))


def policy(market):
    return {"version": VERSION, "max_position_pct": 20, "max_exposure_pct": 80, "max_positions": 5,
            "fee_bps": 20 if market == "HK" else 10, "min_fee": 5,
            "slippage_bps": 10 if market == "HK" else 5, "max_open_gap_pct": 3,
            "execution": "下一交易日开盘价加滑点；收盘日线到齐后记账。订单只在该日有效。",
            "limitations": "费用为每边综合模拟成本。模拟现金红利按税前计入，未扣差异化红利税。分红需确认，拆并股暂停待核对。"}


def quantity_ok(symbol, quantity, lot, market):
    if market == "A" and symbol.startswith("688"):
        return quantity >= 200
    return lot > 0 and quantity % lot == 0


def sellable_quantity(position, day, market):
    if market != 'A':
        return position['quantity']
    if position.get('opened_on') == day:
        return 0
    locked = position.get('locked_quantity', 0) if position.get('locked_on') == day else 0
    return position['quantity'] - locked


def validate_action(action, account, available, market):
    symbol, qty = action["symbol"], action["quantity"]
    data = available.get(symbol)
    if not data or not data.get("tradable") or data.get("at_limit"):
        return "资料或交易单位未核验，不能交易"
    if qty <= 0 or not quantity_ok(symbol, qty, data["lot"], market):
        return "数量不符合该股票的交易单位"
    position = account["positions"].get(symbol)
    if action["side"] == "sell":
        if not position or position["quantity"] < qty:
            return "可卖持仓不足，禁止做空"
        return None
    value = cents(Decimal(str(reference_price(data))) * qty)
    holding = sum(position_value(p) for p in account["positions"].values())
    equity = account["cash_cents"] + holding
    current = position_value(position) if position else 0
    after_fees = equity - fee(value, market)
    if current + value > after_fees * .20:
        return "超过单只股票 20% 仓位上限"
    if holding + value > after_fees * .80:
        return "超过总仓位 80% 上限"
    if not position and len(account["positions"]) >= 5:
        return "持仓已达到 5 只上限"
    if value + fee(value, market) > account["cash_cents"]:
        return "可用虚拟现金不足"
    return None


def validate_order(action, state, evidence, market, day, live):
    error = validate_action(action, state, evidence, market)
    if error or not live:
        return error
    symbol = action['symbol']
    if any(o['status'] == 'pending' and o['symbol'] == symbol for o in state['orders']):
        return '该股票已有待成交订单'
    if action['side'] == 'sell' and action['quantity'] > sellable_quantity(state['positions'][symbol], day, market):
        return '当日可卖数量不足'
    return None


def reserve_buy(shadow, action, evidence, market):
    if action['side'] != 'buy':
        return  # A proposed sale cannot fund another order in this batch.
    symbol, quantity = action['symbol'], action['quantity']
    price = reference_price(evidence[symbol])
    value = cents(Decimal(str(price)) * quantity)
    shadow['cash_cents'] -= value + fee(value, market)
    p = shadow['positions'].setdefault(symbol, {'quantity': 0, 'mark_price': price})
    p['quantity'] += quantity
