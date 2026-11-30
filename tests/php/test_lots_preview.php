<?php
declare(strict_types=1);

// Web-only: open lots and the sell preview, on the NVD history from tests/fixtures/nvd_avg_cost.json.
$nvd = trades(json_decode((string) file_get_contents(__DIR__ . '/../fixtures/nvd_avg_cost.json'), true));

$lots = Calc::openLots($nvd, 'NVD');
check('lots count', count($lots), 3);
check('lots qty', array_column($lots, 'qty'), [250.0, 250.0, 500.0]);
check('lots unit cost', array_column($lots, 'unit_cost'), [6.51, 3.61, 3.225]);
check('lots total cost = qty x avg', array_sum(array_column($lots, 'cost')), 1000 * 4.1425);

$portfolio = ['commission_min_usd' => 5.0, 'commission_min_ils' => 0.0, 'commission_extra_type' => 'fixed', 'commission_extra_value' => 0.0];
$beforeSale = array_slice($nvd, 0, -1);
$pv = Calc::sellPreview($portfolio, $beforeSale, 'NVD', 'US', 1000, 4.05);
check('preview realized', $pv['realized'], -97.5);
check('preview realized after', $pv['realized_after'], 2607.5);
check('preview qty after', $pv['qty_after'], 1000.0);
check('preview commission from rule', $pv['commission'], 5.0);
check('preview breakeven', $pv['breakeven'], 4.1425 + 0.005);
check('preview exceeds', Calc::sellPreview($portfolio, $beforeSale, 'NVD', 'US', 2500, 4.05)['exceeds'], true);
check('preview no position', Calc::sellPreview($portfolio, $beforeSale, 'NVD', 'IL', 10, 4.05)['ok'], false);
