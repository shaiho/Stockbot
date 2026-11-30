<?php
declare(strict_types=1);

/**
 * Runs tests/fixtures/*.json against web/src/Calc.php (the same fixtures the pytest suite runs
 * against the bot), plus web-only checks. Usage: php tests/php/run.php   (exit code 1 on failure)
 */

const WEB_ROOT = __DIR__ . '/../../web';
date_default_timezone_set('Asia/Jerusalem');
require WEB_ROOT . '/src/Prices.php';
require WEB_ROOT . '/src/Calc.php';
require WEB_ROOT . '/src/Calendar.php';

$failures = 0;
$checks = 0;

function same(mixed $actual, mixed $want): bool
{
    if (is_float($want) || is_int($want)) {
        return (is_float($actual) || is_int($actual)) && abs((float) $actual - (float) $want) < 1e-6;
    }
    if (is_array($want)) {
        if (!is_array($actual) || count($actual) !== count($want)) {
            return false;
        }
        foreach ($want as $k => $v) {
            if (!array_key_exists($k, $actual) || !same($actual[$k], $v)) {
                return false;
            }
        }
        return true;
    }
    return $actual === $want;
}

function check(string $label, mixed $actual, mixed $want): void
{
    global $failures, $checks;
    $checks++;
    if (!same($actual, $want)) {
        $failures++;
        fwrite(STDERR, "FAIL $label: got " . json_encode($actual) . ', want ' . json_encode($want) . "\n");
    }
}

function trades(array $data): array
{
    return array_map(fn(array $t) => [
        'id' => $t['id'], 'symbol' => $t['symbol'], 'market' => $t['market'], 'asset_type' => $t['asset_type'],
        'action' => $t['action'], 'quantity' => (float) $t['quantity'], 'price' => (float) $t['price'],
        'currency' => $t['currency'], 'commission' => (float) $t['commission'],
        'ts' => new DateTimeImmutable($t['timestamp']), 'note' => null,
    ], $data['trades']);
}

foreach (glob(__DIR__ . '/../fixtures/*.json') as $file) {
    $name = basename($file, '.json');
    $data = json_decode((string) file_get_contents($file), true);
    $trades = trades($data);

    if (isset($data['symbol_pnl'])) {
        $c = $data['symbol_pnl'];
        $pnl = Calc::symbolPnl($trades, $c['symbol'], ['price' => (float) $c['quote_price'], 'change_pct' => 0.0]);
        foreach ($c['expect'] as $field => $want) {
            check("$name symbol_pnl.$field", $pnl[$field], $want);
        }
    }
    if (isset($data['tax'])) {
        $c = $data['tax'];
        $fx = $c['fx'] ?? null;
        if (isset($c['fx_history'])) {
            $hist = $c['fx_history'];
            ksort($hist);
            $fx = function (string $d) use ($hist): float {
                $best = 0.0;
                foreach ($hist as $k => $r) {
                    if ($k > $d) {
                        break;
                    }
                    $best = (float) $r;
                }
                return $best;
            };
        }
        $r = Calc::taxReport($trades, $c['year'], is_callable($fx) ? $fx : (float) $fx);
        $actual = ['by_symbol' => $r['by_symbol'], 'commissions' => $r['commissions'], 'gross' => $r['gross'],
            'taxable' => $r['taxable'], 'tax' => $r['tax'], 'net' => $r['net']];
        foreach ($c['expect'] as $field => $want) {
            check("$name tax.$field", $actual[$field], $want);
        }
    }
}

// Calendar: NYSE rules reproduce the published 2026 schedule; TASE trades Mon–Fri.
check('nyse 2026', array_keys(Calendar::usHolidays(2026)), ['2026-01-01', '2026-01-19', '2026-02-16', '2026-04-03', '2026-05-25',
    '2026-06-19', '2026-07-03', '2026-09-07', '2026-11-26', '2026-12-25']);
check('nyse 2027 juneteenth observed', isset(Calendar::usHolidays(2027)['2027-06-18']), true);
check('nyse 2028 new year on saturday not observed', isset(Calendar::usHolidays(2027)['2027-12-31']), false);
check('nyse early 2026', Calendar::usEarlyCloses(2026), ['2026-11-27', '2026-12-24']);
check('tase friday trades', Calendar::isIlTradingDay(new DateTimeImmutable('2026-11-27')), true);
check('tase sunday closed', Calendar::isIlTradingDay(new DateTimeImmutable('2026-11-29')), false);

foreach (glob(__DIR__ . '/test_*.php') as $extra) {
    require $extra;
}

echo "$checks checks, $failures failed\n";
exit($failures ? 1 : 0);
