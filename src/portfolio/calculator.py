from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Callable

import pytz

from src.config import TIMEZONE
from src.db.models import Holding, Trade
from src.market.prices import PriceProvider, Quote
from src.portfolio.daily_pnl import (
    _trade_date,
    calc_portfolio_daily_pnl,
    calc_symbol_daily_pnl,
    calc_symbol_daily_pnl_pct,
)


@dataclass
class StockPnL:
    symbol: str
    market: str
    currency: str
    quantity: float
    avg_cost: float
    current_price: float | None
    realized: float
    unrealized: float
    commissions_paid: float
    trade_count: int
    daily_pnl: float | None = None
    change_pct: float | None = None


@dataclass
class PortfolioSummary:
    total_ils: float
    total_usd: float
    fx_rate: float
    opening_capital_ils: float
    investments_pnl_ils: float
    total_pnl_ils: float
    total_pnl_pct: float
    daily_change_ils: float
    cash_ils: float
    cash_usd: float
    holdings: list[StockPnL]
    symbol_pnls: list[StockPnL]


@dataclass
class TaxReport:
    year: int
    gross_realized_ils: float
    commissions_ils: float
    taxable_ils: float
    tax_ils: float
    net_ils: float
    by_symbol: dict[str, float]


class PortfolioCalculator:
    def __init__(self, prices: PriceProvider) -> None:
        self.prices = prices

    async def _to_ils(self, amount: float, currency: str, fx: float) -> float:
        if currency == "ILS":
            return amount
        return amount * fx

    async def compute_symbol_pnl(
        self, trades: list[Trade], symbol: str, quote: Quote | None, *, today: str | None = None
    ) -> StockPnL:
        symbol = symbol.upper()
        qty = 0.0
        total_cost = 0.0
        realized = 0.0
        commissions = 0.0
        currency = "USD"
        market = "US"

        for trade in trades:
            if trade.symbol.upper() != symbol:
                continue
            currency = trade.currency
            market = trade.market
            commissions += trade.commission
            if trade.action == "buy":
                total_cost += trade.quantity * trade.price + trade.commission
                qty += trade.quantity
            elif trade.action == "sell" and qty > 0:
                avg = total_cost / qty
                realized += (trade.price - avg) * trade.quantity - trade.commission
                total_cost -= avg * trade.quantity
                qty -= trade.quantity
            elif trade.action == "dividend":
                realized += trade.quantity * trade.price - trade.commission

        avg_cost = total_cost / qty if qty > 0 else 0.0
        current = quote.price if quote else None
        unrealized = (current - avg_cost) * qty if current is not None and qty > 0 else 0.0

        tz = pytz.timezone(TIMEZONE)
        today = today or datetime.now(tz).date().isoformat()
        symbol_trades = [t for t in trades if t.symbol.upper() == symbol]
        session_today = (quote.trade_date if quote else None) or today
        session_prev = (
            self.prices.prev_session_close(symbol, market, session_today)
            if quote
            else None
        )
        daily_pnl = (
            calc_symbol_daily_pnl(
                symbol_trades, quote, today=session_today, prev_close=session_prev
            )
            if quote
            else None
        )
        daily_pct = (
            calc_symbol_daily_pnl_pct(
                daily_pnl, symbol_trades, quote, session_today, prev_close=session_prev
            )
            if daily_pnl is not None and quote
            else None
        )

        return StockPnL(
            symbol=symbol,
            market=market,
            currency=currency,
            quantity=qty,
            avg_cost=avg_cost,
            current_price=current,
            daily_pnl=daily_pnl,
            change_pct=daily_pct,
            realized=realized,
            unrealized=unrealized,
            commissions_paid=commissions,
            trade_count=len(symbol_trades),
        )

    def _trades_for_holding(
        self, holding: Holding, trades_by_symbol: dict[str, list[Trade]], trades: list[Trade]
    ) -> list[Trade]:
        symbol_trades = trades_by_symbol.get(holding.symbol)
        if symbol_trades:
            return symbol_trades
        return [
            t
            for t in trades
            if t.asset_type != "cash" and t.symbol.upper() == holding.symbol.upper()
        ]

    async def compute_summary(
        self,
        holdings: list[Holding],
        trades: list[Trade],
        cash_ils: float,
        cash_usd: float,
        opening_cash_ils: float = 0.0,
        opening_cash_usd: float = 0.0,
    ) -> PortfolioSummary:
        fx = await self.prices.get_usd_ils()
        stock_pnls: list[StockPnL] = []
        symbol_pnls: list[StockPnL] = []
        investments_pnl_ils = 0.0
        stock_value_usd = 0.0

        tz = pytz.timezone(TIMEZONE)
        today = datetime.now(tz).date().isoformat()

        trades_by_symbol: dict[str, list[Trade]] = {}
        for trade in trades:
            if trade.asset_type == "cash":
                continue
            trades_by_symbol.setdefault(trade.symbol.upper(), []).append(trade)

        quote_cache: dict[tuple[str, str], Quote | None] = {}

        async def get_cached_quote(symbol: str, market: str) -> Quote | None:
            key = (symbol, market)
            if key not in quote_cache:
                quote_cache[key] = await self.prices.get_quote(symbol, market)
            return quote_cache[key]

        for symbol in sorted(trades_by_symbol):
            symbol_trades = trades_by_symbol[symbol]
            market = symbol_trades[0].market
            holding = next((h for h in holdings if h.symbol.upper() == symbol), None)
            needs_quote = (holding and holding.quantity > 1e-9) or any(
                _trade_date(t) == today for t in symbol_trades if t.action in ("buy", "sell")
            )
            quote = await get_cached_quote(symbol, market) if needs_quote else None
            pnl = await self.compute_symbol_pnl(symbol_trades, symbol, quote, today=today)
            symbol_pnls.append(pnl)
            investments_pnl_ils += await self._to_ils(
                pnl.realized + pnl.unrealized, pnl.currency, fx
            )

        for holding in sorted(holdings, key=lambda h: h.symbol):
            if holding.quantity <= 1e-9:
                continue
            symbol = holding.symbol.upper()
            if any(p.symbol == symbol for p in stock_pnls):
                continue
            symbol_trades = self._trades_for_holding(holding, trades_by_symbol, trades)
            quote = await get_cached_quote(holding.symbol, holding.market)
            pnl = await self.compute_symbol_pnl(symbol_trades, holding.symbol, quote, today=today)
            if pnl.quantity <= 1e-9:
                pnl = StockPnL(
                    symbol=symbol,
                    market=holding.market,
                    currency=holding.currency,
                    quantity=holding.quantity,
                    avg_cost=holding.avg_cost,
                    current_price=pnl.current_price,
                    realized=pnl.realized,
                    unrealized=(
                        (pnl.current_price - holding.avg_cost) * holding.quantity
                        if pnl.current_price is not None
                        else 0.0
                    ),
                    commissions_paid=pnl.commissions_paid,
                    trade_count=pnl.trade_count,
                    daily_pnl=pnl.daily_pnl,
                    change_pct=pnl.change_pct,
                )
            stock_pnls.append(pnl)
            if quote:
                stock_value_usd += await self._to_usd(
                    holding.quantity * quote.price, holding.currency, fx
                )

        stock_pnls.sort(key=lambda p: p.symbol)

        fx_history = None
        funded = [
            t
            for t in trades
            if t.asset_type != "cash" and t.funding_currency and t.funding_currency != t.currency
        ]
        if funded:
            fx_history = await self.prices.get_usd_ils_history(
                min(t.timestamp[:10] for t in funded)
            )

        daily_change_ils = await calc_portfolio_daily_pnl(
            trades,
            holdings,
            self.prices,
            opening_cash_ils=opening_cash_ils,
            opening_cash_usd=opening_cash_usd,
            cash_ils=cash_ils,
            cash_usd=cash_usd,
            fx=fx,
            fx_history=fx_history,
            today=today,
        )

        # Total portfolio value: all cash + all holdings (single conversion)
        total_ils = cash_ils + cash_usd * fx
        for holding in holdings:
            quote = await self.prices.get_quote(holding.symbol, holding.market)
            if quote:
                total_ils += await self._to_ils(
                    holding.quantity * quote.price, holding.currency, fx
                )

        net_deposits_ils = 0.0
        for trade in trades:
            if trade.asset_type != "cash":
                continue
            amount_ils = await self._to_ils(trade.quantity, trade.currency, fx)
            if trade.action == "deposit":
                net_deposits_ils += amount_ils
            elif trade.action == "withdraw":
                net_deposits_ils -= amount_ils

        opening_capital_ils = opening_cash_ils + opening_cash_usd * fx + net_deposits_ils
        total_pnl_ils = total_ils - opening_capital_ils
        total_pnl_pct = (
            (total_pnl_ils / opening_capital_ils * 100) if opening_capital_ils > 0 else 0.0
        )
        total_usd = total_ils / fx if fx else cash_usd + stock_value_usd

        return PortfolioSummary(
            total_ils=total_ils,
            total_usd=total_usd,
            fx_rate=fx,
            opening_capital_ils=opening_capital_ils,
            investments_pnl_ils=investments_pnl_ils,
            total_pnl_ils=total_pnl_ils,
            total_pnl_pct=total_pnl_pct,
            daily_change_ils=daily_change_ils,
            cash_ils=cash_ils,
            cash_usd=cash_usd,
            holdings=stock_pnls,
            symbol_pnls=symbol_pnls,
        )

    async def _to_usd(self, amount: float, currency: str, fx: float) -> float:
        if currency == "USD":
            return amount
        return amount / fx if fx else amount

    async def compute_tax_report(self, trades: list[Trade], year: int) -> TaxReport:
        stock = [t for t in trades if t.asset_type != "cash"]
        fallback = await self.prices.get_usd_ils()
        history: dict[str, float] = {}
        if any(t.currency != "ILS" for t in stock):
            first = min((_trade_date(t) for t in stock), default=f"{year}-01-01")
            start = (date.fromisoformat(first) - timedelta(days=10)).isoformat()
            history = await self.prices.get_usd_ils_history(start)
        return build_tax_report(trades, year, fx_lookup(history, fallback))


