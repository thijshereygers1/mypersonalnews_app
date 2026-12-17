"""Historical market data for configured instruments."""

import csv
import io
import json
import math
import re
from datetime import date, datetime, timedelta, timezone

import requests

from . import db

SYMBOL = re.compile(r"^[A-Z0-9][A-Z0-9._-]{0,24}$")
MAX_BYTES = 2_000_000
TIMEFRAMES = {"1m": 31, "3m": 93, "6m": 186, "1y": 366, "5y": 1827}
US_EXCHANGES = {"NMS", "NGM", "NCM", "NYQ", "ASE", "PCX", "BTS", "PNK"}


def valid_symbol(symbol):
    return bool(SYMBOL.fullmatch(symbol))


def search_instruments(query):
    """Find stocks and ETFs by name or ticker; Stooq validates selections separately."""
    with requests.get(
        "https://query1.finance.yahoo.com/v1/finance/search",
        params={"q": query, "quotesCount": 20, "newsCount": 0},
        timeout=(5, 15), headers={"User-Agent": "DailyNewsletter/1.0"}, stream=True,
    ) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_content(16384):
            data.extend(chunk)
            if len(data) > MAX_BYTES:
                raise ValueError("Instrument search response is too large.")
    try:
        payload = json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Instrument search returned an invalid response.") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("quotes"), list):
        raise ValueError("Instrument search returned an invalid response.")
    matches = []
    for quote in payload["quotes"]:
        if not isinstance(quote, dict) or quote.get("quoteType") not in ("EQUITY", "ETF"):
            continue
        symbol = quote.get("symbol")
        name = quote.get("shortname") or quote.get("longname")
        exchange = quote.get("exchange")
        if not isinstance(symbol, str) or not isinstance(name, str) or not isinstance(exchange, str):
            continue
        symbol, name = symbol.strip().upper(), name.strip()
        if not valid_symbol(symbol) or not name or len(name) > 100:
            continue
        suggested = f"{symbol}.US" if exchange in US_EXCHANGES and "." not in symbol else ""
        if exchange == "GER" and symbol.endswith(".DE"):
            suggested = symbol
        elif exchange == "AMS" and symbol.endswith(".AS"):
            suggested = symbol[:-3] + ".NL"
        if suggested and not valid_symbol(suggested):
            suggested = ""
        exchange_name = quote.get("exchDisp")
        matches.append({"symbol": symbol, "name": name, "type": quote["quoteType"],
                        "exchange": exchange_name if isinstance(exchange_name, str) else exchange,
                        "suggested": suggested})
        if len(matches) == 10:
            break
    return matches


def fetch_prices(symbol):
    """Validate a provider symbol by requiring usable daily closing prices."""
    if not valid_symbol(symbol):
        raise ValueError("Invalid ticker symbol.")
    now = datetime.now(timezone.utc)
    start = (now.date() - timedelta(days=TIMEFRAMES["5y"] + 7)).strftime("%Y%m%d")
    with requests.get(
        "https://stooq.com/q/d/l/", params={"s": symbol.lower(), "i": "d", "d1": start},
        timeout=(5, 15), headers={"User-Agent": "DailyNewsletter/1.0"}, stream=True,
    ) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_content(16384):
            data.extend(chunk)
            if len(data) > MAX_BYTES:
                raise ValueError("Market data response is too large.")
    try:
        rows = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
    except UnicodeDecodeError as exc:
        raise ValueError("The market data response could not be decoded.") from exc
    if not rows.fieldnames or not {"Date", "Close"}.issubset(rows.fieldnames):
        raise ValueError("No price history was returned for this symbol. Check the exchange suffix.")
    prices = []
    for item in rows:
        try:
            day = date.fromisoformat(item["Date"])
            close = float(item["Close"])
        except (ValueError, TypeError, KeyError):
            continue
        if math.isfinite(close) and close > 0 and day <= now.date():
            prices.append({"date": day.isoformat(), "close": close})
    prices.sort(key=lambda item: item["date"])
    if not prices:
        raise ValueError("No price history was returned for this symbol. Check the exchange suffix.")
    return prices


def history(symbol, timeframe):
    if not valid_symbol(symbol) or timeframe not in TIMEFRAMES:
        raise ValueError("Invalid symbol or timeframe.")
    now = datetime.now(timezone.utc)
    with db.connect() as conn:
        if not conn.execute("SELECT 1 FROM instruments WHERE symbol = ?", (symbol,)).fetchone():
            raise ValueError("This instrument is not tracked.")
        row = conn.execute("SELECT * FROM price_cache WHERE symbol = ?", (symbol,)).fetchone()
    if row and row["fetched_at"] >= (now - timedelta(hours=1)).isoformat():
        prices = json.loads(row["prices"])
    else:
        prices = fetch_prices(symbol)
        with db.connect() as conn:
            # The instrument may have been removed while the request was in flight.
            if not conn.execute("SELECT 1 FROM instruments WHERE symbol = ?", (symbol,)).fetchone():
                raise ValueError("This instrument is no longer tracked.")
            conn.execute("INSERT OR REPLACE INTO price_cache VALUES (?, ?, ?)",
                         (symbol, now.isoformat(), json.dumps(prices)))
    cutoff = (now.date() - timedelta(days=TIMEFRAMES[timeframe])).isoformat()
    return [point for point in prices if point["date"] >= cutoff]
