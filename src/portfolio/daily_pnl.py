from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import pytz

from src.config import TIMEZONE
from src.db.models import Holding, Trade
from src.market.fx import funding_delta, fx_rate_on
from src.market.prices import PriceProvider, Quote
from src.market.splits import split_ratio_on_date

PositionKey = tuple[str, str, str]


@dataclass
class _PortfolioState:
    cash_ils: float
    cash_usd: float
    positions: dict[PositionKey, float] = field(default_factory=dict)


def _trade_date(trade: Trade) -> str:
    return trade.timestamp[:10]


def _to_ils(amount: float, currency: str, fx: float) -> float:
    if currency == "ILS":
        return amount
    return amount * fx


def _apply_trade(
    state: _PortfolioState,
    trade: Trade,
    rate: Callable[[str], float | None] | None = None,
) -> None:
    if trade.asset_type == "cash":
        if trade.action == "deposit":
            if trade.cash_currency == "ILS":
                state.cash_ils += trade.quantity
            else:
                state.cash_usd += trade.quantity
        elif trade.action == "withdraw":
            if trade.cash_currency == "ILS":
                state.cash_ils -= trade.quantity
            else:
                state.cash_usd -= trade.quantity
        return

    def funded(delta: float) -> tuple[str, float]:
        if rate is None:
            return ("ILS" if trade.currency == "ILS" else "USD"), delta
        return funding_delta(trade.currency, trade.funding_currency, delta, _trade_date(trade), rate)

    key: PositionKey = (trade.symbol.upper(), trade.market, trade.currency)
    gross = trade.quantity * trade.price
    if trade.action == "buy":
        bucket, amount = funded(-(gross + trade.commission))
        if bucket == "ILS":
            state.cash_ils += amount
        else:
            state.cash_usd += amount
        state.positions[key] = state.positions.get(key, 0.0) + trade.quantity
    elif trade.action == "sell":
        bucket, amount = funded(gross - trade.commission)
        if bucket == "ILS":
            state.cash_ils += amount
        else:
            state.cash_usd += amount
        state.positions[key] = max(state.positions.get(key, 0.0) - trade.quantity, 0.0)
        if state.positions[key] <= 1e-9:
            state.positions.pop(key, None)
    elif trade.action == "dividend":
        bucket, amount = funded(gross - trade.commission)
        if bucket == "ILS":
            state.cash_ils += amount
        else:
            state.cash_usd += amount


def _external_cash_flow_ils(trades: list[Trade], today: str, fx: float) -> float:
    flow = 0.0
    for trade in trades:
        if trade.asset_type != "cash" or _trade_date(trade) != today:
            continue
        amount = _to_ils(trade.quantity, trade.currency, fx)
        if trade.action == "deposit":
            flow += amount
        elif trade.action == "withdraw":
            flow -= amount
    return flow


def _position_at_date(trades: list[Trade], before_date: str) -> tuple[float, float]:
    qty = 0.0
    cost = 0.0
    for trade in sorted(trades, key=lambda t: (t.timestamp, t.id)):
        if trade.action not in ("buy", "sell"):
            continue
        if _trade_date(trade) >= before_date:
            break
        if trade.action == "buy":
            qty += trade.quantity
            cost += trade.quantity * trade.price
        elif trade.action == "sell" and qty > 0:
            avg = cost / qty
            cost -= avg * trade.quantity
            qty -= trade.quantity
    return qty, cost


def calc_symbol_daily_pnl(
    trades: list[Trade],
    quote: Quote | None,
    *,
    today: str | None = None,
    prev_close: float | None = None,
) -> float | None:
    """Position-aware daily P&L for one symbol via today's trade events."""
    prev_close = prev_close if prev_close is not None else (quote.previous_close if quote else None)
    if not quote or prev_close is None:
        return None

    tz = pytz.timezone(TIMEZONE)
    today = today or datetime.now(tz).date().isoformat()
    # Split effective this session: Yahoo's raw prev close predates the split, so
    # scale it to post-split terms using the dated marker applied to the trades.
    # Guard: skip when scaling would move prev farther from the live price (i.e.
    # the source already republished adjusted data).
    ratio = split_ratio_on_date((t.note for t in trades), today)
    if ratio and abs(quote.price - prev_close / ratio) < abs(quote.price - prev_close):
        prev_close /= ratio
    current = quote.price

    stock_trades = [
        t
        for t in trades
        if t.action in ("buy", "sell") and _trade_date(t) <= today
    ]
    if not stock_trades:
        return None

    today_trades = [t for t in stock_trades if _trade_date(t) == today]
    qty_open, cost_open = _position_at_date(stock_trades, today)
    if not today_trades and qty_open <= 1e-9:
        return None

    qty_total = qty_open
    cost_total = cost_open
    qty_bought_today = 0.0
    cost_bought_today = 0.0
    daily_pnl = 0.0

    for trade in sorted(today_trades, key=lambda t: (t.timestamp, t.id)):
        if trade.action == "buy":
            qty_total += trade.quantity
            cost_total += trade.quantity * trade.price
            qty_bought_today += trade.quantity
            cost_bought_today += trade.quantity * trade.price
        elif trade.action == "sell" and qty_total > 0:
            sell_qty = min(trade.quantity, qty_total)
            sell_from_overnight = min(sell_qty, max(qty_total - qty_bought_today, 0.0))
            sell_from_today = sell_qty - sell_from_overnight

            daily_pnl += sell_from_overnight * (trade.price - prev_close)
            if sell_from_today > 0 and qty_bought_today > 0:
                avg_today = cost_bought_today / qty_bought_today
                daily_pnl += sell_from_today * (trade.price - avg_today)

            avg = cost_total / qty_total
            cost_total -= avg * sell_qty
            qty_total -= sell_qty
            if sell_from_today > 0 and qty_bought_today > 0:
                avg_today = cost_bought_today / qty_bought_today
                cost_bought_today -= avg_today * sell_from_today
                qty_bought_today -= sell_from_today

    qty_overnight_end = max(qty_total - qty_bought_today, 0.0)
    daily_pnl += qty_overnight_end * (current - prev_close)
    if qty_bought_today > 0:
        avg_today = cost_bought_today / qty_bought_today
        daily_pnl += qty_bought_today * (current - avg_today)

    return daily_pnl


