from __future__ import annotations

import json
import logging
import re
import urllib.request
from datetime import date, datetime
from fractions import Fraction

import pytz
import yfinance as yf

from src.db.repository import Repository

logger = logging.getLogger(__name__)

SPLIT_LOOKBACK_DAYS = 365


def yahoo_symbol(symbol: str, market: str) -> str:
    symbol = symbol.upper()
    if market == "IL":
        return symbol if symbol.endswith(".TA") else f"{symbol}.TA"
    return symbol


def ratio_to_factors(ratio: float) -> tuple[float, float]:
    if ratio <= 0:
        return 1.0, 1.0
    if abs(ratio - 1.0) < 1e-12:
        return 1.0, 1.0
    frac = Fraction(ratio).limit_denominator(1000)
    if ratio >= 1:
        return 1.0, float(frac)
    inv = Fraction(1 / ratio).limit_denominator(1000)
    return float(inv), 1.0


def split_label(from_factor: float, to_factor: float) -> str:
    ratio = to_factor / from_factor if from_factor else 1.0
    if ratio < 1:
        return f"{from_factor:g}:{to_factor:g} reverse"
    return f"{from_factor:g}:{to_factor:g}"


def split_event_key(
    symbol: str,
    event_date: str,
    from_factor: float,
    to_factor: float,
) -> str:
    ratio = to_factor / from_factor if from_factor else 1.0
    event_type = "reverse_split" if ratio < 1 else "split"
    return f"{event_type}:{symbol.upper()}:{event_date}:{from_factor:g}:{to_factor:g}"


def split_alert_key(
    symbol: str,
    event_date: str,
    from_factor: float,
    to_factor: float,
) -> str:
    return f"evt:{split_event_key(symbol, event_date, from_factor, to_factor)}"


def split_note_markers(from_factor: float, to_factor: float) -> tuple[str, ...]:
    current = split_label(from_factor, to_factor)
    markers = (f"split {current}",)
    ratio = to_factor / from_factor if from_factor else 1.0
    if ratio < 1:
        legacy = f"split {to_factor:g}:{from_factor:g} reverse"
        if legacy not in markers:
            return (f"split {current}", legacy)
    return markers


_SPLIT_NOTE_RE = re.compile(r"split (\d+(?:\.\d+)?):(\d+(?:\.\d+)?)( reverse)? (\d{4}-\d{2}-\d{2})")


def split_ratio_on_date(notes, session_date: str) -> float | None:
    """to/from ratio when a dated split marker matches the session date, else None.

    Markers are written by apply_stock_split as 'split {from}:{to}[ reverse] YYYY-MM-DD',
    so the qty ratio is always second_num/first_num.
    """
    for note in notes:
        if not note:
            continue
        m = _SPLIT_NOTE_RE.search(note)
        if m and m.group(4) == session_date:
            first, second = float(m.group(1)), float(m.group(2))
            return second / first if first else None
    return None


def fetch_yfinance_splits(
    symbol: str,
    market: str,
    start: date,
    end: date,
) -> list[dict]:
    # Chart events include upcoming splits (ex-date), unlike yf.Ticker.splits.
    events = _yahoo_chart_events(symbol, market, start, end, "split")
    rows: list[dict] = []
    for ts, row in (events.get("splits") or {}).items():
        ex_date = datetime.fromtimestamp(int(ts), pytz.utc).date().isoformat()
        ratio_f = float(row.get("numerator", 0) / row.get("denominator", 1)) if row.get("numerator") else float(row.get("amount", 0) or 0)
        from_factor, to_factor = ratio_to_factors(ratio_f)
        rows.append({"date": ex_date, "fromFactor": from_factor, "toFactor": to_factor, "ratio": ratio_f})
    return rows


def _yahoo_chart_events(symbol: str, market: str, start: date, end: date, events: str) -> dict:
    """Raw events payload from Yahoo chart API for a date window."""
    yahoo = yahoo_symbol(symbol, market)
    period1 = int(datetime.combine(start, datetime.min.time(), tzinfo=pytz.utc).timestamp())
    period2 = int(datetime.combine(end, datetime.min.time(), tzinfo=pytz.utc).timestamp())
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo}"
        f"?period1={period1}&period2={period2}&interval=1d&events={events}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read())
        return (data.get("chart", {}).get("result") or [{}])[0].get("events") or {}
    except Exception:
        logger.debug("yahoo chart events unavailable for %s (%s)", symbol, market, exc_info=True)
        return {}


def fetch_yfinance_dividends(
    symbol: str,
    market: str,
    start: date,
    end: date,
) -> list[dict]:
    """Dividend events from Yahoo chart API (works where Finnhub is paywalled)."""
    events = _yahoo_chart_events(symbol, market, start, end, "div")
    rows: list[dict] = []
    for ts, row in (events.get("dividends") or {}).items():
        ex_date = datetime.fromtimestamp(int(ts), pytz.utc).date().isoformat()
        rows.append({"date": ex_date, "amount": float(row.get("amount", 0))})
    return rows


async def split_already_applied(
    repo: Repository,
    portfolio_id: int,
    symbol: str,
    from_factor: float,
    to_factor: float,
) -> bool:
    trades = await repo.get_trades_for_symbol(portfolio_id, symbol.upper())
    markers = split_note_markers(from_factor, to_factor)
    return any(
        trade.note and any(marker in trade.note for marker in markers) for trade in trades
    )