def fx_lookup(history: dict[str, float], fallback: float) -> Callable[[str], float]:
    """Rate on or before each date (last known close), else `fallback`."""
    days = sorted(history)

    def rate(day: str) -> float:
        i = bisect_right(days, day)
        return history[days[i - 1]] if i else fallback

    return rate


def build_tax_report(trades: list[Trade], year: int, fx: float | Callable[[str], float]) -> TaxReport:
    """Realized P&L for one calendar year.

    Average cost is carried over the whole history, so positions bought in earlier years keep
    their basis. Each realization is converted to ILS at the FX of its own date. Commissions are
    already inside the realized amounts; they are reported, not deducted a second time.
    """
    rate = fx if callable(fx) else (lambda _day: fx)

    def to_ils(amount: float, currency: str, day: str) -> float:
        return amount if currency == "ILS" else amount * rate(day)

    buckets: dict[str, dict[str, float]] = {}
    by_symbol: dict[str, float] = {}
    commissions_ils = 0.0
    for trade in sorted(trades, key=lambda t: (t.timestamp, t.id)):
        if trade.asset_type == "cash":
            continue
        day = _trade_date(trade)
        in_year = day.startswith(str(year))
        key = trade.symbol.upper()
        b = buckets.setdefault(key, {"qty": 0.0, "cost": 0.0, "comm": 0.0})
        if trade.action == "buy":
            b["cost"] += trade.quantity * trade.price + trade.commission
            b["comm"] += trade.commission
            b["qty"] += trade.quantity
        elif trade.action == "sell" and b["qty"] > 1e-9:
            sold = min(trade.quantity, b["qty"])
            share = sold / b["qty"]
            basis = b["cost"] * share
            buy_comm = b["comm"] * share
            b["cost"] -= basis
            b["comm"] -= buy_comm
            b["qty"] -= sold
            if in_year:
                pnl = trade.price * sold - trade.commission - basis
                by_symbol[key] = by_symbol.get(key, 0.0) + to_ils(pnl, trade.currency, day)
                commissions_ils += to_ils(trade.commission + buy_comm, trade.currency, day)
        elif trade.action == "dividend" and in_year:
            amount = trade.quantity * trade.price - trade.commission
            by_symbol[key] = by_symbol.get(key, 0.0) + to_ils(amount, trade.currency, day)
            commissions_ils += to_ils(trade.commission, trade.currency, day)

    by_symbol = {sym: v for sym, v in by_symbol.items() if abs(v) > 1e-9}
    taxable = sum(by_symbol.values())
    tax = max(taxable, 0.0) * 0.25
    return TaxReport(
        year=year,
        gross_realized_ils=taxable + commissions_ils,
        commissions_ils=commissions_ils,
        taxable_ils=taxable,
        tax_ils=tax,
        net_ils=taxable - tax,
        by_symbol=by_symbol,
    )


