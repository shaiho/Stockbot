from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

import aiosqlite

from src.config import DATABASE_PATH, DATABASE_URL, MAX_PORTFOLIOS_PER_USER
from src.db.models import AdminDbStats, AlertRule, Holding, PendingOrder, Portfolio, Trade, User, WatchlistItem
from src.market.fx import funding_delta, fx_rate_on

logger = logging.getLogger(__name__)

try:
    import asyncpg
except ImportError:  # pragma: no cover
    asyncpg = None  # type: ignore[assignment]

_UNSET = object()


class Repository:
    def __init__(self, db_path: Path | None = None, database_url: str | None = None) -> None:
        self.db_path = db_path or DATABASE_PATH
        self.database_url = database_url if database_url is not None else DATABASE_URL
        # Optional USD/ILS history provider (start_date -> {date: close}), wired in
        # main.py so cash balances can convert cross-currency funded trades.
        self.fx_provider: Callable[[str], Awaitable[dict[str, float]]] | None = None
        self._pool: asyncpg.Pool | None = None

    @property
    def _postgres(self) -> bool:
        return bool(self.database_url)

    async def init(self) -> None:
        if self._postgres:
            if asyncpg is None:
                raise RuntimeError("asyncpg is required when DATABASE_URL is set")
            ssl = "require" if "supabase" in self.database_url else None
            self._pool = await asyncpg.create_pool(
                self.database_url,
                min_size=1,
                max_size=10,
                ssl=ssl,
            )
            schema = (Path(__file__).parent / "schema_postgres.sql").read_text(encoding="utf-8")
            async with self._pool.acquire() as conn:
                for stmt in schema.split(";"):
                    stmt = stmt.strip()
                    if stmt:
                        await conn.execute(stmt)
                # CREATE TABLE IF NOT EXISTS won't add columns to an existing table.
                await conn.execute("ALTER TABLE trades ADD COLUMN IF NOT EXISTS funding_currency TEXT")
            return

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        schema = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
        async with aiosqlite.connect(self.db_path) as db:
            await db.executescript(schema)
            await self._migrate(db)
            await db.commit()

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    async def _migrate(self, db: aiosqlite.Connection) -> None:
        rows = await (await db.execute("PRAGMA table_info(portfolios)")).fetchall()
        cols = {row[1] for row in rows}
        additions = {
            "commission_min_usd": "REAL NOT NULL DEFAULT 0",
            "commission_min_ils": "REAL NOT NULL DEFAULT 0",
            "commission_extra_type": "TEXT NOT NULL DEFAULT 'fixed'",
            "commission_extra_value": "REAL NOT NULL DEFAULT 0",
        }
        for name, ddl in additions.items():
            if name not in cols:
                await db.execute(f"ALTER TABLE portfolios ADD COLUMN {name} {ddl}")
        trade_cols = {
            row[1] for row in await (await db.execute("PRAGMA table_info(trades)")).fetchall()
        }
        if "funding_currency" not in trade_cols:
            await db.execute("ALTER TABLE trades ADD COLUMN funding_currency TEXT")

    @staticmethod
    def _sql(query: str, postgres: bool) -> str:
        if not postgres:
            return query
        idx = 1
        parts: list[str] = []
        for ch in query:
            if ch == "?":
                parts.append(f"${idx}")
                idx += 1
            else:
                parts.append(ch)
        return "".join(parts)

    @staticmethod
    def _text(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, datetime):
            return value.isoformat(sep=" ", timespec="seconds")
        return str(value)

    @staticmethod
    def _coerce_timestamp(value: Any) -> datetime:
        if isinstance(value, datetime):
            return value
        text = str(value).strip()
        for fmt in (
            "%Y-%m-%d %H:%M:%S.%f",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%dT%H:%M:%S.%f",
            "%Y-%m-%dT%H:%M:%S",
        ):
            try:
                return datetime.strptime(text, fmt)
            except ValueError:
                continue
        return datetime.fromisoformat(text.replace("Z", "+00:00"))

    async def get_or_create_user(self, telegram_id: int) -> User:
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                row = await conn.fetchrow(
                    "SELECT * FROM users WHERE telegram_id = $1",
                    telegram_id,
                )
                if row:
                    return self._row_to_user(row)
                row = await conn.fetchrow(
                    """
                    INSERT INTO users (telegram_id)
                    VALUES ($1)
                    RETURNING *
                    """,
                    telegram_id,
                )
                return self._row_to_user(row)

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            row = await (
                await db.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,))
            ).fetchone()
            if row:
                return self._row_to_user(row)
            await db.execute("INSERT INTO users (telegram_id) VALUES (?)", (telegram_id,))
            await db.commit()
            row = await (
                await db.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,))
            ).fetchone()
            return self._row_to_user(row)

    async def update_user(self, user: User) -> None:
        query = """
            UPDATE users SET
                language = ?, onboarding_completed = ?,
                default_commission = ?, default_commission_currency = ?,
                report_morning = ?, report_evening = ?,
                mover_threshold_pct = ?, last_portfolio_id = ?
            WHERE telegram_id = ?
        """
        args = (
            user.language,
            bool(user.onboarding_completed),
            user.default_commission,
            user.default_commission_currency,
            user.report_morning,
            user.report_evening,
            user.mover_threshold_pct,
            user.last_portfolio_id,
            user.telegram_id,
        )
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                await conn.execute(self._sql(query, True), *args)
            return

        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(self._sql(query, False), args)
            await db.commit()

    async def count_portfolios(self, user_id: int) -> int:
        query = "SELECT COUNT(*) AS cnt FROM portfolios WHERE user_id = ?"
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                row = await conn.fetchrow(self._sql(query, True), user_id)
                return int(row["cnt"])

        async with aiosqlite.connect(self.db_path) as db:
            row = await (
                await db.execute(self._sql(query, False), (user_id,))
            ).fetchone()
            return int(row[0])

    async def create_portfolio(
        self,
        user_id: int,
        name: str,
        opening_cash_ils: float = 0.0,
        opening_cash_usd: float = 0.0,
    ) -> Portfolio:
        count = await self.count_portfolios(user_id)
        if count >= MAX_PORTFOLIOS_PER_USER:
            raise ValueError("max_portfolios")
        args = (user_id, name.strip(), opening_cash_ils, opening_cash_usd)
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                try:
                    row = await conn.fetchrow(
                        """
                        INSERT INTO portfolios (user_id, name, opening_cash_ils, opening_cash_usd)
                        VALUES ($1, $2, $3, $4)
                        RETURNING *
                        """,
                        *args,
                    )
                except asyncpg.UniqueViolationError as exc:
                    raise ValueError("duplicate_name") from exc
                return self._row_to_portfolio(row)

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            try:
                cursor = await db.execute(
                    """
                    INSERT INTO portfolios (user_id, name, opening_cash_ils, opening_cash_usd)
                    VALUES (?, ?, ?, ?)
                    """,
                    args,
                )
                await db.commit()
            except aiosqlite.IntegrityError as exc:
                raise ValueError("duplicate_name") from exc
            row = await (
                await db.execute("SELECT * FROM portfolios WHERE id = ?", (cursor.lastrowid,))
            ).fetchone()
            return self._row_to_portfolio(row)

    async def get_portfolios(self, user_id: int) -> list[Portfolio]:
        query = "SELECT * FROM portfolios WHERE user_id = ? ORDER BY id"
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                rows = await conn.fetch(self._sql(query, True), user_id)
                return [self._row_to_portfolio(r) for r in rows]

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            rows = await (
                await db.execute(self._sql(query, False), (user_id,))
            ).fetchall()
            return [self._row_to_portfolio(r) for r in rows]

    async def get_portfolio(self, portfolio_id: int, user_id: int) -> Portfolio | None:
        query = "SELECT * FROM portfolios WHERE id = ? AND user_id = ?"
        args = (portfolio_id, user_id)
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                row = await conn.fetchrow(self._sql(query, True), *args)
                return self._row_to_portfolio(row) if row else None

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            row = await (
                await db.execute(self._sql(query, False), args)
            ).fetchone()
            return self._row_to_portfolio(row) if row else None

    async def rename_portfolio(self, portfolio_id: int, user_id: int, name: str) -> None:
        query = "UPDATE portfolios SET name = ? WHERE id = ? AND user_id = ?"
        args = (name.strip(), portfolio_id, user_id)
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                try:
                    await conn.execute(self._sql(query, True), *args)
                except asyncpg.UniqueViolationError as exc:
                    raise ValueError("duplicate_name") from exc
            return

        async with aiosqlite.connect(self.db_path) as db:
            try:
                await db.execute(self._sql(query, False), args)
                await db.commit()
            except aiosqlite.IntegrityError as exc:
                raise ValueError("duplicate_name") from exc

    async def update_portfolio_opening_cash(
        self,
        portfolio_id: int,
        user_id: int,
        opening_cash_ils: float,
        opening_cash_usd: float,
    ) -> bool:
        query = """
            UPDATE portfolios
            SET opening_cash_ils = ?, opening_cash_usd = ?
            WHERE id = ? AND user_id = ?
        """
        args = (opening_cash_ils, opening_cash_usd, portfolio_id, user_id)
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                result = await conn.execute(self._sql(query, True), *args)
                return result.endswith("1")

        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(self._sql(query, False), args)
            await db.commit()
            return cursor.rowcount > 0

    async def delete_portfolio(self, portfolio_id: int, user_id: int) -> bool:
        query = "DELETE FROM portfolios WHERE id = ? AND user_id = ?"
        args = (portfolio_id, user_id)
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                result = await conn.execute(self._sql(query, True), *args)
                return result.endswith("1")

        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(self._sql(query, False), args)
            await db.commit()
            return cursor.rowcount > 0

    async def update_portfolio_commission(
        self,
        portfolio_id: int,
        user_id: int,
        *,
        commission_min_usd: float,
        commission_min_ils: float,
        commission_extra_type: str,
        commission_extra_value: float,
    ) -> bool:
        query = """
            UPDATE portfolios SET
                commission_min_usd = ?,
                commission_min_ils = ?,
                commission_extra_type = ?,
                commission_extra_value = ?
            WHERE id = ? AND user_id = ?
        """
        args = (
            commission_min_usd,
            commission_min_ils,
            commission_extra_type,
            commission_extra_value,
            portfolio_id,
            user_id,
        )
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                result = await conn.execute(self._sql(query, True), *args)
                return result.endswith("1")

        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(self._sql(query, False), args)
            await db.commit()
            return cursor.rowcount > 0

    async def recalculate_portfolio_commissions(self, portfolio_id: int, user_id: int) -> int:
        from src.portfolio.commission import calc_trade_commission

        portfolio = await self.get_portfolio(portfolio_id, user_id)
        if not portfolio:
            return 0
        trades = await self.get_trades(portfolio_id)
        updated = 0
        for trade in trades:
            if trade.asset_type != "stock" or trade.action not in ("buy", "sell"):
                continue
            new_commission = calc_trade_commission(
                portfolio, trade.quantity, trade.price, trade.currency
            )
            if abs(new_commission - trade.commission) > 1e-9:
                ok = await self.update_trade(
                    trade.id, user_id, commission=new_commission
                )
                if ok:
                    updated += 1
        return updated

    async def add_trade(
        self,
        portfolio_id: int,
        symbol: str,
        market: str,
        asset_type: str,
        action: str,
        quantity: float,
        price: float,
        currency: str,
        commission: float,
        note: str | None = None,
        timestamp: str | None = None,
        funding_currency: str | None = None,
    ) -> Trade:
        base_args = (
            portfolio_id,
            symbol.upper(),
            market,
            asset_type,
            action,
            quantity,
            price,
            currency,
            commission,
            note,
            funding_currency,
        )
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                if timestamp:
                    row = await conn.fetchrow(
                        """
                        INSERT INTO trades
                        (portfolio_id, symbol, market, asset_type, action, quantity, price, currency, commission, note, funding_currency, timestamp)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
                        RETURNING *
                        """,
                        *base_args,
                        self._coerce_timestamp(timestamp),
                    )
                else:
                    row = await conn.fetchrow(
                        """
                        INSERT INTO trades
                        (portfolio_id, symbol, market, asset_type, action, quantity, price, currency, commission, note, funding_currency)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
                        RETURNING *
                        """,
                        *base_args,
                    )
                return self._row_to_trade(row)

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            if timestamp:
                cursor = await db.execute(
                    """
                    INSERT INTO trades
                    (portfolio_id, symbol, market, asset_type, action, quantity, price, currency, commission, note, funding_currency, timestamp)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (*base_args, timestamp),
                )
            else:
                cursor = await db.execute(
                    """
                    INSERT INTO trades
                    (portfolio_id, symbol, market, asset_type, action, quantity, price, currency, commission, note, funding_currency)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    base_args,
                )
            await db.commit()
            row = await (
                await db.execute("SELECT * FROM trades WHERE id = ?", (cursor.lastrowid,))
            ).fetchone()
            return self._row_to_trade(row)

    async def add_cash_deposit(
        self,
        portfolio_id: int,
        currency: str,
        amount: float,
        timestamp: str | None = None,
        note: str | None = None,
    ) -> Trade:
        return await self.add_trade(
            portfolio_id=portfolio_id,
            symbol="CASH",
            market="CASH",
            asset_type="cash",
            action="deposit",
            quantity=amount,
            price=1.0,
            currency=currency,
            commission=0.0,
            note=note or "deposit",
            timestamp=timestamp,
        )

    async def add_cash_withdrawal(
        self,
        portfolio_id: int,
        currency: str,
        amount: float,
        timestamp: str | None = None,
        note: str | None = None,
    ) -> Trade:
        return await self.add_trade(
            portfolio_id=portfolio_id,
            symbol="CASH",
            market="CASH",
            asset_type="cash",
            action="withdraw",
            quantity=amount,
            price=1.0,
            currency=currency,
            commission=0.0,
            note=note or "withdraw",
            timestamp=timestamp,
        )

    async def get_trade(self, trade_id: int, user_id: int) -> Trade | None:
        query = """
            SELECT t.* FROM trades t
            JOIN portfolios p ON p.id = t.portfolio_id
            WHERE t.id = ? AND p.user_id = ?
        """
        args = (trade_id, user_id)
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                row = await conn.fetchrow(self._sql(query, True), *args)
                return self._row_to_trade(row) if row else None

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            row = await (
                await db.execute(self._sql(query, False), args)
            ).fetchone()
            return self._row_to_trade(row) if row else None

    async def delete_trade(self, trade_id: int, user_id: int) -> bool:
        query = """
            DELETE FROM trades
            WHERE id = ? AND portfolio_id IN (
                SELECT id FROM portfolios WHERE user_id = ?
            )
        """
        args = (trade_id, user_id)
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                result = await conn.execute(self._sql(query, True), *args)
                return result.endswith("1")

        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(self._sql(query, False), args)
            await db.commit()
            return cursor.rowcount > 0

    async def delete_portfolio_trades(self, portfolio_id: int, user_id: int) -> int:
        query = """
            DELETE FROM trades
            WHERE portfolio_id = ? AND portfolio_id IN (
                SELECT id FROM portfolios WHERE user_id = ?
            )
        """
        args = (portfolio_id, user_id)
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                result = await conn.execute(self._sql(query, True), *args)
                return int(result.split()[-1]) if result else 0

        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(self._sql(query, False), args)
            await db.commit()
            return cursor.rowcount

    async def update_trade(
        self,
        trade_id: int,
        user_id: int,
        *,
        quantity: float | None = None,
        price: float | None = None,
        commission: float | None = None,
        timestamp: str | None = None,
        note: Any = _UNSET,
        funding_currency: Any = _UNSET,
    ) -> bool:
        trade = await self.get_trade(trade_id, user_id)
        if not trade:
            return False

        updates: dict[str, Any] = {}
        if quantity is not None:
            updates["quantity"] = quantity
        if price is not None:
            updates["price"] = price
        if commission is not None:
            updates["commission"] = commission
        if timestamp is not None:
            updates["timestamp"] = (
                self._coerce_timestamp(timestamp) if self._postgres else timestamp
            )
        if note is not _UNSET:
            updates["note"] = note
        if funding_currency is not _UNSET:
            updates["funding_currency"] = funding_currency
        if not updates:
            return True

        set_clause = ", ".join(f"{column} = ?" for column in updates)
        query = f"UPDATE trades SET {set_clause} WHERE id = ?"
        args = (*updates.values(), trade_id)
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                result = await conn.execute(self._sql(query, True), *args)
                return result.endswith("1")

        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(self._sql(query, False), args)
            await db.commit()
            return cursor.rowcount > 0

    async def get_trades(self, portfolio_id: int) -> list[Trade]:
        query = "SELECT * FROM trades WHERE portfolio_id = ? ORDER BY timestamp, id"
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                rows = await conn.fetch(self._sql(query, True), portfolio_id)
                return [self._row_to_trade(r) for r in rows]

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            rows = await (
                await db.execute(self._sql(query, False), (portfolio_id,))
            ).fetchall()
            return [self._row_to_trade(r) for r in rows]

    async def get_trades_for_symbol(self, portfolio_id: int, symbol: str) -> list[Trade]:
        query = """
            SELECT * FROM trades
            WHERE portfolio_id = ? AND symbol = ?
            ORDER BY timestamp, id
        """
        args = (portfolio_id, symbol.upper())
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                rows = await conn.fetch(self._sql(query, True), *args)
                return [self._row_to_trade(r) for r in rows]

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            rows = await (
                await db.execute(self._sql(query, False), args)
            ).fetchall()
            return [self._row_to_trade(r) for r in rows]

    async def get_holdings(
        self, portfolio_id: int, trades: list[Trade] | None = None
    ) -> list[Holding]:
        if trades is None:
            trades = await self.get_trades(portfolio_id)
        buckets: dict[tuple[str, str, str, str], dict] = {}
        for trade in trades:
            if trade.asset_type == "cash":
                continue
            key = (trade.symbol, trade.market, trade.asset_type, trade.currency)
            if key not in buckets:
                buckets[key] = {
                    "quantity": 0.0,
                    "total_cost": 0.0,
                    "trade_count": 0,
                }
            bucket = buckets[key]
            bucket["trade_count"] += 1
            if trade.action == "buy":
                bucket["total_cost"] += trade.quantity * trade.price + trade.commission
                bucket["quantity"] += trade.quantity
            elif trade.action == "sell":
                if bucket["quantity"] <= 0:
                    continue
                avg = bucket["total_cost"] / bucket["quantity"]
                bucket["quantity"] -= trade.quantity
                bucket["total_cost"] -= avg * trade.quantity
        holdings: list[Holding] = []
        for (symbol, market, asset_type, currency), bucket in buckets.items():
            qty = bucket["quantity"]
            if qty <= 1e-9:
                continue
            holdings.append(
                Holding(
                    symbol=symbol,
                    market=market,
                    asset_type=asset_type,
                    quantity=qty,
                    avg_cost=bucket["total_cost"] / qty,
                    currency=currency,
                    trade_count=bucket["trade_count"],
                )
            )
        return holdings

    async def get_cash_balances(
        self, portfolio_id: int, trades: list[Trade] | None = None
    ) -> tuple[float, float]:
        portfolio = await self._get_portfolio_raw(portfolio_id)
        if not portfolio:
            return 0.0, 0.0
        ils = float(portfolio["opening_cash_ils"])
        usd = float(portfolio["opening_cash_usd"])
        if trades is None:
            trades = await self.get_trades(portfolio_id)
        rate = await self._funding_rate(trades)
        for trade in trades:
            if trade.asset_type == "cash":
                if trade.action == "deposit":
                    if trade.cash_currency == "ILS":
                        ils += trade.quantity
                    else:
                        usd += trade.quantity
                elif trade.action == "withdraw":
                    if trade.cash_currency == "ILS":
                        ils -= trade.quantity
                    else:
                        usd -= trade.quantity
                continue
            gross = trade.quantity * trade.price
            delta = 0.0
            if trade.action == "buy":
                delta = -(gross + trade.commission)
            elif trade.action in ("sell", "dividend"):
                delta = gross - trade.commission
            else:
                continue
            if rate is not None:
                bucket, delta = funding_delta(
                    trade.currency, trade.funding_currency, delta, trade.timestamp[:10], rate
                )
            else:
                bucket = "ILS" if trade.currency == "ILS" else "USD"
            if bucket == "ILS":
                ils += delta
            else:
                usd += delta
        return ils, usd

    async def _funding_rate(
        self, trades: list[Trade]
    ) -> Callable[[str], float | None] | None:
        """USD/ILS rate lookup when any trade is funded cross-currency."""
        if not self.fx_provider:
            return None
        funded = [
            t
            for t in trades
            if t.asset_type != "cash"
            and t.funding_currency
            and t.funding_currency != t.currency
        ]
        if not funded:
            return None
        start = min(t.timestamp[:10] for t in funded)
        history = await self.fx_provider(start)
        if not history:
            logger.warning("funding_currency set but no USD/ILS history available")
            return None
        return fx_rate_on(history)

    async def get_all_users(self) -> list[User]:
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                rows = await conn.fetch("SELECT * FROM users")
                return [self._row_to_user(r) for r in rows]

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            rows = await (await db.execute("SELECT * FROM users")).fetchall()
            return [self._row_to_user(r) for r in rows]

    async def get_all_portfolios(self) -> list[Portfolio]:
        query = "SELECT * FROM portfolios ORDER BY user_id, id"
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                rows = await conn.fetch(query)
                return [self._row_to_portfolio(r) for r in rows]

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            rows = await (await db.execute(query)).fetchall()
            return [self._row_to_portfolio(r) for r in rows]

    async def get_admin_db_stats(self) -> AdminDbStats:
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                return await self._fetch_admin_db_stats_postgres(conn)

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            return await self._fetch_admin_db_stats_sqlite(db)

    async def _fetch_admin_db_stats_postgres(self, conn: asyncpg.Connection) -> AdminDbStats:
        row = await conn.fetchrow(
            """
            SELECT
                COUNT(*) AS total_users,
                COUNT(*) FILTER (WHERE onboarding_completed) AS onboarded_users,
                COUNT(*) FILTER (WHERE language = 'he') AS users_he,
                COUNT(*) FILTER (WHERE language = 'en') AS users_en,
                COUNT(*) FILTER (WHERE created_at >= NOW() - INTERVAL '7 days') AS new_users_7d,
                COUNT(*) FILTER (WHERE created_at >= NOW() - INTERVAL '30 days') AS new_users_30d
            FROM users
            """
        )
        pf = await conn.fetchrow(
            """
            SELECT
                COUNT(*) AS total_portfolios,
                COUNT(DISTINCT user_id) AS users_with_portfolio
            FROM portfolios
            """
        )
        tr = await conn.fetchrow("SELECT COUNT(*) AS total_trades FROM trades")
        wl = await conn.fetchrow(
            """
            SELECT
                COUNT(*) AS total_watchlist_items,
                COUNT(DISTINCT user_id) AS users_with_watchlist
            FROM watchlist
            """
        )
        al = await conn.fetchrow(
            """
            SELECT
                COUNT(*) AS total_alerts,
                COUNT(*) FILTER (WHERE enabled) AS enabled_alerts
            FROM alert_rules
            """
        )
        watch_rows = await conn.fetch(
            """
            SELECT symbol, market, COUNT(DISTINCT user_id) AS user_count
            FROM watchlist
            GROUP BY symbol, market
            ORDER BY user_count DESC, symbol
            LIMIT 5
            """
        )
        trade_rows = await conn.fetch(
            """
            SELECT symbol, market, COUNT(*) AS trade_count
            FROM trades
            WHERE asset_type != 'cash'
            GROUP BY symbol, market
            ORDER BY trade_count DESC, symbol
            LIMIT 5
            """
        )
        return AdminDbStats(
            total_users=row["total_users"],
            onboarded_users=row["onboarded_users"],
            users_he=row["users_he"],
            users_en=row["users_en"],
            new_users_7d=row["new_users_7d"],
            new_users_30d=row["new_users_30d"],
            total_portfolios=pf["total_portfolios"],
            users_with_portfolio=pf["users_with_portfolio"],
            total_trades=tr["total_trades"],
            total_watchlist_items=wl["total_watchlist_items"],
            users_with_watchlist=wl["users_with_watchlist"],
            total_alerts=al["total_alerts"],
            enabled_alerts=al["enabled_alerts"],
            top_watchlist=[(r["symbol"], r["market"], r["user_count"]) for r in watch_rows],
            top_traded=[(r["symbol"], r["market"], r["trade_count"]) for r in trade_rows],
        )

    async def _fetch_admin_db_stats_sqlite(self, db: aiosqlite.Connection) -> AdminDbStats:
        row = await (
            await db.execute(
                """
                SELECT
                    COUNT(*) AS total_users,
                    SUM(CASE WHEN onboarding_completed = 1 THEN 1 ELSE 0 END) AS onboarded_users,
                    SUM(CASE WHEN language = 'he' THEN 1 ELSE 0 END) AS users_he,
                    SUM(CASE WHEN language = 'en' THEN 1 ELSE 0 END) AS users_en,
                    SUM(CASE WHEN created_at >= datetime('now', '-7 days') THEN 1 ELSE 0 END) AS new_users_7d,
                    SUM(CASE WHEN created_at >= datetime('now', '-30 days') THEN 1 ELSE 0 END) AS new_users_30d
                FROM users
                """
            )
        ).fetchone()
        pf = await (
            await db.execute(
                """
                SELECT
                    COUNT(*) AS total_portfolios,
                    COUNT(DISTINCT user_id) AS users_with_portfolio
                FROM portfolios
                """
            )
        ).fetchone()
        tr = await (await db.execute("SELECT COUNT(*) AS total_trades FROM trades")).fetchone()
        wl = await (
            await db.execute(
                """
                SELECT
                    COUNT(*) AS total_watchlist_items,
                    COUNT(DISTINCT user_id) AS users_with_watchlist
                FROM watchlist
                """
            )
        ).fetchone()
        al = await (
            await db.execute(
                """
                SELECT
                    COUNT(*) AS total_alerts,
                    SUM(CASE WHEN enabled = 1 THEN 1 ELSE 0 END) AS enabled_alerts
                FROM alert_rules
                """
            )
        ).fetchone()
        watch_rows = await (
            await db.execute(
                """
                SELECT symbol, market, COUNT(DISTINCT user_id) AS user_count
                FROM watchlist
                GROUP BY symbol, market
                ORDER BY user_count DESC, symbol
                LIMIT 5
                """
            )
        ).fetchall()
        trade_rows = await (
            await db.execute(
                """
                SELECT symbol, market, COUNT(*) AS trade_count
                FROM trades
                WHERE asset_type != 'cash'
                GROUP BY symbol, market
                ORDER BY trade_count DESC, symbol
                LIMIT 5
                """
            )
        ).fetchall()
        return AdminDbStats(
            total_users=row["total_users"],
            onboarded_users=row["onboarded_users"],
            users_he=row["users_he"],
            users_en=row["users_en"],
            new_users_7d=row["new_users_7d"],
            new_users_30d=row["new_users_30d"],
            total_portfolios=pf["total_portfolios"],
            users_with_portfolio=pf["users_with_portfolio"],
            total_trades=tr["total_trades"],
            total_watchlist_items=wl["total_watchlist_items"],
            users_with_watchlist=wl["users_with_watchlist"],
            total_alerts=al["total_alerts"],
            enabled_alerts=al["enabled_alerts"],
            top_watchlist=[(r["symbol"], r["market"], r["user_count"]) for r in watch_rows],
            top_traded=[(r["symbol"], r["market"], r["trade_count"]) for r in trade_rows],
        )

    async def add_watchlist_item(self, user_id: int, symbol: str, market: str) -> WatchlistItem:
        args = (user_id, symbol.upper(), market)
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    INSERT INTO watchlist (user_id, symbol, market)
                    VALUES ($1, $2, $3)
                    RETURNING *
                    """,
                    *args,
                )
                return WatchlistItem(
                    id=row["id"],
                    user_id=row["user_id"],
                    symbol=row["symbol"],
                    market=row["market"],
                    added_at=self._text(row["added_at"]),
                )

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                "INSERT INTO watchlist (user_id, symbol, market) VALUES (?, ?, ?)",
                args,
            )
            await db.commit()
            row = await (
                await db.execute("SELECT * FROM watchlist WHERE id = ?", (cursor.lastrowid,))
            ).fetchone()
            return WatchlistItem(
                id=row["id"],
                user_id=row["user_id"],
                symbol=row["symbol"],
                market=row["market"],
                added_at=row["added_at"],
            )

    async def get_push_subscriptions(self, user_id: int) -> list[dict[str, Any]]:
        """Browser push endpoints the web app registered for this user (subscription_info shape)."""
        query = "SELECT endpoint, p256dh, auth FROM push_subscriptions WHERE user_id = ?"
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                rows = await conn.fetch(self._sql(query, True), user_id)
        else:
            async with aiosqlite.connect(self.db_path) as db:
                db.row_factory = aiosqlite.Row
                rows = await (await db.execute(query, (user_id,))).fetchall()
        return [{"endpoint": r["endpoint"], "keys": {"p256dh": r["p256dh"], "auth": r["auth"]}} for r in rows]

    async def delete_push_subscription(self, endpoint: str) -> None:
        query = "DELETE FROM push_subscriptions WHERE endpoint = ?"
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                await conn.execute(self._sql(query, True), endpoint)
            return
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(query, (endpoint,))
            await db.commit()

    async def get_watchlist(self, user_id: int) -> list[WatchlistItem]:
        query = "SELECT * FROM watchlist WHERE user_id = ? ORDER BY symbol"
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                rows = await conn.fetch(self._sql(query, True), user_id)
                return [
                    WatchlistItem(
                        id=r["id"],
                        user_id=r["user_id"],
                        symbol=r["symbol"],
                        market=r["market"],
                        added_at=self._text(r["added_at"]),
                    )
                    for r in rows
                ]

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            rows = await (
                await db.execute(self._sql(query, False), (user_id,))
            ).fetchall()
            return [
                WatchlistItem(
                    id=r["id"],
                    user_id=r["user_id"],
                    symbol=r["symbol"],
                    market=r["market"],
                    added_at=r["added_at"],
                )
                for r in rows
            ]

    async def remove_watchlist_item(self, item_id: int, user_id: int) -> bool:
        query = "DELETE FROM watchlist WHERE id = ? AND user_id = ?"
        args = (item_id, user_id)
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                result = await conn.execute(self._sql(query, True), *args)
                return result.endswith("1")

        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(self._sql(query, False), args)
            await db.commit()
            return cursor.rowcount > 0

    async def add_alert_rule(
        self,
        user_id: int,
        scope: str,
        alert_type: str,
        config: dict,
        enabled: bool = True,
    ) -> AlertRule:
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    INSERT INTO alert_rules (user_id, scope, alert_type, config, enabled)
                    VALUES ($1, $2, $3, $4::jsonb, $5)
                    RETURNING *
                    """,
                    user_id,
                    scope,
                    alert_type,
                    json.dumps(config),
                    enabled,
                )
                return self._row_to_alert_rule(row)

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                """
                INSERT INTO alert_rules (user_id, scope, alert_type, config, enabled)
                VALUES (?, ?, ?, ?, ?)
                """,
                (user_id, scope, alert_type, json.dumps(config), int(enabled)),
            )
            await db.commit()
            row = await (
                await db.execute("SELECT * FROM alert_rules WHERE id = ?", (cursor.lastrowid,))
            ).fetchone()
            return self._row_to_alert_rule(row)

    async def get_alert_rules(self, user_id: int) -> list[AlertRule]:
        query = "SELECT * FROM alert_rules WHERE user_id = ? ORDER BY id"
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                rows = await conn.fetch(self._sql(query, True), user_id)
                return [self._row_to_alert_rule(r) for r in rows]

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            rows = await (
                await db.execute(self._sql(query, False), (user_id,))
            ).fetchall()
            return [self._row_to_alert_rule(r) for r in rows]

    async def delete_alert_rule(self, rule_id: int, user_id: int) -> bool:
        query = "DELETE FROM alert_rules WHERE id = ? AND user_id = ?"
        args = (rule_id, user_id)
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                result = await conn.execute(self._sql(query, True), *args)
                return result.endswith("1")

        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(self._sql(query, False), args)
            await db.commit()
            return cursor.rowcount > 0

    async def was_alert_sent_today(self, user_id: int, alert_key: str, today: str) -> bool:
        query = "SELECT last_sent_date FROM alert_state WHERE user_id = ? AND alert_key = ?"
        args = (user_id, alert_key)
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                row = await conn.fetchrow(self._sql(query, True), *args)
                # asyncpg returns last_sent_date as datetime.date — compare as str
                return bool(row and str(row["last_sent_date"])[:10] == today)

        async with aiosqlite.connect(self.db_path) as db:
            row = await (
                await db.execute(self._sql(query, False), args)
            ).fetchone()
            return bool(row and row[0] == today)

    async def dividend_applied_near(
        self,
        user_id: int,
        portfolio_id: int,
        symbol: str,
        amount_s: str,
        ex_date: str,
        window_days: int = 7,
    ) -> bool:
        """True when a div_applied marker exists for the same portfolio+symbol+amount
        within `window_days` of `ex_date`. Absorbs source ex-date jitter (Yahoo
        republishing a dividend a day or two off) without double-counting cash."""
        query = "SELECT alert_key FROM alert_state WHERE user_id = ? AND alert_key LIKE ?"
        prefix = f"div_applied:{portfolio_id}:{symbol.upper()}:%"
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                rows = await conn.fetch(self._sql(query, True), user_id, prefix)
                keys = [r["alert_key"] for r in rows]
        else:
            async with aiosqlite.connect(self.db_path) as db:
                rows = await (
                    await db.execute(self._sql(query, False), (user_id, prefix))
                ).fetchall()
                keys = [r[0] for r in rows]
        try:
            target = datetime.strptime(ex_date, "%Y-%m-%d").date()
        except ValueError:
            return False
        for key in keys:
            parts = key.split(":")
            if len(parts) != 5 or parts[4] != amount_s:
                continue
            try:
                recorded = datetime.strptime(parts[3], "%Y-%m-%d").date()
            except ValueError:
                continue
            if abs((recorded - target).days) <= window_days:
                return True
        return False

    async def was_alert_recorded(self, user_id: int, alert_key: str) -> bool:
        query = "SELECT 1 FROM alert_state WHERE user_id = ? AND alert_key = ?"
        args = (user_id, alert_key)
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                row = await conn.fetchrow(self._sql(query, True), *args)
                return row is not None

        async with aiosqlite.connect(self.db_path) as db:
            row = await (
                await db.execute(self._sql(query, False), args)
            ).fetchone()
            return row is not None

    async def mark_alert_sent(self, user_id: int, alert_key: str, today: str) -> None:
        query = """
            INSERT INTO alert_state (user_id, alert_key, last_sent_date)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id, alert_key) DO UPDATE SET last_sent_date = excluded.last_sent_date
        """
        args = (user_id, alert_key, today)
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO alert_state (user_id, alert_key, last_sent_date)
                    VALUES ($1, $2, $3)
                    ON CONFLICT (user_id, alert_key)
                    DO UPDATE SET last_sent_date = EXCLUDED.last_sent_date
                    """,
                    *args,
                )
            return

        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(self._sql(query, False), args)
            await db.commit()

    async def get_open_orders(self, user_id: int) -> list[PendingOrder]:
        query = "SELECT * FROM pending_orders WHERE user_id = ? AND status = 'open' ORDER BY id"
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                rows = await conn.fetch(self._sql(query, True), user_id)
                return [self._row_to_pending_order(r) for r in rows]

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            rows = await (
                await db.execute(self._sql(query, False), (user_id,))
            ).fetchall()
            return [self._row_to_pending_order(r) for r in rows]

    async def adjust_open_orders_for_split(self, portfolio_id: int, symbol: str, ratio: float) -> int:
        """Scale open pending orders through a split: quantity × ratio, limit_price ÷ ratio."""
        query = (
            "UPDATE pending_orders SET quantity = quantity * ?, limit_price = limit_price / ? "
            "WHERE portfolio_id = ? AND symbol = ? AND status = 'open'"
        )
        args = (ratio, ratio, portfolio_id, symbol.upper())
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                result = await conn.execute(self._sql(query, True), *args)
                return int(str(result).split()[-1])

        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(self._sql(query, False), args)
            await db.commit()
            return cursor.rowcount

    async def resolve_pending_order(self, order_id: int, status: str, trade_id: int | None = None) -> bool:
        """Flip an open order to a terminal status. False when already resolved (e.g. by the web app)."""
        now_sql = "NOW()" if self._postgres else "datetime('now')"
        query = (
            f"UPDATE pending_orders SET status = ?, resolved_at = {now_sql}, executed_trade_id = ? "
            "WHERE id = ? AND status = 'open'"
        )
        args = (status, trade_id, order_id)
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                result = await conn.execute(self._sql(query, True), *args)
                return result.endswith("1")

        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(self._sql(query, False), args)
            await db.commit()
            return cursor.rowcount > 0

    async def execute_pending_order(
        self, order: PendingOrder, price: float, commission: float, note: str
    ) -> Trade | None:
        """Claim an open order and insert its fill trade in one transaction.

        Returns None when the order was already resolved (e.g. the web app filled it first), so
        a race between the bot sweep and the web page never produces two trades.
        """
        claim = "UPDATE pending_orders SET status = 'executed', resolved_at = {now} WHERE id = ? AND status = 'open'"
        insert = (
            "INSERT INTO trades (portfolio_id, symbol, market, asset_type, action, quantity, price, currency, commission, note) "
            "VALUES (?, ?, ?, 'stock', ?, ?, ?, ?, ?, ?)"
        )
        args = (
            order.portfolio_id, order.symbol.upper(), order.market, order.action,
            order.quantity, price, order.currency, commission, note,
        )
        link = "UPDATE pending_orders SET executed_trade_id = ? WHERE id = ?"
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                async with conn.transaction():
                    result = await conn.execute(self._sql(claim.format(now="NOW()"), True), order.id)
                    if not result.endswith("1"):
                        return None
                    row = await conn.fetchrow(self._sql(insert + " RETURNING *", True), *args)
                    await conn.execute(self._sql(link, True), row["id"], order.id)
                    return self._row_to_trade(row)

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            await db.execute("BEGIN IMMEDIATE")
            cursor = await db.execute(claim.format(now="datetime('now')"), (order.id,))
            if cursor.rowcount == 0:
                await db.rollback()
                return None
            cursor = await db.execute(insert, args)
            trade_id = cursor.lastrowid
            await db.execute(link, (trade_id, order.id))
            await db.commit()
            row = await (await db.execute("SELECT * FROM trades WHERE id = ?", (trade_id,))).fetchone()
            return self._row_to_trade(row)

    async def upsert_portfolio_snapshot(self, portfolio_id: int, day: str, total_ils: float) -> None:
        """Daily portfolio value point, for the web value-over-time chart."""
        query = """
            INSERT INTO portfolio_snapshots (portfolio_id, date, total_ils)
            VALUES (?, ?, ?)
            ON CONFLICT (portfolio_id, date) DO UPDATE SET total_ils = excluded.total_ils
        """
        args = (portfolio_id, day, total_ils)
        if self._postgres:
            assert self._pool is not None
            from datetime import date as _date
            async with self._pool.acquire() as conn:
                await conn.execute(self._sql(query, True), portfolio_id, _date.fromisoformat(day), total_ils)
            return

        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT INTO portfolio_snapshots (portfolio_id, date, total_ils)
                VALUES (?, ?, ?)
                ON CONFLICT (portfolio_id, date) DO UPDATE SET total_ils = excluded.total_ils
                """,
                args,
            )
            await db.commit()

    async def _get_portfolio_raw(self, portfolio_id: int) -> Mapping[str, Any] | None:
        query = "SELECT * FROM portfolios WHERE id = ?"
        if self._postgres:
            assert self._pool is not None
            async with self._pool.acquire() as conn:
                row = await conn.fetchrow(self._sql(query, True), portfolio_id)
                return row

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            return await (
                await db.execute(self._sql(query, False), (portfolio_id,))
            ).fetchone()

    @staticmethod
    def _row_to_user(row: Mapping[str, Any]) -> User:
        return User(
            telegram_id=row["telegram_id"],
            language=row["language"],
            onboarding_completed=bool(row["onboarding_completed"]),
            default_commission=row["default_commission"],
            default_commission_currency=row["default_commission_currency"],
            report_morning=row["report_morning"],
            report_evening=row["report_evening"],
            mover_threshold_pct=row["mover_threshold_pct"],
            last_portfolio_id=row["last_portfolio_id"],
        )

    @staticmethod
    def _row_to_portfolio(row: Mapping[str, Any]) -> Portfolio:
        return Portfolio(
            id=row["id"],
            user_id=row["user_id"],
            name=row["name"],
            opening_cash_ils=row["opening_cash_ils"],
            opening_cash_usd=row["opening_cash_usd"],
            commission_min_usd=row["commission_min_usd"],
            commission_min_ils=row["commission_min_ils"],
            commission_extra_type=row["commission_extra_type"],
            commission_extra_value=row["commission_extra_value"],
            opened_at=Repository._text(row["opened_at"]),
        )

    @staticmethod
    def _row_to_trade(row: Mapping[str, Any]) -> Trade:
        return Trade(
            id=row["id"],
            portfolio_id=row["portfolio_id"],
            symbol=row["symbol"],
            market=row["market"],
            asset_type=row["asset_type"],
            action=row["action"],
            quantity=row["quantity"],
            price=row["price"],
            currency=row["currency"],
            commission=row["commission"],
            timestamp=Repository._text(row["timestamp"]),
            note=row["note"],
            funding_currency=row.get("funding_currency"),
        )

    @staticmethod
    def _row_to_pending_order(row: Mapping[str, Any]) -> PendingOrder:
        return PendingOrder(
            id=row["id"],
            user_id=row["user_id"],
            portfolio_id=row["portfolio_id"],
            symbol=row["symbol"],
            market=row["market"],
            action=row["action"],
            quantity=row["quantity"],
            limit_price=row["limit_price"],
            currency=row["currency"],
            expires_on=str(row["expires_on"]),
            status=row["status"],
            executed_trade_id=row["executed_trade_id"],
        )

    @staticmethod
    def _row_to_alert_rule(row: Mapping[str, Any]) -> AlertRule:
        config = row["config"]
        if isinstance(config, str):
            config = json.loads(config)
        return AlertRule(
            id=row["id"],
            user_id=row["user_id"],
            scope=row["scope"],
            alert_type=row["alert_type"],
            config=config,
            enabled=bool(row["enabled"]),
        )
