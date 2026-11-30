<?php
declare(strict_types=1);

/**
 * Exchange calendars. NYSE holidays are computed from the exchange rules (any year);
 * TASE closures come from the bot's synced file src/market/data/tase_holidays.txt.
 * TASE trades Monday–Friday since January 2026.
 */
final class Calendar
{
    private const TASE_FILE = WEB_ROOT . '/../src/market/data/tase_holidays.txt';

    /** NYSE full-day closures for a year: Y-m-d => Hebrew name. */
    public static function usHolidays(int $year): array
    {
        static $memo = [];
        if (isset($memo[$year])) {
            return $memo[$year];
        }
        $d = fn(int $m, int $day) => new DateTimeImmutable(sprintf('%04d-%02d-%02d', $year, $m, $day));
        $out = [];
        $add = function (?DateTimeImmutable $day, string $name) use (&$out, $year) {
            if ($day && (int) $day->format('Y') === $year) {
                $out[$day->format('Y-m-d')] = $name;
            }
        };

        // New Year's Day: a Saturday holiday is not observed on the preceding Friday (NYSE rule).
        $ny = $d(1, 1);
        $add(match ((int) $ny->format('N')) { 6 => null, 7 => $ny->modify('+1 day'), default => $ny }, 'ראש השנה');
        $add(self::nthWeekday($year, 1, 1, 3), 'יום מרטין לותר קינג');
        $add(self::nthWeekday($year, 2, 1, 3), 'יום הנשיאים');
        $add(self::easter($year)->modify('-2 days'), 'יום השישי הטוב');
        $add(self::lastWeekday($year, 5, 1), 'יום הזיכרון');
        if ($year >= 2022) {
            $add(self::observed($d(6, 19)), 'יום האמנציפציה');
        }
        $add(self::observed($d(7, 4)), 'יום העצמאות');
        $add(self::nthWeekday($year, 9, 1, 1), 'יום העבודה');
        $add(self::nthWeekday($year, 11, 4, 4), 'חג ההודיה');
        $add(self::observed($d(12, 25)), 'חג המולד');
        ksort($out);
        return $memo[$year] = $out;
    }

    /** NYSE 13:00 ET early closes for a year. @return list<string> */
    public static function usEarlyCloses(int $year): array
    {
        $out = [];
        $jul3 = new DateTimeImmutable("$year-07-03");
        if ((int) $jul3->format('N') <= 4) {
            $out[] = $jul3->format('Y-m-d');
        }
        $out[] = self::nthWeekday($year, 11, 4, 4)->modify('+1 day')->format('Y-m-d');
        $dec24 = new DateTimeImmutable("$year-12-24");
        if ((int) $dec24->format('N') <= 4) {
            $out[] = $dec24->format('Y-m-d');
        }
        sort($out);
        return $out;
    }

    /** TASE full-day closures: Y-m-d => name. */
    public static function ilHolidays(): array
    {
        static $memo = null;
        if ($memo !== null) {
            return $memo;
        }
        $memo = [];
        foreach (is_file(self::TASE_FILE) ? file(self::TASE_FILE, FILE_IGNORE_NEW_LINES | FILE_SKIP_EMPTY_LINES) : [] as $line) {
            $line = trim($line);
            if (preg_match('/^\d{4}-\d{2}-\d{2}$/', $line)) {
                $memo[$line] = 'חג';
            }
        }
        return $memo;
    }

    public static function isUsTradingDay(DateTimeImmutable $day): bool
    {
        return (int) $day->format('N') <= 5 && !isset(self::usHolidays((int) $day->format('Y'))[$day->format('Y-m-d')]);
    }

    public static function isIlTradingDay(DateTimeImmutable $day): bool
    {
        return (int) $day->format('N') <= 5 && !isset(self::ilHolidays()[$day->format('Y-m-d')]);
    }

    /** Fallback TASE regular session [open, close] as Hi ints when no live quote window is available. */
    public static function ilSessionHours(DateTimeImmutable $day): array
    {
        return (int) $day->format('N') === 5 ? [1000, 1400] : [1000, 1730];
    }

    private static function observed(DateTimeImmutable $day): DateTimeImmutable
    {
        return match ((int) $day->format('N')) {
            6 => $day->modify('-1 day'),
            7 => $day->modify('+1 day'),
            default => $day,
        };
    }

    /** n-th ISO weekday ($dow 1=Mon) of a month. */
    private static function nthWeekday(int $year, int $month, int $dow, int $n): DateTimeImmutable
    {
        $first = new DateTimeImmutable(sprintf('%04d-%02d-01', $year, $month));
        $offset = ($dow - (int) $first->format('N') + 7) % 7;
        return $first->modify('+' . ($offset + 7 * ($n - 1)) . ' days');
    }

    private static function lastWeekday(int $year, int $month, int $dow): DateTimeImmutable
    {
        $last = (new DateTimeImmutable(sprintf('%04d-%02d-01', $year, $month)))->modify('last day of this month');
        $offset = ((int) $last->format('N') - $dow + 7) % 7;
        return $last->modify("-$offset days");
    }

    /** Western Easter Sunday (anonymous Gregorian algorithm). */
    private static function easter(int $y): DateTimeImmutable
    {
        $a = $y % 19;
        $b = intdiv($y, 100);
        $c = $y % 100;
        $d = intdiv($b, 4);
        $e = $b % 4;
        $f = intdiv($b + 8, 25);
        $g = intdiv($b - $f + 1, 3);
        $h = (19 * $a + $b - $d - $g + 15) % 30;
        $i = intdiv($c, 4);
        $k = $c % 4;
        $l = (32 + 2 * $e + 2 * $i - $h - $k) % 7;
        $m = intdiv($a + 11 * $h + 22 * $l, 451);
        $month = intdiv($h + $l - 7 * $m + 114, 31);
        $day = (($h + $l - 7 * $m + 114) % 31) + 1;
        return new DateTimeImmutable(sprintf('%04d-%02d-%02d', $y, $month, $day));
    }
}
