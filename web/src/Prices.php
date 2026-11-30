<?php
declare(strict_types=1);

/** Quotes from the Yahoo chart API (US incl. pre/post market, IL as .TA, FX); Finnhub is the US fallback. File-cached. */
final class Prices
{
    private const UA = 'Mozilla/5.0 (compatible; StockbotWeb/1.0)';
    private const FALLBACK_FX = 3.7;

    public function __construct(private string $cacheDir, private int $ttl, private ?string $finnhubKey)
    {
    }

    public static function key(string $symbol, string $market): string
    {
        return $market . ':' . strtoupper($symbol);
    }

    public function usdIls(): float
    {
        $q = $this->quotes([['USDILS=X', 'FX']])[self::key('USDILS=X', 'FX')] ?? null;
        return $q ? $q['price'] : self::FALLBACK_FX;
    }

    /**
     * @param list<array{0:string,1:string}> $pairs [symbol, market]
     * @return array<string, array{price:float, prev_close:?float, change_pct:float}|null>
     */
    public function quotes(array $pairs, bool $fresh = false): array
    {
        $out = [];
        $missing = [];
        foreach ($pairs as [$symbol, $market]) {
            $k = self::key($symbol, $market);
            if (array_key_exists($k, $out)) {
                continue;
            }
            $out[$k] = $fresh ? null : $this->cached($k);
            if ($out[$k] === null) {
                $missing[$k] = [strtoupper($symbol), $market];
            }
        }
        if (!$missing) {
            return $out;
        }

        $first = [];
        foreach ($missing as $k => [$symbol, $market]) {
            $first[$k] = $this->yahooUrl($symbol, $market);
        }
        $t0 = microtime(true);
        $bodies = $this->multiGet($first);
        prof_add('quotes', (microtime(true) - $t0) * 1000, count($first));
        $retry = [];
        foreach ($missing as $k => [$symbol, $market]) {
            $out[$k] = $this->parseYahoo($bodies[$k] ?? null, $market === 'US');
            if ($out[$k] === null && $market === 'US' && $this->finnhubKey) {
                $retry[$k] = $this->finnhubUrl($symbol);
            }
        }
        if ($retry) {
            foreach ($this->multiGet($retry) as $k => $body) {
                $out[$k] = $this->parseFinnhub($body);
            }
        }
        foreach ($missing as $k => $_) {
            if ($out[$k] !== null) {
                $this->store($k, $out[$k]);
            } elseif ($fresh) {
                $out[$k] = $this->cached($k, true);
            }
        }
        return $out;
    }

    /** Daily USD/ILS closes since $fromDate. @return array<string,float> Y-m-d => rate, ascending */
    public function fxHistory(string $fromDate): array
    {
        return $this->dailyCloses('USDILS=X', 'FX', $fromDate);
    }

    /** Daily closes since $fromDate (Yahoo), cached 12h per symbol and start year. @return array<string,float> Y-m-d => close */
    public function dailyCloses(string $symbol, string $market, string $fromDate): array
    {
        $ysym = $market === 'IL' && !str_ends_with($symbol, '.TA') ? $symbol . '.TA' : $symbol;
        $key = 'hist:' . $ysym . ':' . substr($fromDate, 0, 4);
        $c = $this->cached($key, true);
        if ($c && time() - (int) $c['ts'] < 43200 && isset($c['data'])) {
            return $c['data'];
        }
        $from = (new DateTimeImmutable(substr($fromDate, 0, 4) . '-01-01'))->modify('-10 days')->getTimestamp();
        $url = 'https://query1.finance.yahoo.com/v8/finance/chart/' . rawurlencode($ysym) . '?period1=' . $from . '&period2=' . time() . '&interval=1d';
        $j = json_decode((string) ($this->multiGet(['x' => $url])['x'] ?? ''), true);
        $res = $j['chart']['result'][0] ?? null;
        $tz = new DateTimeZone($res['meta']['exchangeTimezoneName'] ?? 'UTC');
        $out = [];
        foreach ($res['timestamp'] ?? [] as $i => $ts) {
            $close = $res['indicators']['quote'][0]['close'][$i] ?? null;
            if ($close !== null && $close > 0) {
                $out[(new DateTimeImmutable('@' . $ts))->setTimezone($tz)->format('Y-m-d')] = (float) $close;
            }
        }
        if ($out) {
            ksort($out);
            $this->store($key, ['ts' => time(), 'data' => $out]);
        } elseif ($c) {
            return $c['data'] ?? [];
        }
        return $out;
    }

