<?php
declare(strict_types=1);

/** Ports of src/portfolio/{commission,calculator,daily_pnl}.py and Repository.get_holdings/get_cash_balances. */
final class Calc
{
    private const EPS = 1e-9;

    public static function commission(array $p, float $qty, float $price, string $currency): float
    {
        $min = $currency === 'ILS' ? $p['commission_min_ils'] : $p['commission_min_usd'];
        $extra = $p['commission_extra_type'] === 'percent'
            ? $qty * $price * ($p['commission_extra_value'] / 100)
            : $p['commission_extra_value'];
        return max($min, $extra);
    }

    public static function toIls(float $amount, string $currency, float $fx): float
    {
        return $currency === 'ILS' ? $amount : $amount * $fx;
    }

    public static function localDate(array $trade): string
    {
        return $trade['ts']->setTimezone(new DateTimeZone(date_default_timezone_get()))->format('Y-m-d');
    }

    public static function today(): string
    {
        return (new DateTimeImmutable('now'))->format('Y-m-d');
    }

    /**
     * Deterministic session date, shared with the bot's _session_trade_date.
     * A session resets at its opening hour in exchange TZ (US pre-market
     * 04:00 ET, TASE 10:00 local) and runs until the next session's open:
     * before the open, on weekends and on holidays it resolves to the most
     * recent trading day.
     */
    public static function sessionDate(string $market): string
    {
        $tz = new DateTimeZone($market === 'US' ? 'America/New_York' : 'Asia/Jerusalem');
        $openHour = $market === 'US' ? 4 : 10;
        $now = new DateTimeImmutable('now', $tz);
        $isDay = $market === 'US'
            ? fn(DateTimeImmutable $d): bool => Calendar::isUsTradingDay($d)
            : fn(DateTimeImmutable $d): bool => Calendar::isIlTradingDay($d);
        $day = $now;
        if ((int) $now->format('G') < $openHour || !$isDay($day)) {
            do {
                $day = $day->modify('-1 day');
            } while (!$isDay($day));
        }
        return $day->format('Y-m-d');
    }

    /** Last daily close strictly before $session — the deterministic prev close. */
    public static function prevSessionClose(string $symbol, string $market, string $session): ?float
    {
        $hist = prices()->dailyCloses($symbol, $market, substr($session, 0, 4) . '-01-01');
        krsort($hist);
        foreach ($hist as $d => $c) {
            if ($d < $session) {
                return $c;
            }
        }
        return null;
    }

    /** @return list<array{symbol:string,market:string,asset_type:string,quantity:float,avg_cost:float,currency:string,trade_count:int}> */
    public static function holdings(array $trades): array
    {
        $b = [];
        foreach ($trades as $t) {
            if ($t['asset_type'] === 'cash') {
                continue;
            }
            $k = implode('|', [$t['symbol'], $t['market'], $t['asset_type'], $t['currency']]);
            $b[$k] ??= ['symbol' => $t['symbol'], 'market' => $t['market'], 'asset_type' => $t['asset_type'],
                'currency' => $t['currency'], 'qty' => 0.0, 'cost' => 0.0, 'n' => 0];
            $x = &$b[$k];
            $x['n']++;
            if ($t['action'] === 'buy') {
                $x['cost'] += $t['quantity'] * $t['price'] + $t['commission'];
                $x['qty'] += $t['quantity'];
            } elseif ($t['action'] === 'sell') {
                if ($x['qty'] <= 0) {
                    unset($x);
                    continue;
                }
                $avg = $x['cost'] / $x['qty'];
                $x['qty'] -= $t['quantity'];
                $x['cost'] -= $avg * $t['quantity'];
            }
            unset($x);
        }
        $out = [];
        foreach ($b as $x) {
            if ($x['qty'] <= self::EPS) {
                continue;
            }
            $out[] = ['symbol' => $x['symbol'], 'market' => $x['market'], 'asset_type' => $x['asset_type'],
                'quantity' => $x['qty'], 'avg_cost' => $x['cost'] / $x['qty'], 'currency' => $x['currency'], 'trade_count' => $x['n']];
        }
        return $out;
    }

