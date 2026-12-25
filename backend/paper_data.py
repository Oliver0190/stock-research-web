"""Paper execution data, deliberately separate from adjusted research charts."""
from io import BytesIO
from datetime import datetime, timedelta
import math

import pandas as pd
import requests
import yfinance as yf

from backend.data import tencent_daily
from backend.market import HK, yahoo_symbol, instrument
from backend.prices import normalize_frame

SECURITIES_URL = "https://www.hkex.com.hk/eng/services/trading/securities/securitieslists/ListOfSecurities.xlsx"


def board_lots():
    response = requests.get(SECURITIES_URL, timeout=15)
    response.raise_for_status()
    frame = pd.read_excel(BytesIO(response.content), header=2, dtype={"Stock Code": str})
    result = {}
    for _, row in frame.iterrows():
        if row.get("Trading Currency") == "HKD" and row.get("Category") == "Equity":
            lot = int(str(row["Board Lot"]).replace(",", ""))
            if lot > 0:
                result[str(row["Stock Code"]).zfill(5)] = lot
    if not result:
        raise ValueError("港交所交易单位文件无有效记录")
    return {"lots": result, "source": SECURITIES_URL}


def execution_data(symbol, market):
    ticker = yf.Ticker(yahoo_symbol(symbol, market))
    frame = ticker.history(period="1y", auto_adjust=False, actions=True, repair=False, timeout=15)
    if frame.empty:
        raise ValueError("模拟成交行情暂不可用")
    if not {"Dividends", "Stock Splits"}.issubset(frame.columns):
        raise ValueError("公司行动数据缺失")
    currency = ticker.fast_info.get("currency")
    if currency != ("HKD" if market == "HK" else "CNY"):
        raise ValueError("成交行情币种未通过核验")
    rows = []
    for timestamp, row in frame.iterrows():
        rows.append({"date": timestamp.strftime("%Y-%m-%d"), **{
            key.lower(): float(row[key]) for key in ("Open", "High", "Low", "Close", "Volume")},
            "dividend": float(row.get("Dividends", 0)), "split": float(row.get("Stock Splits", 0))})
    if any(not math.isfinite(r[k]) or r[k] < 0 for r in rows for k in ("dividend", "split")):
        raise ValueError("公司行动数据异常")
    # During a session the actions feed can cover today before the unadjusted
    # daily-price feed does. Keep this dated observation separate from price bars.
    latest_actions = {k: rows[-1][k] for k in ("date", "dividend", "split")}
    source = "Yahoo Finance · auto_adjust=False"
    if market == "A":
        # Yahoo A-share OHLC can have incompatible historical adjustments. Tencent's
        # explicit unadjusted series supplies prices; Yahoo supplies action flags only.
        code = instrument(symbol, market)["exchange"].lower() + symbol
        verified = tencent_daily(code, rows[0]["date"], rows[-1]["date"])
        actions = {r["date"]: {k:r[k] for k in ("dividend", "split")} for r in rows}
        rows = []
        for row in verified.to_dict("records"):
            row["date"] = row["date"].strftime("%Y-%m-%d")
            if row["date"] not in actions:
                raise ValueError("成交行情与公司行动覆盖日期不一致")
            rows.append({**row, **actions[row["date"]]})
        source = "腾讯证券 · 不复权；Yahoo Finance 公司行动"
    normalize_frame(rows)
    return {"rows": rows, "currency": currency, "source": source, "latest_actions": latest_actions}


def index_closes(market):
    if market == 'A':
        today = datetime.now(HK).date()
        frame = tencent_daily('sh000300', (today - timedelta(days=365)).isoformat(), today.isoformat())
        return {'closes': {str(day)[:10]: float(value) for day, value in zip(frame.date, frame.close)}}
    frame = yf.Ticker('^HSI').history(period='1y', auto_adjust=False, timeout=12)
    return {'closes': {str(day.date()): float(value) for day, value in frame.Close.items()}}


def comparison_data(symbol, market):
    if market == 'A':
        return execution_data(symbol, market)
    # A missing intraday high/low must not disqualify a verified benchmark close.
    # These rows have no executable open and are never supplied to the order engine.
    ticker = yf.Ticker(yahoo_symbol(symbol, market))
    frame = ticker.history(period='1y', auto_adjust=False, actions=True, timeout=12)
    if ticker.fast_info.get('currency') != 'HKD':
        raise ValueError('基准币种未核验')
    return {'currency': 'HKD', 'rows': [
        {'date': str(day.date()), 'close': float(row['Close']), 'dividend': float(row['Dividends']),
         'split': float(row['Stock Splits'])} for day, row in frame.iterrows()]}
