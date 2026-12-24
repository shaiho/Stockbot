<?php
$labels = ['buy' => 'קנייה', 'sell' => 'מכירה', 'dividend' => 'דיבידנד', 'deposit' => 'הפקדה', 'withdraw' => 'משיכה'];
$pid = $p['id'];
?>
<div class="head">
  <h1><?= h($p['name']) ?></h1>
  <a href="?p=dashboard">← כל התיקים</a>
</div>
<?php require __DIR__ . '/_refresh.php'; ?>

<div class="stats">
  <div class="card"><span>שווי כולל</span><b><?= money($sum['total_ils']) ?></b><small><?= money($sum['total_usd'], 'USD') ?> · $1 = ₪<?= number_format($sum['fx'], 3) ?></small></div>
  <div class="card"><span>שווי ניירות ערך</span><b><?= money($sum['securities_ils']) ?></b><small><?= money($sum['securities_usd'], 'USD') ?> · בלי מזומן</small></div>
  <div class="card"><span>רווח/הפסד כולל</span><b class="<?= tone($sum['total_pnl_ils']) ?>"><?= money($sum['total_pnl_ils'], 'ILS', true) ?></b><small><?= pct($sum['total_pnl_pct']) ?> על הון <?= money($sum['opening_capital_ils']) ?></small></div>
  <div class="card"><span>שינוי יומי</span><b class="<?= tone($sum['daily_change_ils']) ?>"><?= money($sum['daily_change_ils'], 'ILS', true) ?></b></div>
  <div class="card"><span>רווח מהשקעות</span><b class="<?= tone($sum['investments_pnl_ils']) ?>"><?= money($sum['investments_pnl_ils'], 'ILS', true) ?></b><small>ממומש + לא ממומש</small></div>
  <div class="card"><span>מזומן</span><b><?= money($sum['cash_ils']) ?></b><small><?= money($sum['cash_usd'], 'USD') ?></small></div>
</div>