    /** USD/ILS rate lookup when any trade is funded cross-currency, else null. */
    private static function fundingRate(array $trades): ?callable
    {
        $start = null;
        foreach ($trades as $t) {
            $f = $t['funding_currency'] ?? null;
            if ($t['asset_type'] !== 'cash' && $f && $f !== $t['currency']) {
                $d = self::localDate($t);
                $start = $start === null || $d < $start ? $d : $start;
            }
        }
        if ($start === null) {
            return null;
        }
        $fxNow = prices()->usdIls();
        $rateAt = prices()->fxAt($start, $fxNow);
        return fn(string $day): float => $rateAt($day) ?: $fxNow;
    }

    /** Converts a signed trade-currency cash delta into its funding currency. */
    private static function fundedDelta(array $t, float $delta, ?callable $rate): array
    {
        $funding = $t['funding_currency'] ?? null;
        if (!$funding || $funding === $t['currency'] || $rate === null) {
            return [$t['currency'] === 'ILS' ? 'ILS' : 'USD', $delta];
        }
        $r = $rate(self::localDate($t));
        $usd = $t['currency'] === 'USD' ? $delta : $delta / $r;
        return [$funding === 'ILS' ? 'ILS' : 'USD', $funding === 'ILS' ? $usd * $r : $usd];
    }

    /** @return array{0:float,1:float} [ILS, USD] */
    public static function cashBalances(array $p, array $trades): array
    {
        $rate = self::fundingRate($trades);
        $c = ['ILS' => $p['opening_cash_ils'], 'USD' => $p['opening_cash_usd']];
        foreach ($trades as $t) {
            if ($t['asset_type'] === 'cash') {
                $cur = $t['currency'] === 'ILS' ? 'ILS' : 'USD';
                $c[$cur] += match ($t['action']) { 'deposit' => $t['quantity'], 'withdraw' => -$t['quantity'], default => 0.0 };
                continue;
            }
            $gross = $t['quantity'] * $t['price'];
            $delta = match ($t['action']) {
                'buy' => -($gross + $t['commission']),
                'sell', 'dividend' => $gross - $t['commission'],
                default => 0.0,
            };
            [$cur, $delta] = self::fundedDelta($t, $delta, $rate);
            $c[$cur] += $delta;
        }
        return [$c['ILS'], $c['USD']];
    }

    /** Cumulative net external cash flow (deposits minus withdrawals), in ILS, keyed by date. */
    public static function flowMap(array $trades, float $fx): array
    {
        $per = [];
        foreach ($trades as $t) {
            if ($t['asset_type'] !== 'cash' || !in_array($t['action'], ['deposit', 'withdraw'], true)) {
                continue;
            }
            $d = self::localDate($t);
            $amt = self::toIls($t['quantity'], $t['currency'], $fx) * ($t['action'] === 'deposit' ? 1 : -1);
            $per[$d] = ($per[$d] ?? 0) + $amt;
        }
        ksort($per);
        $cum = 0.0;
        $out = [];
        foreach ($per as $d => $amt) {
            $out[$d] = $cum += $amt;
        }
        return $out;
    }

    /** Quote keys needed to price a portfolio: open holdings + symbols traded today. */
    public static function quotePairs(array $trades): array
    {
        $today = self::today();
        $pairs = [];
        foreach (self::holdings($trades) as $h) {
            $pairs[] = [$h['symbol'], $h['market']];
        }
        foreach ($trades as $t) {
            if ($t['asset_type'] !== 'cash' && in_array($t['action'], ['buy', 'sell'], true) && self::localDate($t) === $today) {
                $pairs[] = [$t['symbol'], $t['market']];
            }
        }
        return $pairs;
    }