def calc_symbol_daily_pnl_pct(
    daily_pnl: float,
    trades: list[Trade],
    quote: Quote,
    today: str,
    prev_close: float | None = None,
) -> float | None:
    prev_close = prev_close if prev_close is not None else quote.previous_close
    if prev_close is None:
        return None
    qty_open, _ = _position_at_date(trades, today)
    basis = qty_open * prev_close
    for trade in sorted(trades, key=lambda t: (t.timestamp, t.id)):
        if _trade_date(trade) == today and trade.action == "buy":
            basis += trade.quantity * trade.price
    if basis <= 0:
        return None
    return daily_pnl / basis * 100


async def calc_portfolio_daily_pnl(
    trades: list[Trade],
    holdings: list[Holding],
    prices: PriceProvider,
    *,
    opening_cash_ils: float,
    opening_cash_usd: float,
    cash_ils: float,
    cash_usd: float,
    fx: float,
    fx_history: dict[str, float] | None = None,
    today: str | None = None,
) -> float:
    """Daily P&L from start-of-day ledger state through all intraday events.

    end_value - start_value - external_cash_flows_today

    Start-of-day stocks are valued at previous close; end stocks at current price.
    Buys/sells/dividends today are captured via cash + holdings, including closed
    round-trips that leave no open position.
    """
    tz = pytz.timezone(TIMEZONE)
    today = today or datetime.now(tz).date().isoformat()

    quote_cache: dict[tuple[str, str], Quote | None] = {}

    # Start-of-day boundary is the exchange session date, not local midnight:
    # overnight (local date ahead of the session date) trades from the still-open
    # session belong to "today", like the web Calc::dailyChange port.
    cutoff = (datetime.now(tz).date() - timedelta(days=7)).isoformat()
    session_dates: dict[tuple[str, str], str] = {}
    for key in {
        (t.symbol.upper(), t.market)
        for t in trades
        if t.asset_type != "cash" and _trade_date(t) >= cutoff
    }:
        if key not in quote_cache:
            quote_cache[key] = await prices.get_quote(*key)
        quote = quote_cache[key]
        session_dates[key] = quote.trade_date if quote and quote.trade_date else today

    rate = fx_rate_on(fx_history or {}, fallback=fx)
    start = _PortfolioState(opening_cash_ils, opening_cash_usd)
    for trade in sorted(trades, key=lambda t: (t.timestamp, t.id)):
        date = _trade_date(trade)
        if trade.asset_type == "cash":
            if date >= today:
                continue
        else:
            session = session_dates.get((trade.symbol.upper(), trade.market), today)
            if date >= session:
                continue
        _apply_trade(start, trade, rate)

    start_value = start.cash_ils + start.cash_usd * fx

    notes_by_key: dict[tuple[str, str], list] = {}
    for trade in trades:
        if trade.asset_type != "cash":
            notes_by_key.setdefault((trade.symbol.upper(), trade.market), []).append(trade.note)

    for (symbol, market, currency), qty in start.positions.items():
        if qty <= 1e-9:
            continue
        cache_key = (symbol, market)
        if cache_key not in quote_cache:
            quote_cache[cache_key] = await prices.get_quote(symbol, market)
        quote = quote_cache[cache_key]
        session = session_dates.get(cache_key, today)
        prev = prices.prev_session_close(symbol, market, session)
        if prev is None:
            prev = quote.previous_close if quote else None
        if prev is None:
            continue
        # Same-session split: scale the unadjusted prev close via the dated marker.
        ratio = split_ratio_on_date(notes_by_key.get(cache_key, ()), session)
        if ratio and abs(quote.price - prev / ratio) < abs(quote.price - prev):
            prev /= ratio
        start_value += _to_ils(qty * prev, currency, fx)

    end_value = cash_ils + cash_usd * fx
    for holding in holdings:
        cache_key = (holding.symbol, holding.market)
        if cache_key not in quote_cache:
            quote_cache[cache_key] = await prices.get_quote(holding.symbol, holding.market)
        quote = quote_cache[cache_key]
        if not quote:
            continue
        end_value += _to_ils(holding.quantity * quote.price, holding.currency, fx)

    external_flow = _external_cash_flow_ils(trades, today, fx)
    return end_value - start_value - external_flow