<section>
  <h2>החזקות</h2>
  <?php if (!$sum['holdings']): ?>
    <p class="muted">אין החזקות פתוחות.</p>
  <?php else: ?>
  <div class="scroll"><table class="sortable">
    <thead><tr>
      <th data-sort="symbol" data-type="t">סימול</th><th data-sort="quantity">כמות</th><th data-sort="avg_cost">עלות ממוצעת</th><th data-sort="price">מחיר</th>
      <th data-sort="change_pct">יומי %</th><th data-sort="daily">שינוי יומי</th><th data-sort="value" class="sortable">שווי</th><th data-sort="weight">משקל %</th>
      <th data-sort="unrealized">שינוי מקנייה</th><th data-sort="unrealized_pct">שינוי מקנייה %</th><th data-sort="realized">ממומש</th><th data-sort="commissions">עמלות</th><th></th>
    </tr></thead>
    <tbody id="holdings-body">
    <?php foreach ($sum['holdings'] as $r): $c = $r['currency'];
      $valueIls = $r['value'] !== null ? $r['value'] * ($c === 'ILS' ? 1 : $sum['fx']) : null;
      $weight = $valueIls !== null && $sum['total_ils'] > 0 ? $valueIls / $sum['total_ils'] * 100 : null; ?>
      <tr data-symbol="<?= h($r['symbol']) ?>" data-quantity="<?= $r['quantity'] ?>" data-avg_cost="<?= $r['avg_cost'] ?>" data-price="<?= (string) ($r['price'] ?? '') ?>" data-change_pct="<?= (string) ($r['change_pct'] ?? '') ?>" data-daily="<?= (string) ($r['daily'] ?? '') ?>" data-value="<?= (string) ($r['value'] ?? '') ?>" data-weight="<?= (string) ($weight ?? '') ?>" data-unrealized="<?= $r['unrealized'] ?>" data-unrealized_pct="<?= (string) ($r['unrealized_pct'] ?? '') ?>" data-realized="<?= $r['realized'] ?>" data-commissions="<?= $r['commissions'] ?>">
        <td><a href="?p=symbol&symbol=<?= h($r['symbol']) ?>&market=<?= h($r['market']) ?>"><b><?= h($r['symbol']) ?></b></a> <small class="muted"><?= h($r['market']) ?></small></td>
        <td><?= qty($r['quantity']) ?></td>
        <td><?= money($r['avg_cost'], $c) ?></td>
        <td><?= $r['price'] === null ? '<span class="neg">אין מחיר</span>' : money($r['price'], $c) . session_badge($r['session']) ?></td>
        <td class="<?= tone($r['change_pct']) ?>"><?= pct($r['change_pct']) ?></td>
        <td class="<?= tone($r['daily']) ?>"><?= $r['daily'] === null ? '—' : money($r['daily'], $c, true) ?></td>
        <td><?= $r['value'] === null ? '—' : money($r['value'], $c) ?></td>
        <td><?= $weight === null ? '—' : number_format($weight, 1) . '%' ?></td>
        <td class="<?= tone($r['unrealized']) ?>"><?= $r['price'] === null ? '—' : money($r['unrealized'], $c, true) ?></td>
        <td class="<?= tone($r['unrealized_pct']) ?>"><?= pct($r['unrealized_pct']) ?></td>
        <td class="<?= tone($r['realized']) ?>"><?= money($r['realized'], $c, true) ?></td>
        <td><?= money($r['commissions'], $c) ?></td>
        <td class="actions">
          <button type="button" class="link quick-add" data-symbol="<?= h($r['symbol']) ?>" data-market="<?= h($r['market']) ?>" data-price="<?= h((string) ($r['price'] ?? '')) ?>" data-qty="<?= h((string) $r['quantity']) ?>" title="עסקה מהירה">+</button>
          <button type="button" class="link quick-order" data-symbol="<?= h($r['symbol']) ?>" data-market="<?= h($r['market']) ?>" data-price="<?= h((string) ($r['price'] ?? '')) ?>" data-qty="<?= h((string) $r['quantity']) ?>" title="הוראת לימיט">הוראה</button>
          <button type="button" class="link quick-div" data-symbol="<?= h($r['symbol']) ?>" data-market="<?= h($r['market']) ?>" title="דיבידנד">דיב</button>
          <a href="?p=alerts&symbol=<?= h($r['symbol']) ?>&market=<?= h($r['market']) ?>" title="התראה">התר</a>
        </td>
      </tr>
    <?php endforeach; ?>
    </tbody>
  </table></div>
  <?php endif; ?>
  <?php
    $alloc = array_values(array_filter($sum['holdings'], fn($r) => $r['value'] !== null && $r['value'] > 0));
    $totAlloc = array_sum(array_map(fn($r) => $r['value'] * ($r['currency'] === 'ILS' ? 1 : $sum['fx']), $alloc));
    if ($totAlloc > 0):
      $colors = ['#2563eb', '#16a34a', '#dc2626', '#d97706', '#7c3aed', '#0891b2', '#db2777', '#65a30d'];
      $donut = ['labels' => [], 'values' => []];
      foreach ($alloc as $i => $r) {
        $v = $r['value'] * ($r['currency'] === 'ILS' ? 1 : $sum['fx']);
        $donut['labels'][] = $r['symbol'];
        $donut['values'][] = round($v / $totAlloc * 100, 2);
      }
  ?>
    <h3>הקצאה</h3>
    <div style="display:flex;gap:1.5rem;align-items:center;flex-wrap:wrap">
      <div class="donut"><canvas id="alloc-chart"></canvas></div>
      <div>
        <?php foreach ($alloc as $i => $r): $pct = $r['value'] * ($r['currency'] === 'ILS' ? 1 : $sum['fx']) / $totAlloc * 100; ?>
          <div><span style="display:inline-block;width:.7rem;height:.7rem;background:<?= $colors[$i % count($colors)] ?>;border-radius:2px;margin-left:.4rem"></span><?= h($r['symbol']) ?> — <?= number_format($pct, 1) ?>%</div>
        <?php endforeach; ?>
      </div>
    </div>
    <script nonce="<?= csp_nonce() ?>">
    (() => {
      const d = <?= json_encode($donut) ?>, colors = <?= json_encode($colors) ?>;
      const c = new Chart(document.getElementById('alloc-chart'), {
        type: 'doughnut',
        data: { labels: d.labels, datasets: [{ data: d.values, backgroundColor: colors, borderWidth: 1 }] },
        options: {
          maintainAspectRatio: false, cutout: '62%',
          plugins: { legend: { display: false }, tooltip: { callbacks: { label: c => ' ' + c.label + ' — ' + c.parsed + '%' } } },
        },
      });
    })();
    </script>
  <?php endif; ?>
  <?php if (count($snapshots) >= 2):
    $pts = array_map(fn($s) => ['time' => $s['date'], 'value' => (float) $s['total_ils']], $snapshots);
  ?>
    <div id="pchart-sec" data-keep>
      <h3>שווי לאורך זמן <small id="pchart-legend" class="muted"></small></h3>
      <div id="pchart" class="lchart"></div>
    </div>
    <script nonce="<?= csp_nonce() ?>">
    (() => {
      const el = document.getElementById('pchart');
      if (el.__chartDone) return;
      el.__chartDone = true;
      const data = <?= json_encode($pts) ?>, flows = <?= json_encode((object) $flows) ?>;
      mkValueChart(el, data, document.getElementById('pchart-legend'), flows, 'pf<?= $pid ?>', '?p=intraday&id=<?= $pid ?>', '?p=bench&from=' + (data[0] ? data[0].time : ''));
    })();
    </script>
  <?php endif; ?>
  <?php if ($sum['closed']): ?>
    <p class="muted">פוזיציות סגורות:
    <?php foreach ($sum['closed'] as $r): ?>
      <a class="chip <?= tone($r['realized']) ?>" href="?p=symbol&symbol=<?= h($r['symbol']) ?>"><?= h($r['symbol']) ?> <?= money($r['realized'], $r['currency'], true) ?></a>
    <?php endforeach; ?></p>
  <?php endif; ?>