    public static function symbolPnl(array $trades, string $symbol, ?array $quote): array
    {
        $symbol = strtoupper($symbol);
        $qty = $cost = $realized = $commissions = 0.0;
        $currency = 'USD';
        $market = 'US';
        foreach ($trades as $t) {
            if (strtoupper($t['symbol']) !== $symbol || $t['asset_type'] === 'cash') {
                continue;
            }
            $currency = $t['currency'];
            $market = $t['market'];
            $commissions += $t['commission'];
            if ($t['action'] === 'buy') {
                $cost += $t['quantity'] * $t['price'] + $t['commission'];
                $qty += $t['quantity'];
            } elseif ($t['action'] === 'sell' && $qty > 0) {
                $avg = $cost / $qty;
                $realized += ($t['price'] - $avg) * $t['quantity'] - $t['commission'];
                $cost -= $avg * $t['quantity'];
                $qty -= $t['quantity'];
            } elseif ($t['action'] === 'dividend') {
                $realized += $t['quantity'] * $t['price'] - $t['commission'];
            }
        }
        $avg = $qty > 0 ? $cost / $qty : 0.0;
        $price = $quote['price'] ?? null;
        return [
            'symbol' => $symbol, 'market' => $market, 'currency' => $currency, 'quantity' => $qty, 'avg_cost' => $avg,
            'price' => $price, 'realized' => $realized, 'commissions' => $commissions,
            'unrealized' => $price !== null && $qty > 0 ? ($price - $avg) * $qty : 0.0,
            'change_pct' => $quote['change_pct'] ?? null,
        ];
    }

    /**
     * Open buy lots of one symbol under average cost: a sale shrinks every open lot by the same fraction,
     * so the lots' total cost always equals quantity x average cost. Lots emptied by a full exit are dropped.
     * @return list<array{date:string,qty:float,price:float,unit_cost:float,cost:float,currency:string}>
     */
    public static function openLots(array $trades, string $symbol, ?string $market = null): array
    {
        $symbol = strtoupper($symbol);
        $lots = [];
        $held = 0.0;
        foreach ($trades as $t) {
            if ($t['asset_type'] === 'cash' || strtoupper($t['symbol']) !== $symbol || ($market !== null && $t['market'] !== $market)) {
                continue;
            }
            if ($t['action'] === 'buy') {
                $cost = $t['quantity'] * $t['price'] + $t['commission'];
                $lots[] = ['date' => self::localDate($t), 'qty' => $t['quantity'], 'price' => $t['price'],
                    'unit_cost' => $cost / $t['quantity'], 'cost' => $cost, 'currency' => $t['currency']];
                $held += $t['quantity'];
            } elseif ($t['action'] === 'sell' && $held > self::EPS) {
                $keep = max($held - $t['quantity'], 0.0) / $held;
                $held *= $keep;
                foreach ($lots as &$lot) {
                    $lot['qty'] *= $keep;
                    $lot['cost'] *= $keep;
                }
                unset($lot);
                if ($held <= self::EPS) {
                    $lots = [];
                    $held = 0.0;
                }
            }
        }
        return array_values(array_filter($lots, fn($l) => $l['qty'] > self::EPS));
    }

    /**
     * What selling $qty at $price would realize under average cost, before the trade is saved.
     * $commission null = the portfolio's commission rule.
     */
    public static function sellPreview(array $p, array $trades, string $symbol, string $market, float $qty, float $price, ?float $commission = null): array
    {
        $symbol = strtoupper($symbol);
        $own = array_values(array_filter($trades, fn($t) => $t['asset_type'] !== 'cash' && strtoupper($t['symbol']) === $symbol && $t['market'] === $market));
        $pnl = self::symbolPnl($own, $symbol, null);
        if ($pnl['quantity'] <= self::EPS) {
            return ['ok' => false, 'error' => 'no_position'];
        }
        $commission ??= self::commission($p, $qty, $price, $pnl['currency']);
        $sold = min($qty, $pnl['quantity']);
        $realized = ($price - $pnl['avg_cost']) * $sold - $commission;
        return [
            'ok' => true,
            'currency' => $pnl['currency'],
            'held' => $pnl['quantity'],
            'exceeds' => $qty > $pnl['quantity'] + self::EPS,
            'avg_cost' => $pnl['avg_cost'],
            'commission' => $commission,
            'proceeds' => $price * $sold - $commission,
            'realized' => $realized,
            'realized_before' => $pnl['realized'],
            'realized_after' => $pnl['realized'] + $realized,
            'qty_after' => $pnl['quantity'] - $sold,
            'breakeven' => $pnl['avg_cost'] + $commission / max($sold, self::EPS),
        ];
    }

