"""Manually apply a stock/reverse split to every portfolio holding the symbol.

Same path as the Telegram "apply split" button: rescales quantity/price on all
buy/sell trades, tags them with the split marker, rescales open pending orders,
and records the event alert keys so scheduled scans never prompt or re-apply.

Usage (repo root, venv active):
    python scripts/apply_split_fix.py SNXX US 8 1 --date 2026-12-08
"""

from __future__ import annotations

import asyncio
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.db.repository import Repository  # noqa: E402
from src.market.splits import split_already_applied, split_event_key  # noqa: E402
from src.portfolio.corporate_actions import (  # noqa: E402
    apply_stock_split,
    format_split_label,
    tag_split_date,
)


async def main() -> None:
    if len(sys.argv) < 5:
        sys.exit("usage: apply_split_fix.py SYMBOL MARKET FROM_FACTOR TO_FACTOR [--date YYYY-MM-DD]")
    symbol, market = sys.argv[1].upper(), sys.argv[2].upper()
    from_f, to_f = float(sys.argv[3]), float(sys.argv[4])
    event_date = (
        sys.argv[sys.argv.index("--date") + 1] if "--date" in sys.argv else date.today().isoformat()
    )

    ratio = to_f / from_f
    factor_variants = {(from_f, to_f), (1.0, round(ratio, 6)), (round(1 / ratio, 6), 1.0)}

    repo = Repository()
    await repo.init()
    try:
        for user in await repo.get_all_users():
            touched = False
            for portfolio in await repo.get_portfolios(user.telegram_id):
                holding = next(
                    (
                        h
                        for h in await repo.get_holdings(portfolio.id)
                        if h.symbol.upper() == symbol and h.market == market and h.quantity > 1e-9
                    ),
                    None,
                )
                if not holding:
                    continue
                if await split_already_applied(repo, portfolio.id, symbol, from_f, to_f):
                    n = await tag_split_date(
                        repo, user.telegram_id, portfolio.id, symbol, from_f, to_f, event_date
                    )
                    print(
                        f"[skip] {symbol} already split-adjusted in {portfolio.name} "
                        f"(#{portfolio.id}); {n} markers dated"
                    )
                else:
                    n = await apply_stock_split(
                        repo, user.telegram_id, portfolio.id, symbol, from_f, to_f,
                        event_date=event_date,
                    )
                    print(
                        f"[ok] {symbol} {format_split_label(from_f, to_f)} applied to "
                        f"{portfolio.name} (#{portfolio.id}): {n} trades adjusted"
                    )
                touched = True

            if touched:
                # Silence every plausible event/alert key variant so the scheduler
                # never re-prompts this split (yfinance vs finnhub factor formats).
                today = date.today().isoformat()
                for f, t in factor_variants:
                    await repo.mark_alert_sent(
                        user.telegram_id,
                        f"evt:{split_event_key(symbol, event_date, f, t)}",
                        today,
                    )
        print("done")
    finally:
        await repo.close()


if __name__ == "__main__":
    asyncio.run(main())