</section>

<section class="two">
  <form class="card form" method="post" action="?a=trade_add" id="trade-form">
    <h2>עסקה חדשה</h2>
    <?= csrf_field() ?><input type="hidden" name="portfolio_id" value="<?= $pid ?>">
    <label>פעולה
      <select name="action_type" id="act">
        <option value="buy">קנייה</option><option value="sell">מכירה</option><option value="dividend">דיבידנד</option>
      </select>
    </label>
    <label>סימול <input name="symbol" required placeholder="AAPL / TEVA.TA / 604611"></label>
    <label>שוק
      <select name="market"><option value="">אוטומטי</option><option value="US">US</option><option value="IL">IL</option></select>
    </label>
    <label id="qty-row">כמות <input name="quantity" type="number" step="0.01" inputmode="decimal"></label>
    <label><span id="price-label">מחיר ליחידה</span> <input name="price" type="number" step="0.01" inputmode="decimal" required></label>
    <label id="comm-row">עמלה (ריק = אוטומטי) <input name="commission" type="number" step="0.01" inputmode="decimal"></label>
    <label>מטבע מימון
      <select name="funding_currency">
        <option value="">כמו מטבע הנייר</option><option value="ILS">₪ ILS</option><option value="USD">$ USD</option>
      </select>
    </label>
    <label>תאריך (ריק = עכשיו) <input type="date" name="date" max="<?= date('Y-m-d') ?>"></label>
    <label>הערה <input name="note" maxlength="200"></label>
    <button class="primary">שמור עסקה</button>
  </form>

  <form class="card form" method="post" action="?a=cash_add">
    <h2>מזומן</h2>
    <?= csrf_field() ?><input type="hidden" name="portfolio_id" value="<?= $pid ?>">
    <label>פעולה <select name="kind"><option value="deposit">הפקדה</option><option value="withdraw">משיכה</option></select></label>
    <label>מטבע <select name="currency"><option value="ILS">₪ ILS</option><option value="USD">$ USD</option></select></label>
    <label>סכום <input name="amount" type="number" step="0.01" inputmode="decimal" required></label>
    <label>תאריך (ריק = עכשיו) <input type="date" name="date" max="<?= date('Y-m-d') ?>"></label>
    <label>הערה <input name="note" maxlength="200"></label>
    <button class="primary">שמור</button>
    <button type="button" class="link" id="open-fx">המרת ₪⇄$</button>
  </form>

  <div class="card form">
    <h2>מחשבון פוזיציה</h2>
    <label>סכום <input id="pc-amount" type="number" step="0.01" inputmode="decimal"></label>
    <label>מחיר ליחידה <input id="pc-price" type="number" step="0.01" inputmode="decimal"></label>
    <label>מטבע <select id="pc-cur"><option value="USD">$ USD</option><option value="ILS">₪ ILS</option></select></label>
    <p class="muted" id="pc-out">יחידות: —</p>
    <hr>
    <p class="muted small">כמות קיימת <input id="pc-qty" type="number" step="0.01" inputmode="decimal" size="6"> עלות ממוצעת <input id="pc-avg" type="number" step="0.01" inputmode="decimal" size="8"></p>
    <p class="muted" id="pc-avg-out">עלות חדשה: —</p>
  </div>

  <form class="card form" method="post" action="?a=order_add">
    <h2>הוראת לימיט <small class="muted">(<a href="?p=orders">כל ההוראות</a>)</small></h2>
    <?= csrf_field() ?><input type="hidden" name="portfolio_id" value="<?= $pid ?>">
    <label>פעולה <select name="action_type"><option value="buy">קנייה</option><option value="sell">מכירה</option></select></label>
    <label>סימול <input name="symbol" required placeholder="AAPL / TEVA.TA"></label>
    <label>שוק <select name="market"><option value="">אוטומטי</option><option value="US">US</option><option value="IL">IL</option></select></label>
    <label>כמות <input name="quantity" type="number" step="0.01" inputmode="decimal" required></label>
    <label>מחיר יעד ליחידה <input name="price" type="number" step="0.01" inputmode="decimal" required></label>
    <label>בתוקף עד <input type="date" name="expires" value="<?= date('Y-m-d') ?>" min="<?= date('Y-m-d') ?>" required></label>
    <button class="primary">פתח הוראה</button>
  </form>