    /**
     * Intraday total value on one shared timeline: cash + sum(leg multiplier x price). Every leg is
     * forward-filled to every timestamp (and back-filled with its first bar before it starts trading),
     * so a bar that exists for only one symbol never drops the others out of the total.
     * @param list<array{v:float,m:array<int,float>,const?:?float}> $legs v = qty x FX; m = ts => close;
     *        const = price for a holding with no intraday bars
     * @return list<array{0:int,1:float}>
     */
    public static function intradayValue(float $cash, array $legs): array
    {
        $times = [];
        foreach ($legs as $leg) {
            $times += $leg['m'];
        }
        $times = array_keys($times);
        sort($times);
        $last = [];
        foreach ($legs as $i => $leg) {
            $last[$i] = $leg['m'] ? $leg['m'][min(array_keys($leg['m']))] : ($leg['const'] ?? null);
        }
        $out = [];
        foreach ($times as $t) {
            $v = $cash;
            foreach ($legs as $i => $leg) {
                $last[$i] = $leg['m'][$t] ?? $last[$i];
                $v += $last[$i] !== null ? $last[$i] * $leg['v'] : 0.0;
            }
            $out[] = [(int) $t, round($v, 2)];
        }
        return $out;
    }

    /** @return array{0:float,1:float} [qty, cost] from buys/sells dated before $before (port of _position_at_date) */
    private static function positionBefore(array $trades, string $before): array
    {
        $qty = $cost = 0.0;
        foreach ($trades as $t) {
            if (!in_array($t['action'], ['buy', 'sell'], true) || self::localDate($t) >= $before) {
                continue;
            }
            if ($t['action'] === 'buy') {
                $qty += $t['quantity'];
                $cost += $t['quantity'] * $t['price'];
            } elseif ($qty > 0) {
                $cost -= $cost / $qty * $t['quantity'];
                $qty -= $t['quantity'];
            }
        }
        return [$qty, $cost];
    }

    /**
     * Port of calc_symbol_daily_pnl + calc_symbol_daily_pnl_pct: position-aware, so same-day buys use
     * their own cost and same-day sells use the previous close.
     * @param array $trades one symbol's trades, oldest first
     * @return array{0:float,1:?float}|null [amount, pct]
     */
    /** to/from ratio when a dated split marker ('split A:B[ reverse] YYYY-MM-DD') matches the session date. */
    private static function splitRatioOnDate(array $notes, string $date): ?float
    {
        foreach ($notes as $note) {
            if (!$note) {
                continue;
            }
            if (preg_match('/split (\d+(?:\.\d+)?):(\d+(?:\.\d+)?)(?: reverse)? (\d{4}-\d{2}-\d{2})/', (string) $note, $m) && $m[3] === $date) {
                $a = (float) $m[1];
                return $a > 0 ? (float) $m[2] / $a : null;
            }
        }
        return null;
    }