    /** Rate lookup over fxHistory(): the last close on or before each date, else $fallback. @return callable(string):float */
    public function fxAt(string $fromDate, float $fallback): callable
    {
        $hist = $this->fxHistory($fromDate);
        return function (string $date) use ($hist, $fallback): float {
            $best = null;
            foreach ($hist as $d => $r) {
                if ($d > $date) {
                    break;
                }
                $best = $r;
            }
            return $best ?? $fallback;
        };
    }

    /** Historical closes for charts: range '1d'|'5d'|'1mo'. @return list<array{0:int,1:float}> [ts, close] */
    public function chart(string $symbol, string $market, string $range): array
    {
        if ($market === 'IL' && !str_ends_with($symbol, '.TA')) {
            $symbol .= '.TA';
        }
        $interval = ['1d' => '5m', '5d' => '30m', '1mo' => '1d'][$range] ?? '1d';
        $url = 'https://query1.finance.yahoo.com/v8/finance/chart/' . rawurlencode($symbol)
            . '?range=' . $range . '&interval=' . $interval . '&includePrePost=' . ($range === '1d' && $market === 'US' ? 'true' : 'false');
        $body = $this->multiGet(['x' => $url])['x'] ?? null;
        $j = $body ? json_decode($body, true) : null;
        $res = $j['chart']['result'][0] ?? null;
        if (!$res) {
            return [];
        }
        $ts = $res['timestamp'] ?? [];
        $closes = $res['indicators']['quote'][0]['close'] ?? [];
        $out = [];
        foreach ($ts as $i => $t) {
            if (isset($closes[$i]) && $closes[$i] > 0) {
                $out[] = [(int) $t, (float) $closes[$i]];
            }
        }
        return $out;
    }

    /** OHLCV bars: [[ts, open, high, low, close, volume], ...]. */
    public function chartOhlc(string $symbol, string $market, string $range): array
    {
        if ($market === 'IL' && !str_ends_with($symbol, '.TA')) {
            $symbol .= '.TA';
        }
        $interval = ['1d' => '5m', '5d' => '30m', '1mo' => '1d'][$range] ?? '1d';
        $url = 'https://query1.finance.yahoo.com/v8/finance/chart/' . rawurlencode($symbol)
            . '?range=' . $range . '&interval=' . $interval . '&includePrePost=' . ($range === '1d' && $market === 'US' ? 'true' : 'false');
        $body = $this->multiGet(['x' => $url])['x'] ?? null;
        $j = $body ? json_decode($body, true) : null;
        $res = $j['chart']['result'][0] ?? null;
        if (!$res) {
            return [];
        }
        $ts = $res['timestamp'] ?? [];
        $q = $res['indicators']['quote'][0] ?? [];
        $out = [];
        foreach ($ts as $i => $t) {
            $o = $q['open'][$i] ?? null;
            $h = $q['high'][$i] ?? null;
            $l = $q['low'][$i] ?? null;
            $c = $q['close'][$i] ?? null;
            if ($o !== null && $h !== null && $l !== null && $c !== null && $c > 0) {
                $out[] = [(int) $t, (float) $o, (float) $h, (float) $l, (float) $c, (int) ($q['volume'][$i] ?? 0)];
            }
        }
        return $out;
    }

    private const EVENTS_TTL = 21600; // 6h