</section>

<section>
  <h2>היסטוריית עסקאות <small class="muted">(<?= count($trades) ?>)</small> <small><a href="?p=export&id=<?= $pid ?>">ייצוא CSV</a> · <a href="?p=tax&id=<?= $pid ?>">דוח מס</a></small></h2>
  <div class="filter muted">
    סינון: <input id="f-sym" placeholder="סימול" size="8">
    <select id="f-act">
      <option value="">כל הפעולות</option>
      <option value="buy">קנייה</option><option value="sell">מכירה</option><option value="dividend">דיבידנד</option>
      <option value="deposit">הפקדה</option><option value="withdraw">משיכה</option>
    </select>
    <input type="date" id="f-from"> – <input type="date" id="f-to">
    <button type="button" class="link" id="f-clear">נקה</button>
    <span id="f-sum"></span>
  </div>
  <div class="scroll"><table class="sortable">
    <thead><tr><th>#</th><th>תאריך</th><th>פעולה</th><th>סימול</th><th>כמות</th><th>מחיר</th><th>עמלה</th><th>הערה</th><th></th></tr></thead>
    <tbody id="trades-body">
    <?php foreach ($trades as $t): $cash = $t['asset_type'] === 'cash'; $c = $t['currency']; ?>
      <tr data-act="<?= h($t['action']) ?>" data-sym="<?= h($cash ? $c : strtoupper($t['symbol'])) ?>" data-date="<?= h(local_dt($t['ts'], 'Y-m-d')) ?>" data-comm="<?= h((string) $t['commission']) ?>" data-cur="<?= h($c) ?>">
        <td><?= $t['id'] ?></td>
        <td><?= h(local_dt($t['ts'])) ?></td>
        <td><?= h($labels[$t['action']] ?? $t['action']) ?></td>
        <td><?= $cash ? '<span class="muted">' . h($c) . '</span>' : '<b>' . h($t['symbol']) . '</b>' ?></td>
        <td><?= $t['action'] === 'dividend' ? '' : qty($t['quantity']) ?></td>
        <td><?= $cash ? '' : money($t['price'], $c) ?></td>
        <td><?= $t['commission'] > 0 ? money($t['commission'], $c) : '' ?></td>
        <td class="muted"><?= h($t['note']) ?></td>
        <td class="actions">
          <a href="?p=trade&id=<?= $t['id'] ?>">ערוך</a>
          <form method="post" action="?a=trade_delete" data-confirm="למחוק את העסקה #<?= $t['id'] ?>?"><?= csrf_field() ?><input type="hidden" name="trade_id" value="<?= $t['id'] ?>"><button class="link danger">מחק</button></form>
        </td>
      </tr>
    <?php endforeach; ?>
    </tbody>
  </table></div>
