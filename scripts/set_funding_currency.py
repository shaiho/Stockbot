"""Mark the funding currency on existing stock trades (retroactive fix).

Use when a trade was paid from a different cash account than the asset's
currency — e.g. a US stock bought with ILS cash. Setting
``funding_currency='ILS'`` moves the cash effect to the ILS balance while the
trade itself stays denominated in USD.

Usage (repo root, venv active):
    python scripts/set_funding_currency.py PORTFOLIO_ID --list
    python scripts/set_funding_currency.py PORTFOLIO_ID ILS TRADE_ID [TRADE_ID...]
    python scripts/set_funding_currency.py PORTFOLIO_ID clear TRADE_ID [TRADE_ID...]

``--list`` prints every trade with its id so you can pick the ones to mark.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.db.repository import Repository  # noqa: E402
from src.market.prices import PriceProvider  # noqa: E402


async def main() -> None:
    args = sys.argv[1:]
    if len(args) < 2:
        sys.exit("usage: set_funding_currency.py PORTFOLIO_ID (--list | ILS|USD|clear TRADE_ID...)")
    portfolio_id = int(args[0])
    mode = args[1]

    repo = Repository()
    await repo.init()
    repo.fx_provider = PriceProvider().get_usd_ils_history
    try:
        portfolio = await repo._get_portfolio_raw(portfolio_id)
        if not portfolio:
            sys.exit(f"portfolio {portfolio_id} not found")
        user_id = portfolio["user_id"]

        trades = await repo.get_trades(portfolio_id)
        if mode == "--list":
            for t in trades:
                fund = t.funding_currency or ""
                print(
                    f"{t.id:>6} {str(t.timestamp)[:10]} {t.action:<9} {t.symbol:<8} "
                    f"{t.market:<3} x{t.quantity:g} @{t.price:g} {t.currency}"
                    + (f" funded:{fund}" if fund else "")
                )
            return

        currency = mode.upper()
        if currency not in ("ILS", "USD", "CLEAR"):
            sys.exit("currency must be ILS, USD, or clear")
        ids = [int(a) for a in args[2:]]
        if not ids:
            sys.exit("no trade ids given")

        known = {t.id for t in trades}
        for tid in ids:
            if tid not in known:
                print(f"[skip] trade {tid} not in portfolio {portfolio_id}")
                continue
            value = None if currency == "CLEAR" else currency
            ok = await repo.update_trade(tid, user_id, funding_currency=value)
            print(f"[{'ok' if ok else 'fail'}] trade {tid} funding_currency={value}")

        ils, usd = await repo.get_cash_balances(portfolio_id)
        print(f"cash balances now: ILS={ils:,.2f} USD={usd:,.2f}")
    finally:
        await repo.close()


if __name__ == "__main__":
    asyncio.run(main())