    public static function symbolDaily(array $trades, ?array $quote, string $today, ?float $prevClose = null): ?array
    {
        $prev = $prevClose ?? $quote['prev_close'] ?? null;
        if ($prev === null) {
            return null;
        }
        $price = $quote['price'];
        // Same-session split: scale the unadjusted prev close via the dated marker.
        $ratio = self::splitRatioOnDate(array_column($trades, 'note'), $today);
        if ($ratio && abs($price - $prev / $ratio) < abs($price - $prev)) {
            $prev /= $ratio;
        }
        $stock = array_values(array_filter($trades, fn($t) => in_array($t['action'], ['buy', 'sell'], true) && self::localDate($t) <= $today));
        if (!$stock) {
            return null;
        }
        $todayTrades = array_values(array_filter($stock, fn($t) => self::localDate($t) === $today));
        [$qtyOpen, $costOpen] = self::positionBefore($stock, $today);
        if (!$todayTrades && $qtyOpen <= self::EPS) {
            return null;
        }

        $qtyTotal = $qtyOpen;
        $costTotal = $costOpen;
        $boughtQty = $boughtCost = $daily = 0.0;
        foreach ($todayTrades as $t) {
            if ($t['action'] === 'buy') {
                $qtyTotal += $t['quantity'];
                $costTotal += $t['quantity'] * $t['price'];
                $boughtQty += $t['quantity'];
                $boughtCost += $t['quantity'] * $t['price'];
            } elseif ($qtyTotal > 0) {
                $sell = min($t['quantity'], $qtyTotal);
                $fromOvernight = min($sell, max($qtyTotal - $boughtQty, 0.0));
                $fromToday = $sell - $fromOvernight;
                $daily += $fromOvernight * ($t['price'] - $prev);
                $avgToday = $boughtQty > 0 ? $boughtCost / $boughtQty : 0.0;
                if ($fromToday > 0 && $boughtQty > 0) {
                    $daily += $fromToday * ($t['price'] - $avgToday);
                }
                $costTotal -= $costTotal / $qtyTotal * $sell;
                $qtyTotal -= $sell;
                if ($fromToday > 0 && $boughtQty > 0) {
                    $boughtCost -= $avgToday * $fromToday;
                    $boughtQty -= $fromToday;
                }
            }
        }
        $overnightEnd = max($qtyTotal - $boughtQty, 0.0);
        $daily += $overnightEnd * ($price - $prev);
        if ($boughtQty > 0) {
            $daily += $boughtQty * ($price - $boughtCost / $boughtQty);
        }

        $basis = $qtyOpen * $prev;
        foreach ($todayTrades as $t) {
            if ($t['action'] === 'buy') {
                $basis += $t['quantity'] * $t['price'];
            }
        }
        return [$daily, $basis > 0 ? $daily / $basis * 100 : null];
    }

    /**
     * @param array<string, array|null> $quotes keyed by Prices::key()
     */
    public static function summary(array $p, array $trades, array $quotes, float $fx): array
    {
        $holdings = self::holdings($trades);
        [$cashIls, $cashUsd] = self::cashBalances($p, $trades);

        $symbols = [];
        foreach ($trades as $t) {
            if ($t['asset_type'] !== 'cash') {
                $symbols[strtoupper($t['symbol'])] = true;
            }
        }
        $symbols = array_map('strval', array_keys($symbols));
        sort($symbols, SORT_STRING);

        $investments = 0.0;
        $pnls = [];
        foreach ($symbols as $sym) {
            $row = self::symbolPnl($trades, $sym, null);
            if ($row['quantity'] > self::EPS && ($q = $quotes[Prices::key($sym, $row['market'])] ?? null)) {
                $row = self::symbolPnl($trades, $sym, $q);
            }
            $pnls[$sym] = $row;
            $investments += self::toIls($row['realized'] + $row['unrealized'], $row['currency'], $fx);
        }

        $rows = [];
        $securities = 0.0;
        usort($holdings, fn($a, $b) => strcmp($a['symbol'], $b['symbol']));
        foreach ($holdings as $h) {
            $sym = strtoupper($h['symbol']);
            $q = $quotes[Prices::key($h['symbol'], $h['market'])] ?? null;
            if ($q) {
                $securities += self::toIls($h['quantity'] * $q['price'], $h['currency'], $fx);
            }
            if (isset($rows[$sym])) {
                continue;
            }
            $pnl = self::symbolPnl($trades, $sym, $q);
            if ($pnl['quantity'] <= self::EPS) {
                $pnl['quantity'] = $h['quantity'];
                $pnl['avg_cost'] = $h['avg_cost'];
                $pnl['currency'] = $h['currency'];
                $pnl['unrealized'] = $q ? ($q['price'] - $h['avg_cost']) * $h['quantity'] : 0.0;
            }
            $symTrades = array_values(array_filter($trades, fn($t) => $t['asset_type'] !== 'cash' && strtoupper($t['symbol']) === $sym));
            $sess = self::sessionDate($h['market']);
            $daily = self::symbolDaily(
                $symTrades, $q, $sess, self::prevSessionClose($sym, $h['market'], $sess)
            );
            $pnl['daily'] = $daily[0] ?? null;
            if ($daily && $daily[1] !== null) {
                $pnl['change_pct'] = $daily[1];
            }
            $pnl['market'] = $h['market'];
            $pnl['session'] = $q['session'] ?? null;
            $pnl['value'] = $q ? $pnl['quantity'] * $q['price'] : null;
            $pnl['unrealized_pct'] = $q && $pnl['avg_cost'] > 0 ? ($q['price'] - $pnl['avg_cost']) / $pnl['avg_cost'] * 100 : null;
            $rows[$sym] = $pnl;
        }

        $netDeposits = 0.0;
        foreach ($trades as $t) {
            if ($t['asset_type'] === 'cash') {
                $amt = self::toIls($t['quantity'], $t['currency'], $fx);
                $netDeposits += $t['action'] === 'deposit' ? $amt : ($t['action'] === 'withdraw' ? -$amt : 0.0);
            }
        }
        $total = $cashIls + $cashUsd * $fx + $securities;
        $opening = $p['opening_cash_ils'] + $p['opening_cash_usd'] * $fx + $netDeposits;
        $totalPnl = $total - $opening;

        return [
            'fx' => $fx,
            'cash_ils' => $cashIls,
            'cash_usd' => $cashUsd,
            'securities_ils' => $securities,
            'securities_usd' => $fx ? $securities / $fx : 0.0,
            'total_ils' => $total,
            'total_usd' => $fx ? $total / $fx : 0.0,
            'opening_capital_ils' => $opening,
            'investments_pnl_ils' => $investments,
            'total_pnl_ils' => $totalPnl,
            'total_pnl_pct' => $opening > 0 ? $totalPnl / $opening * 100 : 0.0,
            'daily_change_ils' => self::dailyChange($p, $trades, $holdings, $quotes, $fx, $cashIls, $cashUsd),
            'holdings' => array_values($rows),
            'closed' => array_values(array_filter($pnls, fn($r) => !isset($rows[$r['symbol']]) && abs($r['realized']) > self::EPS)),
        ];
    }

