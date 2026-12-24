"""USD/ILS rate lookup by trade date for cross-currency cash funding."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable


def fx_rate_on(
    history: dict[str, float], fallback: float | None = None
) -> Callable[[str], float | None]:
    """rate(day) = last close on or before `day`, clamped to history ends.

    Dates before the first entry take the earliest rate; dates after the last
    entry take the latest. Empty history yields `fallback`.
    """
    days = sorted(history)

    def rate(day: str) -> float | None:
        if not days:
            return fallback
        i = bisect_right(days, day)
        return history[days[0]] if i == 0 else history[days[i - 1]]

    return rate


def funding_delta(
    trade_currency: str,
    funding_currency: str | None,
    delta: float,
    day: str,
    rate: Callable[[str], float | None],
) -> tuple[str, float]:
    """Cash delta expressed in the funding currency.

    `delta` is signed in the trade's currency. When `funding_currency` differs,
    the amount is converted through USD/ILS at the trade-date rate. A missing
    rate falls back to the trade's own bucket — the pre-funding behavior —
    rather than posting an unconverted amount into the wrong currency.
    """
    if not funding_currency or funding_currency == trade_currency:
        return ("ILS" if trade_currency == "ILS" else "USD"), delta
    r = rate(day)
    if r is None or r <= 0:
        return ("ILS" if trade_currency == "ILS" else "USD"), delta
    delta_usd = delta if trade_currency == "USD" else delta / r
    converted = delta_usd * r if funding_currency == "ILS" else delta_usd
    return funding_currency, converted