    /** Dividends and splits from Yahoo chart events: past year + announced (up to ~3mo ahead). Cached 6h. */
    public function events(string $symbol, string $market): array
    {
        $key = 'events:' . strtoupper($symbol) . ':' . $market;
        $c = $this->cached($key, true);
        if ($c && time() - (int) $c['ts'] < self::EVENTS_TTL && isset($c['data'])) {
            return $c['data'];
        }
        $sym = $market === 'IL' && !str_ends_with($symbol, '.TA') ? $symbol . '.TA' : $symbol;
        $body = $this->multiGet(['x' => $this->eventsUrl($sym)])['x'] ?? null;
        $data = self::parseEvents($body);
        $this->store($key, ['ts' => time(), 'data' => $data]);
        return $data;
    }

    /** Events for many (symbol, market) pairs; one curl-multi batch for the uncached. @return array<string,array> */
    public function eventsFor(array $pairs): array
    {
        $out = $missing = [];
        foreach ($pairs as [$symbol, $market]) {
            $key = 'events:' . strtoupper($symbol) . ':' . $market;
            $c = $this->cached($key, true);
            if ($c && time() - (int) $c['ts'] < self::EVENTS_TTL && isset($c['data'])) {
                $out[self::key($symbol, $market)] = $c['data'];
            } else {
                $missing[self::key($symbol, $market)] = $this->eventsUrl($market === 'IL' && !str_ends_with($symbol, '.TA') ? $symbol . '.TA' : $symbol);
            }
        }
        foreach ($this->multiGet($missing) as $k => $body) {
            [$symbol, $market] = explode(':', $k, 2);
            $data = self::parseEvents($body);
            $out[$k] = $data;
            $this->store('events:' . strtoupper($symbol) . ':' . $market, ['ts' => time(), 'data' => $data]);
        }
        return $out;
    }

    private function eventsUrl(string $symbol): string
    {
        return 'https://query1.finance.yahoo.com/v8/finance/chart/' . rawurlencode($symbol)
            . '?period1=' . (time() - 366 * 86400) . '&period2=' . (time() + 92 * 86400) . '&interval=1d&events=div%2Csplit';
    }

    private static function parseEvents(?string $body): array
    {
        $j = $body ? json_decode($body, true) : null;
        $ev = $j['chart']['result'][0]['events'] ?? [];
        $fmt = fn(array $e) => array_values(array_map(
            fn($x) => ['date' => date('Y-m-d', (int) $x['date']), 'amount' => (float) ($x['amount'] ?? 0), 'ratio' => $x['splitRatio'] ?? null],
            $e ?: []
        ));
        return ['dividends' => $fmt($ev['dividends'] ?? []), 'splits' => $fmt($ev['splits'] ?? [])];
    }

    private function finnhubUrl(string $symbol): string
    {
        return 'https://finnhub.io/api/v1/quote?symbol=' . rawurlencode($symbol) . '&token=' . rawurlencode((string) $this->finnhubKey);
    }

    private function yahooUrl(string $symbol, string $market): string
    {
        if ($market === 'IL' && !str_ends_with($symbol, '.TA')) {
            $symbol .= '.TA';
        }
        $url = 'https://query1.finance.yahoo.com/v8/finance/chart/' . rawurlencode($symbol);
        return $market === 'US' ? $url . '?range=1d&interval=1m&includePrePost=true' : $url . '?range=1d&interval=1d';
    }

    private function quote(float $price, ?float $prev, array $extra = []): array
    {
        return ['price' => $price, 'prev_close' => $prev, 'change_pct' => $prev ? ($price - $prev) / $prev * 100 : 0.0, 'ts' => time()] + $extra;
    }

    private function parseFinnhub(?string $body): ?array
    {
        $j = $body ? json_decode($body, true) : null;
        $price = is_array($j) ? (float) ($j['c'] ?? 0) : 0.0;
        return $price > 0 ? $this->quote($price, (float) ($j['pc'] ?? 0) ?: null) : null;
    }