    private static function dailyChange(array $p, array $trades, array $holdings, array $quotes, float $fx, float $cashIls, float $cashUsd): float
    {
        $today = self::today();
        $rate = self::fundingRate($trades);
        $ils = $p['opening_cash_ils'];
        $usd = $p['opening_cash_usd'];
        $pos = [];
        $flow = 0.0;
        $notesByKey = [];
        foreach ($trades as $t) {
            if ($t['asset_type'] !== 'cash' && !empty($t['note'])) {
                $notesByKey[Prices::key($t['symbol'], $t['market'])][] = $t['note'];
            }
        }
        foreach ($trades as $t) {
            $date = self::localDate($t);
            if ($date === $today && $t['asset_type'] === 'cash') {
                $amt = self::toIls($t['quantity'], $t['currency'], $fx);
                $flow += $t['action'] === 'deposit' ? $amt : ($t['action'] === 'withdraw' ? -$amt : 0.0);
            }
            if ($t['asset_type'] === 'cash') {
                if ($date >= $today) {
                    continue;
                }
            } else {
                // Stock trades are baselined against the session's trading date, not local midnight:
                // overnight (local date past close, before next pre-market) the session is still "today".
                $session = self::sessionDate($t['market']);
                if ($date >= $session) {
                    continue;
                }
            }
            $gross = $t['quantity'] * $t['price'];
            $delta = 0.0;
            if ($t['asset_type'] === 'cash') {
                $cur = $t['currency'] === 'ILS' ? 'ILS' : 'USD';
                $delta = $t['action'] === 'deposit' ? $t['quantity'] : ($t['action'] === 'withdraw' ? -$t['quantity'] : 0.0);
            } else {
                $key = implode('|', [strtoupper($t['symbol']), $t['market'], $t['currency']]);
                if ($t['action'] === 'buy') {
                    $delta = -($gross + $t['commission']);
                    $pos[$key] = ($pos[$key] ?? 0.0) + $t['quantity'];
                } elseif ($t['action'] === 'sell') {
                    $delta = $gross - $t['commission'];
                    $pos[$key] = max(($pos[$key] ?? 0.0) - $t['quantity'], 0.0);
                } elseif ($t['action'] === 'dividend') {
                    $delta = $gross - $t['commission'];
                }
                [$cur, $delta] = self::fundedDelta($t, $delta, $rate);
            }
            $cur === 'ILS' ? $ils += $delta : $usd += $delta;
        }

        $start = $ils + $usd * $fx;
        foreach ($pos as $key => $qty) {
            if ($qty <= self::EPS) {
                continue;
            }
            [$sym, $market, $cur] = explode('|', $key);
            $q = $quotes[Prices::key($sym, $market)] ?? null;
            $session = self::sessionDate($market);
            $prev = self::prevSessionClose($sym, $market, $session) ?? $q['prev_close'] ?? null;
            if ($prev !== null) {
                $ratio = self::splitRatioOnDate($notesByKey[Prices::key($sym, $market)] ?? [], $session);
                if ($ratio && abs(($q['price'] ?? 0) - $prev / $ratio) < abs(($q['price'] ?? 0) - $prev)) {
                    $prev /= $ratio;
                }
                $start += self::toIls($qty * $prev, $cur, $fx);
            }
        }

        $end = $cashIls + $cashUsd * $fx;
        foreach ($holdings as $h) {
            $q = $quotes[Prices::key($h['symbol'], $h['market'])] ?? null;
            if ($q) {
                $end += self::toIls($h['quantity'] * $q['price'], $h['currency'], $fx);
            }
        }
        return $end - $start - $flow;
    }

