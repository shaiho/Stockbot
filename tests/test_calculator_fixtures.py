"""Shared fixtures (tests/fixtures/*.json) run against the Python calculator.

tests/php/run.php runs the same fixtures against web/src/Calc.php, so the bot and the web
app cannot drift apart silently.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from src.db.models import Trade
from src.market.prices import Quote
from src.portfolio.calculator import PortfolioCalculator, build_tax_report, fx_lookup

FIXTURES = sorted((Path(__file__).parent / "fixtures").glob("*.json"))


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _trades(data: dict) -> list[Trade]:
    return [Trade(portfolio_id=1, note=None, **t) for t in data["trades"]]


def _quote(symbol: str, price: float) -> Quote:
    return Quote(symbol=symbol, market="US", price=price, change_pct=0.0, currency="USD")


@pytest.mark.parametrize("path", [p for p in FIXTURES if "symbol_pnl" in _load(p)], ids=lambda p: p.stem)
def test_symbol_pnl(path: Path) -> None:
    case = _load(path)["symbol_pnl"]
    calc = PortfolioCalculator(prices=None)  # type: ignore[arg-type]
    pnl = asyncio.run(calc.compute_symbol_pnl(_trades(_load(path)), case["symbol"], _quote(case["symbol"], case["quote_price"])))
    for field, want in case["expect"].items():
        assert getattr(pnl, field) == pytest.approx(want, abs=1e-6), field


@pytest.mark.parametrize("path", [p for p in FIXTURES if "tax" in _load(p)], ids=lambda p: p.stem)
def test_tax_report(path: Path) -> None:
    data = _load(path)
    case = data["tax"]
    fx = fx_lookup(case["fx_history"], 0.0) if "fx_history" in case else case["fx"]
    report = build_tax_report(_trades(data), case["year"], fx)
    actual = {
        "by_symbol": report.by_symbol,
        "commissions": report.commissions_ils,
        "gross": report.gross_realized_ils,
        "taxable": report.taxable_ils,
        "tax": report.tax_ils,
        "net": report.net_ils,
    }
    for field, want in case["expect"].items():
        assert actual[field] == pytest.approx(want, abs=1e-6), field
