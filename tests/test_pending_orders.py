"""Order fills are claimed and inserted atomically, so a second fill attempt is a no-op."""
from __future__ import annotations

import asyncio
from pathlib import Path

import aiosqlite

from src.db.repository import Repository


async def _scenario(db_path: Path) -> tuple[int, int, str]:
    repo = Repository(db_path=db_path, database_url="")
    await repo.init()
    await repo.get_or_create_user(1)
    portfolio = await repo.create_portfolio(1, "main", 0, 10_000)
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            "INSERT INTO pending_orders (user_id, portfolio_id, symbol, market, action, quantity, limit_price, currency, expires_on) "
            "VALUES (1, ?, 'NVD', 'US', 'buy', 100, 4.0, 'USD', '2099-01-01')",
            (portfolio.id,),
        )
        await db.commit()
    (order,) = await repo.get_open_orders(1)
    first, second = await asyncio.gather(
        repo.execute_pending_order(order, 4.0, 5.0, "fill a"),
        repo.execute_pending_order(order, 4.0, 5.0, "fill b"),
    )
    winners = [t for t in (first, second) if t is not None]
    trades = await repo.get_trades(portfolio.id)
    async with aiosqlite.connect(db_path) as db:
        status, linked = await (await db.execute("SELECT status, executed_trade_id FROM pending_orders")).fetchone()
    assert linked == winners[0].id
    return len(winners), len([t for t in trades if t.symbol == "NVD"]), status


def test_order_fills_once(tmp_path: Path) -> None:
    winners, trades, status = asyncio.run(_scenario(tmp_path / "t.db"))
    assert (winners, trades, status) == (1, 1, "executed")