    /**
     * US quotes use the 1-minute series with pre/post market, so the price is the latest trade in any session.
     * Previous close follows the bot: before the regular session opens it is the last regular close.
     */
    private function parseYahoo(?string $body, bool $extended): ?array
    {
        $j = $body ? json_decode($body, true) : null;
        $res = $j['chart']['result'][0] ?? null;
        $meta = $res['meta'] ?? null;
        $regular = (float) ($meta['regularMarketPrice'] ?? 0);
        if (!$meta || $regular <= 0) {
            return null;
        }
        $prev = (float) ($meta['previousClose'] ?? $meta['chartPreviousClose'] ?? 0) ?: null;
        $tp = $meta['currentTradingPeriod'] ?? [];
        $extra = [];
        if (isset($tp['regular']['start'])) {
            $tz = new DateTimeZone($meta['exchangeTimezoneName'] ?? 'UTC');
            $extra['trade_date'] = (new DateTimeImmutable('@' . $tp['regular']['start']))->setTimezone($tz)->format('Y-m-d');
            $extra['session_start'] = (int) $tp['regular']['start'];
            if (isset($tp['regular']['end'])) {
                $extra['session_end'] = (int) $tp['regular']['end'];
            }
        }
        if (!$extended) {
            return $this->quote($regular, $prev, $extra);
        }

        $price = $regular;
        foreach (array_reverse($res['indicators']['quote'][0]['close'] ?? []) as $c) {
            if ($c !== null && $c > 0) {
                $price = (float) $c;
                break;
            }
        }
        $now = time();
        $in = fn(string $s) => isset($tp[$s]['start'], $tp[$s]['end']) && $now >= $tp[$s]['start'] && $now < $tp[$s]['end'];
        $session = $in('regular') ? 'regular' : ($in('pre') ? 'pre' : ($in('post') ? 'post' : 'closed'));
        if (isset($tp['regular']['start']) && $now < $tp['regular']['start']) {
            $prev = $regular;
        }
        return $this->quote($price, $prev, ['session' => $session, 'regular_price' => $regular] + $extra);
    }

    private function cached(string $key, bool $stale = false): ?array
    {
        $f = $this->cacheFile($key);
        if (!is_file($f) || (!$stale && time() - filemtime($f) >= $this->ttl)) {
            return null;
        }
        $q = json_decode((string) file_get_contents($f), true);
        if (!is_array($q)) {
            return null;
        }
        $q['ts'] ??= filemtime($f);
        return $q;
    }

    private function store(string $key, array $quote): void
    {
        if (!is_dir($this->cacheDir) && !@mkdir($this->cacheDir, 0775, true) && !is_dir($this->cacheDir)) {
            return;
        }
        $tmp = tempnam($this->cacheDir, 'q');
        if ($tmp !== false && file_put_contents($tmp, json_encode($quote)) !== false) {
            rename($tmp, $this->cacheFile($key));
        }
    }

    private function cacheFile(string $key): string
    {
        return $this->cacheDir . '/q_' . md5($key) . '.json';
    }

    /** @param array<string,string> $urls @return array<string,?string> */
    private function multiGet(array $urls): array
    {
        $mh = curl_multi_init();
        $handles = [];
        foreach ($urls as $k => $url) {
            $ch = curl_init($url);
            curl_setopt_array($ch, [
                CURLOPT_RETURNTRANSFER => true,
                CURLOPT_TIMEOUT => 8,
                CURLOPT_CONNECTTIMEOUT => 4,
                CURLOPT_FOLLOWLOCATION => true,
                CURLOPT_USERAGENT => self::UA,
                CURLOPT_ENCODING => '',
            ]);
            curl_multi_add_handle($mh, $ch);
            $handles[$k] = $ch;
        }
        do {
            $status = curl_multi_exec($mh, $active);
            if ($active) {
                curl_multi_select($mh, 1.0);
            }
        } while ($active && $status === CURLM_OK);

        $out = [];
        foreach ($handles as $k => $ch) {
            $body = curl_multi_getcontent($ch);
            $out[$k] = curl_getinfo($ch, CURLINFO_HTTP_CODE) === 200 && is_string($body) ? $body : null;
            curl_multi_remove_handle($mh, $ch);
            curl_close($ch);
        }
        curl_multi_close($mh);
        return $out;
    }
}