</section>
<script nonce="<?= csp_nonce() ?>">
(() => {
(() => {
  const rows = [...document.querySelectorAll('#trades-body tr')];
  const sym = document.getElementById('f-sym'), act = document.getElementById('f-act'),
        from = document.getElementById('f-from'), to = document.getElementById('f-to'),
        sum = document.getElementById('f-sum');
  const apply = () => {
    let n = 0, comms = {};
    rows.forEach(r => {
      const ok = (!sym.value || r.dataset.sym.includes(sym.value.toUpperCase()))
        && (!act.value || r.dataset.act === act.value)
        && (!from.value || r.dataset.date >= from.value)
        && (!to.value || r.dataset.date <= to.value);
      r.hidden = !ok;
      if (ok) { n++; if (+r.dataset.comm > 0) comms[r.dataset.cur] = (comms[r.dataset.cur] || 0) + +r.dataset.comm; }
    });
    const c = Object.entries(comms).map(([k, v]) => v.toFixed(2) + ' ' + (k === 'ILS' ? '₪' : '$')).join(' + ');
    sum.textContent = (n === rows.length ? '' : n + ' שורות') + (c ? ' · עמלות ' + c : '');
  };
  [sym, act, from, to].forEach(el => el.addEventListener('input', apply));
  document.getElementById('f-clear').addEventListener('click', () => { sym.value = act.value = from.value = to.value = ''; apply(); });
})();
})();
</script>

<section>
  <h2>הגדרות תיק</h2>
  <div class="two">
    <form class="card form" method="post" action="?a=portfolio_rename">
      <h3>שם</h3>
      <?= csrf_field() ?><input type="hidden" name="portfolio_id" value="<?= $pid ?>">
      <label>שם התיק <input name="name" value="<?= h($p['name']) ?>" maxlength="50" required></label>
      <button>שנה שם</button>
    </form>
    <form class="card form" method="post" action="?a=portfolio_cash">
      <h3>מזומן פתיחה</h3>
      <?= csrf_field() ?><input type="hidden" name="portfolio_id" value="<?= $pid ?>">
      <label>₪ <input name="cash_ils" type="number" step="0.01" inputmode="decimal" value="<?= h($p['opening_cash_ils']) ?>"></label>
      <label>$ <input name="cash_usd" type="number" step="0.01" inputmode="decimal" value="<?= h($p['opening_cash_usd']) ?>"></label>
      <button>עדכן</button>
    </form>
    <form class="card form" method="post" action="?a=portfolio_commission">
      <h3>עמלות</h3>
      <?= csrf_field() ?><input type="hidden" name="portfolio_id" value="<?= $pid ?>">
      <label>מינימום $ <input name="min_usd" type="number" step="0.01" inputmode="decimal" value="<?= h($p['commission_min_usd']) ?>"></label>
      <label>מינימום ₪ <input name="min_ils" type="number" step="0.01" inputmode="decimal" value="<?= h($p['commission_min_ils']) ?>"></label>
      <label>תוספת
        <select name="extra_type">
          <option value="fixed" <?= $p['commission_extra_type'] === 'fixed' ? 'selected' : '' ?>>קבועה</option>
          <option value="percent" <?= $p['commission_extra_type'] === 'percent' ? 'selected' : '' ?>>אחוז מהעסקה</option>
        </select>
      </label>
      <label>ערך <input name="extra_value" type="number" step="0.01" inputmode="decimal" value="<?= h($p['commission_extra_value']) ?>"></label>
      <button>שמור</button>
    </form>
    <div class="card form">
      <h3>פעולות</h3>
      <form method="post" action="?a=portfolio_recalc" data-confirm="לחשב מחדש את העמלות בכל העסקאות?"><?= csrf_field() ?><input type="hidden" name="portfolio_id" value="<?= $pid ?>"><button>חשב עמלות מחדש לכל העסקאות</button></form>
      <form method="post" action="?a=snapshot_backfill" data-confirm="לשחזר היסטוריית שווי מעסקאות + מחירים היסטוריים? (נתונים קיימים לא יימחקו)"><?= csrf_field() ?><input type="hidden" name="portfolio_id" value="<?= $pid ?>"><button>שחזר היסטוריית שווי</button></form>
      <form method="post" action="?a=snapshot_repair" data-confirm="למחוק נקודות חריגות (קפיצות חדות ליום בודד) ולשחזר אותן מחדש?"><?= csrf_field() ?><input type="hidden" name="portfolio_id" value="<?= $pid ?>"><button>תקן סטיות בגרף שווי</button></form>
      <form method="post" action="?a=portfolio_clear_trades" data-confirm="למחוק את כל העסקאות בתיק? לא ניתן לשחזר."><?= csrf_field() ?><input type="hidden" name="portfolio_id" value="<?= $pid ?>"><button class="danger">מחק את כל העסקאות</button></form>
      <form method="post" action="?a=portfolio_delete" data-confirm="למחוק את התיק כולו? לא ניתן לשחזר."><?= csrf_field() ?><input type="hidden" name="portfolio_id" value="<?= $pid ?>"><button class="danger">מחק תיק</button></form>
    </div>
  </div>
