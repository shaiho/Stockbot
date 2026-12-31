from __future__ import annotations

import asyncio
import logging
import math
from collections import defaultdict
from datetime import datetime

import pytz
from aiogram import Bot
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from src.bot.i18n import I18n
from src.config import (
    COMBINED_REPORT_TIME,
    HOLIDAY_REFRESH_DAYS,
    MARKET_EVENTS_CHECK_MINUTES,
    MIN_ALERT_CHECK_MINUTES,
    QUOTE_RATE_LIMIT_PER_MINUTE,
    TIMEZONE,
)
from src.db.repository import Repository
from src.market.calendar import is_trading_day
from src.bot.corporate_action_notify import (
    build_dividend_message,
    build_split_message,
    is_actionable_event,
)
from src.market.events import (
    EVENT_DIVIDEND,
    EVENT_INDEX,
    EVENT_IPO,
    EVENT_MARKET_HOLIDAY,
    EVENT_REVERSE_SPLIT,
    EVENT_SPLIT,
    MarketEventsProvider,
)
from src.market.holidays import is_exchange_holiday, is_market_open, refresh_holiday_calendars
from src.portfolio.corporate_actions import find_active_holdings
from src.market.splits import split_already_applied
from src.market.prices import PriceProvider
from src.notify.webpush import WebPusher
from src.portfolio.calculator import PortfolioCalculator, compute_combined_summary
from src.portfolio.commission import calc_trade_commission
from src.portfolio.formatter import HTML, format_daily_report, format_daily_report_rich, format_monthly_report, format_portfolio_summary_parts, format_portfolio_summary_rich
from src.bot.rich import send_rich
from src.portfolio.allocation import compute_allocation
from src.portfolio.benchmark import compute_benchmark_comparison
from src.portfolio.returns import compute_period_returns
from src.portfolio.report_card import send_report_card

logger = logging.getLogger(__name__)