    /**
     * Realized P&L for one calendar year. Average cost is carried over the whole history (positions bought in
     * earlier years keep their basis); each realization is converted to ILS at the FX of its own date.
     * Commissions are already inside the realized amounts, so they are reported, not deducted a second time.
     * @param float|callable(string):float $fx USD/ILS rate, or a function of the trade date (Y-m-d)
     */
    public static function taxReport(array $trades, int $year, float|callable $fx): array
    {
        $rate = is_callable($fx) ? $fx : fn(string $d) => $fx;
        $toIls = fn(float $amount, string $currency, string $date) => $currency === 'ILS' ? $amount : $amount * $rate($date);
        usort($trades, fn($a, $b) => [$a['ts'], $a['id'] ?? 0] <=> [$b['ts'], $b['id'] ?? 0]);
        $buckets = [];
        $bySymbol = [];
        $commIls = 0.0;
        foreach ($trades as $t) {
            if ($t['asset_type'] === 'cash') {
                continue;
            }
            $date = self::localDate($t);
            $inYear = (int) substr($date, 0, 4) === $year;
            $key = strtoupper($t['symbol']);
            $buckets[$key] ??= ['qty' => 0.0, 'cost' => 0.0, 'comm' => 0.0];
            $b = &$buckets[$key];
            if ($t['action'] === 'buy') {
                $b['cost'] += $t['quantity'] * $t['price'] + $t['commission'];
                $b['comm'] += $t['commission'];
                $b['qty'] += $t['quantity'];
            } elseif ($t['action'] === 'sell' && $b['qty'] > self::EPS) {
                $sold = min($t['quantity'], $b['qty']);
                $share = $sold / $b['qty'];
                $basis = $b['cost'] * $share;
                $buyComm = $b['comm'] * $share;
                $b['cost'] -= $basis;
                $b['comm'] -= $buyComm;
                $b['qty'] -= $sold;
                if ($inYear) {
                    $bySymbol[$key] = ($bySymbol[$key] ?? 0.0) + $toIls($t['price'] * $sold - $t['commission'] - $basis, $t['currency'], $date);
                    $commIls += $toIls($t['commission'] + $buyComm, $t['currency'], $date);
                }
            } elseif ($t['action'] === 'dividend' && $inYear) {
                $bySymbol[$key] = ($bySymbol[$key] ?? 0.0) + $toIls($t['quantity'] * $t['price'] - $t['commission'], $t['currency'], $date);
                $commIls += $toIls($t['commission'], $t['currency'], $date);
            }
            unset($b);
        }
        $bySymbol = array_filter($bySymbol, fn($v) => abs($v) > self::EPS);
        arsort($bySymbol, SORT_NUMERIC);
        $taxable = array_sum($bySymbol);
        $tax = max($taxable, 0.0) * 0.25;
        return [
            'year' => $year, 'gross' => $taxable + $commIls, 'commissions' => $commIls,
            'taxable' => $taxable, 'tax' => $tax, 'net' => $taxable - $tax,
            'by_symbol' => $bySymbol,
        ];
    }
}