</section>

<div id="fx-overlay" class="overlay" hidden>
  <form class="card form" method="post" action="?a=fx_convert">
    <h2>המרת מט"ח</h2>
    <?= csrf_field() ?><input type="hidden" name="portfolio_id" value="<?= $pid ?>">
    <label>כיוון <select name="direction" id="fx-dir"><option value="ils2usd">₪ שקלים → $ דולרים</option><option value="usd2ils">$ דולרים → ₪ שקלים</option></select></label>
    <label><span id="fx-amt-label">סכום ₪</span> <input name="amount" id="fx-amount" type="number" step="0.01" inputmode="decimal" required></label>
    <label>שער (₪ לדולר) <input name="rate" id="fx-rate" type="number" step="0.01" inputmode="decimal" value="<?= h((string) ($sum['fx'] ?? '')) ?>" required></label>
    <p class="muted" id="fx-out">יתקבל: —</p>
    <label>תאריך (ריק = עכשיו) <input type="date" name="date" max="<?= date('Y-m-d') ?>"></label>
    <button class="primary">בצע המרה</button> <button type="button" id="fx-cancel">ביטול</button>
  </form>
</div>

<div id="qt-overlay" class="overlay" hidden>
  <form class="card form" method="post" action="?a=trade_add">
    <h2>עסקה מהירה — <span id="qt-title"></span></h2>
    <?= csrf_field() ?><input type="hidden" name="portfolio_id" value="<?= $pid ?>">
    <input type="hidden" name="symbol"><input type="hidden" name="market">
    <label>פעולה <select name="action_type" id="qt-act"><option value="buy">קנייה</option><option value="sell">מכירה</option><option value="dividend">דיבידנד</option></select></label>
    <label id="qt-qty-row">כמות <input name="quantity" type="number" step="0.01" inputmode="decimal" required></label>
    <label><span id="qt-price-label">מחיר ליחידה</span> <input name="price" id="qt-price" type="number" step="0.01" inputmode="decimal" required></label>
    <label id="qt-comm-row">עמלה (ריק = אוטומטי) <input name="commission" type="number" step="0.01" inputmode="decimal"></label>
    <label>הערה <input name="note" maxlength="200"></label>
    <button class="primary">שמור עסקה</button> <button type="button" id="qt-cancel">ביטול</button>
  </form>
</div>

<div id="qo-overlay" class="overlay" hidden>
  <form class="card form" method="post" action="?a=order_add">
    <h2>הוראת לימיט — <span id="qo-title"></span></h2>
    <?= csrf_field() ?><input type="hidden" name="portfolio_id" value="<?= $pid ?>">
    <input type="hidden" name="symbol"><input type="hidden" name="market">
    <label>פעולה <select name="action_type"><option value="buy">קנייה</option><option value="sell">מכירה</option></select></label>
    <label>כמות <input name="quantity" type="number" step="0.01" inputmode="decimal" required></label>
    <label>מחיר יעד ליחידה <input name="price" id="qo-price" type="number" step="0.01" inputmode="decimal" required></label>
    <label>בתוקף עד <input type="date" name="expires" value="<?= date('Y-m-d') ?>" min="<?= date('Y-m-d') ?>" required></label>
    <button class="primary">פתח הוראה</button> <button type="button" id="qo-cancel">ביטול</button>
  </form>
