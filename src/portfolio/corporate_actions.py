from __future__ import annotations

import logging
from datetime import datetime

from src.db.models import Holding, Portfolio
from src.db.repository import Repository
from src.market.splits import split_label

logger = logging.getLogger(__name__)


def split_ratio(from_factor: float, to_factor: float) -> float:
    if from_factor <= 0:
        return 1.0
    return to_factor / from_factor


def format_split_label(from_factor: float, to_factor: float) -> str:
    return split_label(from_factor, to_factor)


async def find_active_holdings(
    repo: Repository, user_id: int, symbol: str, market: str
) -> list[tuple[Portfolio, Holding]]:
    symbol = symbol.upper()
    matches: list[tuple[Portfolio, Holding]] = []
    for portfolio in await repo.get_portfolios(user_id):
        for holding in await repo.get_holdings(portfolio.id):
            if (
                holding.symbol.upper() == symbol
                and holding.market == market
                and holding.quantity > 1e-9
            ):
                matches.append((portfolio, holding))
    return matches


async def apply_stock_split(
    repo: Repository,
    user_id: int,
    portfolio_id: int,
    symbol: str,
    from_factor: float,
    to_factor: float,
    event_date: str | None = None,
) -> int:
    ratio = split_ratio(from_factor, to_factor)
    if abs(ratio - 1.0) < 1e-12:
        return 0

    event_date = event_date or datetime.now().date().isoformat()
    trades = await repo.get_trades_for_symbol(portfolio_id, symbol.upper())
    label = format_split_label(from_factor, to_factor)
    marker = f"split {label} {event_date}"
    updated = 0
    for trade in trades:
        if trade.asset_type != "stock" or trade.action not in ("buy", "sell"):
            continue
        new_qty = trade.quantity * ratio
        new_price = trade.price / ratio if trade.price else trade.price
        note = trade.note or ""
        if label not in note:
            note = f"{note} | {marker}".strip(" |")
        ok = await repo.update_trade(
            trade.id,
            user_id,
            quantity=new_qty,
            price=new_price,
            note=note,
        )
        if ok:
            updated += 1
    orders = await repo.adjust_open_orders_for_split(portfolio_id, symbol, ratio)
    logger.info(
        "Applied split %s to %s in portfolio %s (%d trades, %d open orders)",
        label,
        symbol,
        portfolio_id,
        updated,
        orders,
    )
    return updated


async def tag_split_date(
    repo: Repository,
    user_id: int,
    portfolio_id: int,
    symbol: str,
    from_factor: float,
    to_factor: float,
    event_date: str,
) -> int:
    """Backfill the event date onto undated split markers on this symbol's trades."""
    label = format_split_label(from_factor, to_factor)
    tagged = 0
    for trade in await repo.get_trades_for_symbol(portfolio_id, symbol.upper()):
        note = trade.note or ""
        if label in note and f"{label} {event_date}" not in note:
            ok = await repo.update_trade(
                trade.id, user_id, note=note.replace(label, f"{label} {event_date}", 1)
            )
            if ok:
                tagged += 1
    return tagged