async def compute_combined_summary(
    repo, calculator: "PortfolioCalculator", telegram_id: int
) -> PortfolioSummary | None:
    """Aggregate all of a user's portfolios into one synthetic summary."""
    portfolios = await repo.get_portfolios(telegram_id)
    summaries = []
    for p in portfolios:
        holdings = await repo.get_holdings(p.id)
        trades = await repo.get_trades(p.id)
        cash_ils, cash_usd = await repo.get_cash_balances(p.id)
        summaries.append(
            await calculator.compute_summary(
                holdings, trades, cash_ils, cash_usd,
                p.opening_cash_ils, p.opening_cash_usd,
            )
        )
    if not summaries:
        return None
    opening = sum(s.opening_capital_ils for s in summaries)
    total_pnl = sum(s.total_pnl_ils for s in summaries)
    return PortfolioSummary(
        total_ils=sum(s.total_ils for s in summaries),
        total_usd=sum(s.total_usd for s in summaries),
        fx_rate=summaries[0].fx_rate,
        opening_capital_ils=opening,
        investments_pnl_ils=sum(s.investments_pnl_ils for s in summaries),
        total_pnl_ils=total_pnl,
        total_pnl_pct=(total_pnl / opening * 100) if opening else 0.0,
        daily_change_ils=sum(s.daily_change_ils for s in summaries),
        cash_ils=sum(s.cash_ils for s in summaries),
        cash_usd=sum(s.cash_usd for s in summaries),
        holdings=[],
        symbol_pnls=[],
    )