</div>

<script nonce="<?= csp_nonce() ?>">
(() => {
const ov = document.getElementById('qt-overlay');
const qtAct = document.getElementById('qt-act');
const qtSync = () => {
  const div = qtAct.value === 'dividend';
  document.getElementById('qt-qty-row').hidden = div;
  document.getElementById('qt-comm-row').hidden = div;
  document.getElementById('qt-price-label').textContent = div ? 'סכום דיבידנד כולל' : 'מחיר ליחידה';
  ov.querySelector('[name=quantity]').required = !div;
};
qtAct.addEventListener('change', qtSync);
let qtHeld = Infinity;
const openQt = (b, isDiv) => {
  qtHeld = parseFloat(b.dataset.qty || 'Infinity');
  document.getElementById('qt-title').textContent = b.dataset.symbol + ' · ' + b.dataset.market;
  ov.querySelector('[name=symbol]').value = b.dataset.symbol;
  ov.querySelector('[name=market]').value = b.dataset.market;
  document.getElementById('qt-price').value = isDiv ? '' : b.dataset.price;
  qtAct.value = isDiv ? 'dividend' : 'buy';
  qtSync();
  ov.hidden = false;
  (isDiv ? document.getElementById('qt-price') : ov.querySelector('[name=quantity]')).focus();
};
document.querySelectorAll('.quick-add').forEach(b => b.addEventListener('click', () => openQt(b, false)));
document.querySelectorAll('.quick-div').forEach(b => b.addEventListener('click', () => openQt(b, true)));
ov.querySelector('form').addEventListener('submit', e => {
  const qty = parseFloat(ov.querySelector('[name=quantity]').value || '0');
  const price = parseFloat(document.getElementById('qt-price').value || '0');
  if (price <= 0) { alert('מחיר חייב להיות חיובי'); e.preventDefault(); return; }
  if (qtAct.value !== 'dividend' && qty <= 0) { alert('כמות חייבת להיות חיובית'); e.preventDefault(); return; }
  if (qtAct.value === 'sell' && qty > qtHeld) { alert('כמות מכירה גדולה מההחזקה (' + qtHeld + ')'); e.preventDefault(); }
});
document.getElementById('qt-cancel').addEventListener('click', () => { ov.hidden = true; });

const hb = document.getElementById('holdings-body');
if (hb) {
  let sortKey = null, dir = 1;
  document.querySelectorAll('th[data-sort]').forEach(th => {
    th.style.cursor = 'pointer';
    th.addEventListener('click', () => {
      const k = th.dataset.sort;
      dir = (sortKey === k) ? -dir : 1;
      sortKey = k;
      const text = th.textContent.replace(/ [▲▼]$/, '');
      document.querySelectorAll('th[data-sort]').forEach(t => t.textContent = t.textContent.replace(/ [▲▼]$/, ''));
      th.textContent = text + (dir > 0 ? ' ▲' : ' ▼');
      const rows = [...hb.rows];
      rows.sort((a, b) => {
        const va = a.dataset[k] ?? '', vb = b.dataset[k] ?? '';
        if (th.dataset.type === 't') return dir * va.localeCompare(vb);
        const na = va === '' ? -Infinity : +va, nb = vb === '' ? -Infinity : +vb;
        return dir * (na - nb);
      });
      rows.forEach(r => hb.appendChild(r));
    });
  });
}

const qo = document.getElementById('qo-overlay');
let qoHeld = Infinity;
document.querySelectorAll('.quick-order').forEach(b => b.addEventListener('click', () => {
  qoHeld = parseFloat(b.dataset.qty || 'Infinity');
  document.getElementById('qo-title').textContent = b.dataset.symbol + ' · ' + b.dataset.market;
  qo.querySelector('[name=symbol]').value = b.dataset.symbol;
  qo.querySelector('[name=market]').value = b.dataset.market;
  document.getElementById('qo-price').value = b.dataset.price;
  qo.hidden = false;
  qo.querySelector('[name=quantity]').focus();
}));
document.getElementById('qo-cancel').addEventListener('click', () => { qo.hidden = true; });
qo.querySelector('form').addEventListener('submit', e => {
  const qty = parseFloat(qo.querySelector('[name=quantity]').value || '0');
  const price = parseFloat(document.getElementById('qo-price').value || '0');
  if (qty <= 0 || price <= 0) { alert('כמות ומחיר חייבים להיות חיוביים'); e.preventDefault(); return; }
  if (qo.querySelector('[name=action_type]').value === 'sell' && qty > qoHeld) { alert('כמות מכירה גדולה מההחזקה (' + qoHeld + ')'); e.preventDefault(); }
});

const FX = <?= json_encode($sum['fx']) ?>;
const pcIn = ['pc-amount','pc-price','pc-cur','pc-qty','pc-avg'].map(id => document.getElementById(id));
const pcCalc = () => {
  const amt = +pcIn[0].value, pr = +pcIn[1].value;
  const ils = pcIn[2].value === 'ILS' ? amt : amt * FX;
  document.getElementById('pc-out').textContent = 'יחידות: ' + (amt > 0 && pr > 0 ? (ils / FX / pr).toFixed(2) : '—');
  const q0 = +pcIn[3].value, a0 = +pcIn[4].value;
  const newQty = q0 + (ils / FX / pr);
  document.getElementById('pc-avg-out').textContent = 'עלות חדשה: ' + (newQty > 0 && pr > 0 ? ((q0 * a0 + (ils / FX)) / newQty).toFixed(4) : '—');
};
pcIn.forEach(el => { el.addEventListener('input', pcCalc); el.addEventListener('change', pcCalc); });

const act = document.getElementById('act');
act.addEventListener('change', () => {
  const div = act.value === 'dividend';
  document.getElementById('qty-row').hidden = div;
  document.getElementById('comm-row').hidden = div;
  document.getElementById('price-label').textContent = div ? 'סכום דיבידנד כולל' : 'מחיר ליחידה';
});
document.getElementById('trade-form').addEventListener('submit', e => {
  const qty = parseFloat(e.target.querySelector('[name=quantity]').value || '0');
  const price = parseFloat(e.target.querySelector('[name=price]').value || '0');
  if (price <= 0) { alert('מחיר חייב להיות חיובי'); e.preventDefault(); return; }
  if (act.value !== 'dividend' && qty <= 0) { alert('כמות חייבת להיות חיובית'); e.preventDefault(); return; }
  if (act.value === 'sell') {
    const row = [...document.querySelectorAll('#holdings-body tr')].find(r => r.dataset.symbol === e.target.querySelector('[name=symbol]').value.toUpperCase());
    const held = row ? parseFloat(row.dataset.quantity) : 0;
    if (qty > held) { alert('כמות מכירה גדולה מההחזקה (' + held + ')'); e.preventDefault(); }
  }
});

const fx = document.getElementById('fx-overlay');
const fxDir = document.getElementById('fx-dir'), fxAmt = document.getElementById('fx-amount'), fxRate = document.getElementById('fx-rate');
const fxCalc = () => {
  const a = parseFloat(fxAmt.value || '0'), r = parseFloat(fxRate.value || '0');
  const isIls = fxDir.value === 'ils2usd';
  document.getElementById('fx-amt-label').textContent = isIls ? 'סכום ₪' : 'סכום $';
  document.getElementById('fx-out').textContent = 'יתקבל: ' +
    (a > 0 && r > 0 ? (isIls ? (a / r).toFixed(2) + ' $' : '₪ ' + (a * r).toFixed(2)) : '—');
};
[fxDir, fxAmt, fxRate].forEach(el => el.addEventListener('input', fxCalc));
fxDir.addEventListener('change', fxCalc);
document.getElementById('open-fx').addEventListener('click', () => { fx.hidden = false; fxCalc(); fxAmt.focus(); });
document.getElementById('fx-cancel').addEventListener('click', () => { fx.hidden = true; });

[document.getElementById('trade-form'), ov.querySelector('form'), qo.querySelector('form')].forEach(f => attachSellPreview(f, <?= $pid ?>));
})();
</script>
