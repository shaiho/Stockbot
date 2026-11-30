<?php
declare(strict_types=1);

// Intraday value: bars that exist for only one symbol must not drop the other holdings out of the total.
$us = ['v' => 10.0, 'm' => [100 => 50.0, 400 => 51.0, 437 => 52.0]];      // last bar is a live tick at an odd time
$il = ['v' => 2.0, 'm' => [200 => 1000.0, 300 => 1010.0]];               // market closes earlier
$none = ['v' => 3.0, 'm' => [], 'const' => 7.0];                         // no intraday bars: use quote price
$series = Calc::intradayValue(100.0, [$us, $il, $none]);
check('intraday timeline', array_column($series, 0), [100, 200, 300, 400, 437]);
check('intraday values', array_column($series, 1), [
    100 + 500 + 2000 + 21,   // IL not trading yet: back-filled with its first bar
    100 + 500 + 2000 + 21,
    100 + 500 + 2020 + 21,
    100 + 510 + 2020 + 21,   // IL forward-filled after its close
    100 + 520 + 2020 + 21,   // live tick: total stays whole (the old code dropped to one portfolio here)
]);