class BotScheduler:
    def __init__(
        self,
        bot: Bot,
        repo: Repository,
        prices: PriceProvider,
        calculator: PortfolioCalculator,
        i18n: I18n,
    ) -> None:
        self.bot = bot
        self.repo = repo
        self.prices = prices
        self.calculator = calculator
        self.i18n = i18n
        self.events = MarketEventsProvider(prices)
        self.push = WebPusher(repo)
        self.scheduler = AsyncIOScheduler(timezone=pytz.timezone(TIMEZONE))
        self._alert_interval_minutes = MIN_ALERT_CHECK_MINUTES

    def start(self) -> None:
        self.scheduler.add_job(self._check_report_schedule, "cron", minute="*")
        self.scheduler.add_job(
            self._check_alerts,
            "interval",
            minutes=MIN_ALERT_CHECK_MINUTES,
            id="alert_check",
            replace_existing=True,
        )
        self.scheduler.add_job(
            self._check_pending_orders,
            "interval",
            minutes=MIN_ALERT_CHECK_MINUTES,
            id="pending_orders",
            replace_existing=True,
        )
        self.scheduler.add_job(
            self._check_market_events,
            "interval",
            minutes=MARKET_EVENTS_CHECK_MINUTES,
            id="market_events",
            replace_existing=True,
        )
        self.scheduler.add_job(
            self._snapshot_portfolio_values,
            "cron",
            hour=23,
            minute=55,
            id="portfolio_snapshots",
            replace_existing=True,
        )
        self.scheduler.add_job(
            self._refresh_holiday_calendars,
            "interval",
            days=HOLIDAY_REFRESH_DAYS,
            id="holiday_refresh",
            replace_existing=True,
        )
        self.scheduler.start()
        asyncio.create_task(self._refresh_holiday_calendars())
        # First event scan 60s after boot — don't wait a full interval.
        asyncio.get_event_loop().call_later(
            60,
            lambda: asyncio.create_task(self._check_market_events()),
        )
        logger.info("Scheduler started")

    @staticmethod
    def _interval_for_symbols(symbol_count: int) -> int:
        if symbol_count <= 0:
            return MIN_ALERT_CHECK_MINUTES
        return max(
            MIN_ALERT_CHECK_MINUTES,
            math.ceil(symbol_count / QUOTE_RATE_LIMIT_PER_MINUTE),
        )

    def _sync_alert_schedule(self, symbol_count: int) -> None:
        interval = self._interval_for_symbols(symbol_count)
        self.prices.set_quote_cache_ttl(interval * 60)

        job = self.scheduler.get_job("alert_check")
        if job is None:
            return

        current = int(job.trigger.interval.total_seconds() // 60)
        if current != interval:
            job.reschedule(trigger=IntervalTrigger(minutes=interval))
            logger.info(
                "Alert interval %d → %d min (%d symbols, cache TTL %ds)",
                current,
                interval,
                symbol_count,
                interval * 60,
            )
        self._alert_interval_minutes = interval

    async def _refresh_holiday_calendars(self) -> None:
        try:
            us_count, tase_count = await asyncio.to_thread(refresh_holiday_calendars, force=True)
            logger.info("Holiday calendars refreshed: US=%d TASE=%d", us_count, tase_count)
        except Exception:
            logger.exception("Holiday calendar refresh failed")

    async def _collect_symbols(self, users) -> set[tuple[str, str]]:
        symbols: set[tuple[str, str]] = set()
        for user in users:
            if not user.onboarding_completed:
                continue
            portfolios = await self.repo.get_portfolios(user.telegram_id)
            for portfolio in portfolios:
                for holding in await self.repo.get_holdings(portfolio.id):
                    symbols.add((holding.symbol, holding.market))
            for item in await self.repo.get_watchlist(user.telegram_id):
                symbols.add((item.symbol, item.market))
            for rule in await self.repo.get_alert_rules(user.telegram_id):
                if not rule.enabled:
                    continue
                cfg = rule.config
                if cfg.get("symbol"):
                    symbols.add((cfg["symbol"], cfg.get("market", "US")))
        return symbols

    async def _symbols_for_user(self, user) -> set[tuple[str, str]]:
        symbols: set[tuple[str, str]] = set()
        for portfolio in await self.repo.get_portfolios(user.telegram_id):
            for holding in await self.repo.get_holdings(portfolio.id):
                symbols.add((holding.symbol, holding.market))
        for item in await self.repo.get_watchlist(user.telegram_id):
            symbols.add((item.symbol, item.market))
        return symbols

    async def _check_market_events(self) -> None:
        if not self.events.available:
            return
        now = datetime.now(pytz.timezone(TIMEZONE))
        today = now.date()
        today_iso = today.isoformat()
        users = [u for u in await self.repo.get_all_users() if u.onboarding_completed]
        if not users:
            return

        symbol_users: dict[tuple[str, str], list] = defaultdict(list)
        all_us_symbols: set[str] = set()
        for user in users:
            for key in await self._symbols_for_user(user):
                symbol_users[key].append(user)
                if key[1] == "US":
                    all_us_symbols.add(key[0])

        symbol_events: dict[tuple[str, str], list] = {}
        for (symbol, market), _ in symbol_users.items():
            if not is_market_open(now, market):
                continue
            try:
                symbol_events[(symbol, market)] = await self.events.scan_symbol(symbol, market, today)
            except Exception:
                logger.exception("Market event scan failed for %s (%s)", symbol, market)

        shared_events = []
        try:
            shared_events.extend(await self.events.scan_ipo_calendar(all_us_symbols, today))
            shared_events.extend(await self.events.scan_index_history(all_us_symbols, today))
        except Exception:
            logger.exception("Shared market event scan failed")
        shared_events.extend(self.events.scan_holiday_reminders("US", today))
        shared_events.extend(self.events.scan_holiday_reminders("IL", today))

        for user in users:
            t = self.i18n.load(user.language)
            user_symbols = await self._symbols_for_user(user)
            user_us = {s for s, m in user_symbols if m == "US"}

            for key in user_symbols:
                for event in symbol_events.get(key, []):
                    logger.info("Market event dispatch: %s %s %s", user.telegram_id, key, event.event_type)
                    await self._send_market_event(user, event, today_iso, t)

            for event in shared_events:
                if event.event_type == EVENT_MARKET_HOLIDAY:
                    await self._send_market_event(user, event, today_iso, t)
                    continue
                if event.event_type == EVENT_IPO and event.symbol in user_us:
                    await self._send_market_event(user, event, today_iso, t)
                    continue
                if event.event_type == EVENT_INDEX and event.symbol in user_us:
                    await self._send_market_event(user, event, today_iso, t)

    async def _send_market_event(self, user, event, today: str, t: dict) -> None:
        alert_key = f"evt:{event.event_key}"
        # Explicit skip writes this key too — honor it even when portfolios remain
        # unapplied, so "skip" is a real opt-out for the whole event.
        if await self.repo.was_alert_recorded(user.telegram_id, alert_key):
            return

        if is_actionable_event(event):
            holdings = await find_active_holdings(
                self.repo, user.telegram_id, event.symbol, event.market
            )
            if not holdings:
                return
            if event.event_type in (EVENT_SPLIT, EVENT_REVERSE_SPLIT):
                from_f = float(event.meta.get("from_factor", 1))
                to_f = float(event.meta.get("to_factor", 1))
                pending = []
                for portfolio, holding in holdings:
                    if not await split_already_applied(
                        self.repo, portfolio.id, event.symbol, from_f, to_f
                    ):
                        pending.append((portfolio, holding))
                if not pending:
                    return
                text, keyboard = build_split_message(event, pending, t, user.language)
            elif event.event_type == EVENT_DIVIDEND and event.meta.get("amount") is not None:
                if event.event_date <= today:
                    amount_s = event.meta.get("amount")
                    pending = []
                    for portfolio, holding in holdings:
                        if not await self.repo.dividend_applied_near(
                            user.telegram_id,
                            portfolio.id,
                            event.symbol,
                            str(amount_s),
                            event.event_date,
                        ):
                            pending.append((portfolio, holding))
                    if not pending:
                        return
                    text, keyboard = build_dividend_message(event, pending, t, user.language)
                else:
                    text = self.events.format_event(event, t)
                    keyboard = None
            else:
                text = self.events.format_event(event, t)
                keyboard = None
            await self.bot.send_message(user.telegram_id, text, reply_markup=keyboard)
        else:
            text = self.events.format_event(event, t)
            await self.bot.send_message(user.telegram_id, text)

        # Mark the event seen only once nothing remains actionable (split applied
        # everywhere / dividend recorded / info-only alert already shown).
        if is_actionable_event(event):
            holdings = await find_active_holdings(
                self.repo, user.telegram_id, event.symbol, event.market
            )
            if event.event_type in (EVENT_SPLIT, EVENT_REVERSE_SPLIT):
                from_f = float(event.meta.get("from_factor", 1))
                to_f = float(event.meta.get("to_factor", 1))
                for p, _ in holdings:
                    if not await split_already_applied(
                        self.repo, p.id, event.symbol, from_f, to_f
                    ):
                        return
            elif event.event_type == EVENT_DIVIDEND and event.meta.get("amount") is not None:
                if event.event_date <= today:
                    amount_s = event.meta.get("amount")
                    # Done only once every holding portfolio recorded the dividend.
                    for p, _h in holdings:
                        if not await self.repo.dividend_applied_near(
                            user.telegram_id,
                            p.id,
                            event.symbol,
                            str(amount_s),
                            event.event_date,
                        ):
                            return
        await self.repo.mark_alert_sent(user.telegram_id, alert_key, today)

    async def _check_report_schedule(self) -> None:
        now = datetime.now(pytz.timezone(TIMEZONE))
        current_hm = now.strftime("%H:%M")
        today = now.date().isoformat()
        users = await self.repo.get_all_users()

        report_users = []
        for user in users:
            if not user.onboarding_completed:
                continue
            if now.day == 1 and current_hm == user.report_morning:
                report_users.append(user)
                continue
            if not is_trading_day(now):
                continue
            if current_hm in (user.report_morning, user.report_evening):
                report_users.append(user)

        if report_users:
            await self.prices.warm_cache(list(await self._collect_symbols(report_users)))

        for user in users:
            if not user.onboarding_completed:
                continue
            if now.day == 1 and current_hm == user.report_morning:
                await self._send_monthly_reports(user, today)
            if not is_trading_day(now):
                continue
            if current_hm == user.report_morning:
                await self._send_user_reports(user, today, morning=True)
            if current_hm == user.report_evening:
                await self._send_user_reports(user, today, morning=False)
            if current_hm == COMBINED_REPORT_TIME:
                await self._send_combined_report(user, today)

    async def _send_combined_report(self, user, today: str) -> None:
        """One aggregated summary across all of the user's portfolios."""
        report_key = f"report:combined:{today}"
        if await self.repo.was_alert_sent_today(user.telegram_id, report_key, today):
            return
        t = self.i18n.load(user.language)
        combined = await compute_combined_summary(self.repo, self.calculator, user.telegram_id)
        if not combined:
            return
        label = "כל התיקים" if user.language == "he" else "All portfolios"
        try:
            benchmark = await compute_benchmark_comparison(combined, self.prices)
            blocks = format_portfolio_summary_rich(combined, label, t, benchmark=benchmark)
            await send_rich(self.bot, user.telegram_id, blocks)
        except Exception:
            logger.exception("Combined rich report failed for user %s, falling back to text", user.telegram_id)
            parts = format_portfolio_summary_parts(combined, label, t)
            await self.bot.send_message(user.telegram_id, "".join(parts), parse_mode=HTML)
        await self.repo.mark_alert_sent(user.telegram_id, report_key, today)

    @staticmethod
    def _market_closed_today(market: str, now: datetime) -> bool:
        """Exchange closed all day today (exchange-local holiday or weekend)."""
        if market == "US":
            day = now.astimezone(pytz.timezone("US/Eastern")).date()
            return day.weekday() >= 5 or is_exchange_holiday(day, "US")
        day = now.astimezone(pytz.timezone(TIMEZONE)).date()
        return day.weekday() >= 5 or is_exchange_holiday(day, "IL")  # TASE trades Mon–Fri since 2026

    async def _send_user_reports(self, user, today: str, *, morning: bool) -> None:
        t = self.i18n.load(user.language)
        portfolios = await self.repo.get_portfolios(user.telegram_id)
        kind = "morning" if morning else "evening"
        now = datetime.now(pytz.timezone(TIMEZONE))
        for portfolio in portfolios:
            report_key = f"report:{kind}:{portfolio.id}:{today}"
            if await self.repo.was_alert_sent_today(user.telegram_id, report_key, today):
                continue
            try:
                holdings = await self.repo.get_holdings(portfolio.id)
                markets = {h.market for h in holdings if h.quantity > 1e-9}
                if len(markets) == 1 and self._market_closed_today(next(iter(markets)), now):
                    logger.info(
                        "Skipping %s report for user %s portfolio %s — %s market closed today",
                        kind, user.telegram_id, portfolio.id, next(iter(markets)),
                    )
                    continue
                trades = await self.repo.get_trades(portfolio.id)
                cash_ils, cash_usd = await self.repo.get_cash_balances(portfolio.id)
                summary = await self.calculator.compute_summary(
                    holdings,
                    trades,
                    cash_ils,
                    cash_usd,
                    portfolio.opening_cash_ils,
                    portfolio.opening_cash_usd,
                )
                benchmark = await compute_benchmark_comparison(summary, self.prices)
                text = format_daily_report(summary, portfolio.name, t, morning=morning)
                await send_report_card(
                    self.bot,
                    user.telegram_id,
                    summary,
                    portfolio.name,
                    lang=user.language,
                    t=t,
                    benchmark=benchmark,
                    morning=morning,
                )
                try:
                    blocks = format_daily_report_rich(summary, portfolio.name, t, morning=morning)
                    await send_rich(self.bot, user.telegram_id, blocks)
                except Exception:
                    logger.exception("Rich report failed for user %s, falling back to text", user.telegram_id)
                    await self.bot.send_message(user.telegram_id, text, parse_mode=HTML)
                await self.repo.mark_alert_sent(user.telegram_id, report_key, today)
            except Exception as exc:
                logger.exception("Report failed for user %s portfolio %s: %s", user.telegram_id, portfolio.id, exc)

    async def _send_monthly_reports(self, user, today: str) -> None:
        t = self.i18n.load(user.language)
        month_key = today[:7]
        portfolios = await self.repo.get_portfolios(user.telegram_id)
        for portfolio in portfolios:
            report_key = f"monthly_report:{portfolio.id}:{month_key}"
            if await self.repo.was_alert_sent_today(user.telegram_id, report_key, today):
                continue
            try:
                holdings = await self.repo.get_holdings(portfolio.id)
                trades = await self.repo.get_trades(portfolio.id)
                cash_ils, cash_usd = await self.repo.get_cash_balances(portfolio.id)
                summary = await self.calculator.compute_summary(
                    holdings,
                    trades,
                    cash_ils,
                    cash_usd,
                    portfolio.opening_cash_ils,
                    portfolio.opening_cash_usd,
                )
                fx = summary.fx_rate

                async def to_ils(amount: float, currency: str) -> float:
                    if currency == "ILS":
                        return amount
                    return amount * fx

                period = await compute_period_returns(trades, to_ils)
                allocation = await compute_allocation(
                    holdings, cash_ils, cash_usd, self.prices
                )
                text = format_monthly_report(
                    summary,
                    portfolio.name,
                    t,
                    period=period,
                    allocation=allocation,
                    month_label=month_key,
                )
                await self.bot.send_message(user.telegram_id, text, parse_mode=HTML)
                await self.repo.mark_alert_sent(user.telegram_id, report_key, today)
            except Exception as exc:
                logger.exception(
                    "Monthly report failed for user %s portfolio %s: %s",
                    user.telegram_id,
                    portfolio.id,
                    exc,
                )

    async def _snapshot_portfolio_values(self) -> None:
        """Store one daily value point per portfolio for the web value-over-time chart."""
        today = datetime.now(pytz.timezone(TIMEZONE)).date().isoformat()
        for user in await self.repo.get_all_users():
            if not user.onboarding_completed:
                continue
            for portfolio in await self.repo.get_portfolios(user.telegram_id):
                try:
                    holdings = await self.repo.get_holdings(portfolio.id)
                    missing = [
                        h.symbol
                        for h in holdings
                        if h.quantity > 1e-9 and await self.prices.get_quote(h.symbol, h.market) is None
                    ]
                    if missing:
                        logger.warning(
                            "Snapshot skipped for portfolio %s — no quote for %s",
                            portfolio.id,
                            ", ".join(missing),
                        )
                        continue
                    trades = await self.repo.get_trades(portfolio.id)
                    cash_ils, cash_usd = await self.repo.get_cash_balances(portfolio.id)
                    summary = await self.calculator.compute_summary(
                        holdings, trades, cash_ils, cash_usd,
                        portfolio.opening_cash_ils, portfolio.opening_cash_usd,
                    )
                    await self.repo.upsert_portfolio_snapshot(portfolio.id, today, summary.total_ils)
                except Exception:
                    logger.exception("Snapshot failed for portfolio %s", portfolio.id)

    async def _check_pending_orders(self) -> None:
        """Execute open limit orders whose trigger was crossed by one cent, expire stale ones.

        Mirrors the web app's process_orders: a buy fills at limit when the live price drops a
        cent below it, a sell when it rises a cent above. Only orders on an exchange that is
        open today are evaluated.
        """
        now = datetime.now(pytz.timezone(TIMEZONE))
        today = now.date().isoformat()
        for user in await self.repo.get_all_users():
            orders = await self.repo.get_open_orders(user.telegram_id)
            if not orders:
                continue
            t = self.i18n.load(user.language)
            for order in orders:
                try:
                    if order.expires_on < today:
                        if await self.repo.resolve_pending_order(order.id, "expired"):
                            text = (
                                f"⏰ {t['order_expired']}\n"
                                f"{order.id}: {t[order.action]} {order.quantity:g} {order.symbol} @ {order.limit_price:g}"
                            )
                            await self.bot.send_message(user.telegram_id, text)
                            await self.push.send(user.telegram_id, text, url="?p=orders")
                        continue
                    if not is_market_open(now, order.market):
                        continue
                    quote = await self.prices.get_quote(order.symbol, order.market)
                    if not quote:
                        continue
                    px = quote.price
                    hit = px <= order.limit_price - 0.01 if order.action == "buy" else px >= order.limit_price + 0.01
                    if not hit:
                        continue
                    if order.action == "sell":
                        holdings = await self.repo.get_holdings(order.portfolio_id)
                        held = next(
                            (h for h in holdings if h.symbol == order.symbol and h.market == order.market),
                            None,
                        )
                        if not held or held.quantity + 1e-9 < order.quantity:
                            continue
                    portfolio = await self.repo.get_portfolio(order.portfolio_id, user.telegram_id)
                    if not portfolio:
                        continue
                    commission = calc_trade_commission(
                        portfolio, order.quantity, order.limit_price, order.currency
                    )
                    trade = await self.repo.execute_pending_order(
                        order,
                        order.limit_price,
                        commission,
                        f"הוראת לימיט #{order.id} (ציטוט {px:g} בעת ההפעלה)",
                    )
                    if trade is None:
                        continue
                    text = (
                        f"✅ {t['order_executed']}\n"
                        f"{t[order.action]} {order.quantity:g} {order.symbol} @ {order.limit_price:g} {order.currency}\n"
                        f"{portfolio.name} · {t.get('trade', 'עסקה')} #{trade.id}"
                    )
                    await self.bot.send_message(user.telegram_id, text)
                    await self.push.send(user.telegram_id, text, url="?p=orders")
                except Exception:
                    logger.exception("Pending order %s check failed", order.id)

    async def _check_alerts(self) -> None:
        now = datetime.now(pytz.timezone(TIMEZONE))
        if not is_trading_day(now):
            return
        users = await self.repo.get_all_users()
        symbols = await self._collect_symbols(users)
        self._sync_alert_schedule(len(symbols))
        await self.prices.warm_cache(list(symbols))
        today = now.date().isoformat()
        for user in users:
            if not user.onboarding_completed:
                continue
            t = self.i18n.load(user.language)
            rules = await self.repo.get_alert_rules(user.telegram_id)
            for rule in rules:
                if not rule.enabled:
                    continue
                try:
                    await self._evaluate_rule(user.telegram_id, user, rule, today, t)
                except Exception as exc:
                    logger.exception("Alert check failed: %s", exc)

            portfolios = await self.repo.get_portfolios(user.telegram_id)
            seen_symbols: set[tuple[str, str]] = set()
            for portfolio in portfolios:
                holdings = await self.repo.get_holdings(portfolio.id)
                for holding in holdings:
                    key = (holding.symbol, holding.market)
                    if key in seen_symbols:
                        continue
                    seen_symbols.add(key)
                    if not is_market_open(now, holding.market):
                        continue
                    quote = await self.prices.get_quote(holding.symbol, holding.market)
                    if not quote:
                        continue
                    # Regular-session change only — extended-hours moves must not
                    # trigger daily-mover alerts as if they were regular-session moves.
                    move = quote.regular_daily_change_pct or quote.change_pct
                    if abs(move) >= user.mover_threshold_pct:
                        alert_key = f"mover:{holding.symbol}:{today}"
                        if await self.repo.was_alert_sent_today(user.telegram_id, alert_key, today):
                            continue
                        text = (
                            f"🔔 {t['alert_triggered']}\n"
                            f"{holding.symbol} {move:+.1f}% ({portfolio.name})"
                        )
                        await self.bot.send_message(user.telegram_id, text, parse_mode=HTML)
                        await self.push.send(user.telegram_id, text, url=f"?p=symbol&symbol={holding.symbol}")
                        await self.repo.mark_alert_sent(user.telegram_id, alert_key, today)

            watchlist = await self.repo.get_watchlist(user.telegram_id)
            for item in watchlist:
                if not is_market_open(now, item.market):
                    continue
                quote = await self.prices.get_quote(item.symbol, item.market)
                move = quote.regular_daily_change_pct or quote.change_pct if quote else 0.0
                if quote and abs(move) >= user.mover_threshold_pct:
                    alert_key = f"watch_mover:{item.symbol}:{today}"
                    if await self.repo.was_alert_sent_today(user.telegram_id, alert_key, today):
                        continue
                    text = f"🔔 {t['alert_triggered']}\n👁 {item.symbol} {move:+.1f}%"
                    await self.bot.send_message(user.telegram_id, text, parse_mode=HTML)
                    await self.push.send(user.telegram_id, text, url=f"?p=symbol&symbol={item.symbol}")
                    await self.repo.mark_alert_sent(user.telegram_id, alert_key, today)

    async def _portfolio_summary(self, portfolio_id: int, user):
        portfolio = await self.repo.get_portfolio(portfolio_id, user.telegram_id)
        if not portfolio:
            return None, None
        holdings = await self.repo.get_holdings(portfolio_id)
        trades = await self.repo.get_trades(portfolio_id)
        cash_ils, cash_usd = await self.repo.get_cash_balances(portfolio_id)
        summary = await self.calculator.compute_summary(
            holdings,
            trades,
            cash_ils,
            cash_usd,
            portfolio.opening_cash_ils,
            portfolio.opening_cash_usd,
        )
        return portfolio, summary

    async def _send_once(self, chat_id, user, alert_key: str, today: str, text: str) -> None:
        if await self.repo.was_alert_sent_today(user.telegram_id, alert_key, today):
            return
        await self.bot.send_message(chat_id, text)
        await self.push.send(user.telegram_id, text, url="?p=alerts")
        await self.repo.mark_alert_sent(user.telegram_id, alert_key, today)

    async def _evaluate_rule(self, chat_id, user, rule, today, t) -> None:
        cfg = rule.config
        symbol = cfg.get("symbol")
        market = cfg.get("market", "US")
        threshold = float(cfg.get("threshold_pct", 5))

        if rule.alert_type in ("pct_daily", "premarket", "afterhours", "volume_spike") and symbol:
            if not is_market_open(datetime.now(pytz.timezone(TIMEZONE)), market):
                return
            quote = await self.prices.get_quote(symbol, market)
            if not quote:
                return

            if rule.alert_type == "pct_daily":
                move = quote.regular_daily_change_pct or quote.change_pct
                if abs(move) < threshold:
                    return
                alert_key = f"pct:{symbol}:{threshold}:{today}"
                text = f"🔔 {t['alert_triggered']}\n{symbol} {move:+.1f}%"
                await self._send_once(chat_id, user, alert_key, today, text)
                return

            if rule.alert_type == "premarket":
                pre = quote.pre_market_price or (quote.price if quote.session == "pre" else None)
                base = quote.previous_close
                if not pre or not base or base <= 0:
                    return
                move = (pre - base) / base * 100
                if abs(move) < threshold:
                    return
                alert_key = f"pre:{symbol}:{threshold}:{today}"
                text = f"🔔 {t['pre_market']}\n{symbol} {move:+.1f}%"
                await self._send_once(chat_id, user, alert_key, today, text)
                return

            if rule.alert_type == "afterhours":
                post = quote.after_hours_price or (quote.price if quote.session == "post" else None)
                base = quote.regular_market_price or quote.previous_close
                if not post or not base or base <= 0:
                    return
                move = (post - base) / base * 100
                if abs(move) < threshold:
                    return
                alert_key = f"post:{symbol}:{threshold}:{today}"
                text = f"🔔 {t['after_hours']}\n{symbol} {move:+.1f}%"
                await self._send_once(chat_id, user, alert_key, today, text)
                return

            if rule.alert_type == "volume_spike":
                mult = float(cfg.get("multiplier", 2))
                if not quote.volume or not quote.avg_volume or quote.volume < quote.avg_volume * mult:
                    return
                alert_key = f"vol:{symbol}:{today}"
                text = f"🔔 {t['alert_triggered']}\n{symbol} volume spike"
                await self._send_once(chat_id, user, alert_key, today, text)
                return

        if rule.alert_type == "price_target" and symbol:
            if not is_market_open(datetime.now(pytz.timezone(TIMEZONE)), market):
                return
            target = float(cfg.get("target_price", 0))
            direction = cfg.get("direction", "above")
            quote = await self.prices.get_quote(symbol, market)
            if not quote:
                return
            hit = quote.price >= target if direction == "above" else quote.price <= target
            if not hit:
                return
            alert_key = f"target:{symbol}:{target}:{today}"
            text = f"🔔 {t['alert_triggered']}\n{symbol} → {quote.price} (target {target})"
            await self._send_once(chat_id, user, alert_key, today, text)
            return

        if rule.alert_type == "news" and symbol:
            news = await self.prices.get_company_news(symbol, market)
            if not news:
                return
            headline = news[0].get("headline", "")
            alert_key = f"news:{symbol}:{headline[:40]}:{today}"
            text = f"📰 {symbol}\n{headline}"
            await self._send_once(chat_id, user, alert_key, today, text)
            return

        if rule.scope != "portfolio":
            return

        portfolio_id = int(cfg.get("portfolio_id", 0))
        portfolio, summary = await self._portfolio_summary(portfolio_id, user)
        if not portfolio or not summary:
            return

        if rule.alert_type == "daily_loss_limit":
            if summary.opening_capital_ils <= 0:
                return
            daily_pct = summary.daily_change_ils / summary.opening_capital_ils * 100
            if daily_pct > -threshold:
                return
            alert_key = f"loss:{portfolio_id}:{today}"
            text = f"🔴 {t['alert_triggered']}\n{portfolio.name} {daily_pct:.1f}%"
            await self._send_once(chat_id, user, alert_key, today, text)
            return

        if rule.alert_type == "portfolio_value_change":
            if summary.total_ils <= 0:
                return
            daily_pct = summary.daily_change_ils / summary.total_ils * 100
            if abs(daily_pct) < threshold:
                return
            alert_key = f"value:{portfolio_id}:{threshold}:{today}"
            text = f"🔔 {t['alert_triggered']}\n{portfolio.name} {daily_pct:+.1f}%"
            await self._send_once(chat_id, user, alert_key, today, text)
            return

        if rule.alert_type == "pnl_milestone":
            milestone = float(cfg.get("threshold_ils", 0))
            pnl = summary.total_pnl_ils
            if milestone >= 0 and pnl < milestone:
                return
            if milestone < 0 and pnl > milestone:
                return
            alert_key = f"milestone:{portfolio_id}:{milestone}:{today}"
            text = f"🔔 {t['alert_triggered']}\n{portfolio.name} P&L ₪{pnl:,.0f}"
            await self._send_once(chat_id, user, alert_key, today, text)
