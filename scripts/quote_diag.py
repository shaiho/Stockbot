"""Print per-holding quote fields the daily-change calc consumes, to diff web vs bot.

Usage (repo root, venv active): python scripts/quote_diag.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.db.repository import Repository  # noqa: E402
from src.market.prices import PriceProvider  # noqa: E402


async def main() -> None:
    repo = Repository()
    await repo.init()
    prices = PriceProvider()
    try:
        fx = await prices.get_usd_ils()
        print(f"fx usd_ils = {fx}")
        for user in await repo.get_all_users():
            if not user.onboarding_completed:
                continue
            for p in await repo.get_portfolios(user.telegram_id):
                print(f"\n== {p.name} (#{p.id}) ==")
                for h in await repo.get_holdings(p.id):
                    if h.quantity <= 1e-9:
                        continue
                    q = await prices.get_quote(h.symbol, h.market)
                    if not q:
                        print(f"  {h.symbol:8s} {h.market} qty={h.quantity:g}  QUOTE=None")
                        continue
                    print(
                        f"  {h.symbol:8s} {h.market} qty={h.quantity:g} cur={h.currency} "
                        f"price={q.price} prev={q.previous_close} session={q.session} "
                        f"reg={q.regular_market_price} pre={q.pre_market_price} "
                        f"post={q.after_hours_price} td={q.trade_date}"
                    )
    finally:
        await repo.close()


if __name__ == "__main__":
    asyncio.run(main())
