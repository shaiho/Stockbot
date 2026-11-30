<div class="head"><h1>הגדרות</h1></div>

<form class="card form" method="post" action="?a=settings_save">
  <?= csrf_field() ?>
  <label>שפת הבוט
    <select name="language">
      <option value="he" <?= $u['language'] === 'he' ? 'selected' : '' ?>>עברית</option>
      <option value="en" <?= $u['language'] === 'en' ? 'selected' : '' ?>>English</option>
    </select>
  </label>
  <label>עמלת ברירת מחדל <input name="default_commission" type="number" step="0.01" inputmode="decimal" value="<?= h($u['default_commission']) ?>"></label>
  <label>מטבע עמלה
    <select name="default_commission_currency">
      <option value="USD" <?= $u['default_commission_currency'] === 'USD' ? 'selected' : '' ?>>$ USD</option>
      <option value="ILS" <?= $u['default_commission_currency'] === 'ILS' ? 'selected' : '' ?>>₪ ILS</option>
    </select>
  </label>
  <label>דוח בוקר (HH:MM) <input name="report_morning" pattern="([01]\d|2[0-3]):[0-5]\d" value="<?= h($u['report_morning']) ?>" required></label>
  <label>דוח ערב (HH:MM) <input name="report_evening" pattern="([01]\d|2[0-3]):[0-5]\d" value="<?= h($u['report_evening']) ?>" required></label>
  <label>סף תנועה יומית (%) <input name="mover_threshold_pct" type="number" step="0.01" inputmode="decimal" value="<?= h($u['mover_threshold_pct']) ?>"></label>
  <button class="primary">שמור</button>
</form>

<section class="card form" id="push-card">
  <h2>התראות בדפדפן</h2>
  <?php if ($vapid === ''): ?>
    <p class="muted">לא מוגדר. הרץ <code>python -m scripts.gen_vapid_keys</code>, הוסף את שלוש השורות ל-<code>.env</code> והפעל מחדש את הבוט.</p>
  <?php else: ?>
    <p class="muted">התראות, הוראות שבוצעו ותזוזות חריגות יגיעו גם כהתראה בדפדפן/בטלפון, בנוסף לטלגרם. מכשירים רשומים: <b id="push-count"><?= (int) $pushCount ?></b></p>
    <p id="push-status" class="muted"></p>
    <p>
      <button type="button" class="primary" id="push-on" hidden>הפעל במכשיר הזה</button>
      <button type="button" id="push-test" hidden>התראת בדיקה</button>
      <button type="button" class="link danger" id="push-off" hidden>כבה במכשיר הזה</button>
    </p>
  <?php endif; ?>
</section>
<?php if ($vapid !== ''): ?>
<script nonce="<?= csp_nonce() ?>">
(() => {
  const KEY = <?= json_encode($vapid) ?>, CSRF = <?= json_encode(csrf_token()) ?>;
  const $ = id => document.getElementById(id);
  const status = t => { $('push-status').textContent = t; };
  const toKey = b64 => Uint8Array.from(atob((b64 + '='.repeat((4 - b64.length % 4) % 4)).replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
  const post = (action, sub) => {
    const f = new FormData();
    f.append('csrf', CSRF);
    f.append('subscription', JSON.stringify(sub));
    return fetch('?a=' + action, { method: 'POST', body: f }).then(r => r.json());
  };
  if (!('serviceWorker' in navigator) || !('PushManager' in window) || !window.isSecureContext) {
    status('הדפדפן לא תומך בהתראות, או שהאתר לא נטען ב-HTTPS / localhost.');
    return;
  }
  let reg = null;
  const render = async () => {
    const sub = await reg.pushManager.getSubscription();
    $('push-on').hidden = !!sub;
    $('push-off').hidden = $('push-test').hidden = !sub;
    if (Notification.permission === 'denied') status('ההתראות חסומות בהגדרות הדפדפן לאתר הזה.');
    else status(sub ? 'פעיל במכשיר הזה.' : 'לא פעיל במכשיר הזה.');
  };
  navigator.serviceWorker.register('sw.js').then(r => navigator.serviceWorker.ready.then(() => { reg = r; render(); }))
    .catch(() => status('רישום ה-service worker נכשל.'));
  $('push-on').addEventListener('click', async () => {
    try {
      if (await Notification.requestPermission() !== 'granted') { render(); return; }
      const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: toKey(KEY) });
      const d = await post('push_subscribe', sub);
      if (d.ok) $('push-count').textContent = d.count;
    } catch (e) { status('ההרשמה נכשלה: ' + e.message); return; }
    render();
  });
  $('push-off').addEventListener('click', async () => {
    const sub = await reg.pushManager.getSubscription();
    if (sub) {
      const d = await post('push_unsubscribe', sub).catch(() => ({}));
      await sub.unsubscribe();
      if (d.ok) $('push-count').textContent = d.count;
    }
    render();
  });
  $('push-test').addEventListener('click', async () => {
    try {
      await reg.showNotification('Stockbot', { body: 'התראות פעילות במכשיר הזה ✓', icon: 'icon-192.png', dir: 'rtl', lang: 'he', tag: 'stockbot-test' });
      const shown = await reg.getNotifications({ tag: 'stockbot-test' });
      status(shown.length
        ? 'הדפדפן הציג התראה. לא ראית אותה? ההתראות של הדפדפן כבויות ברמת מערכת ההפעלה (Windows: הגדרות ← מערכת ← התראות ← Chrome, וגם "נא לא להפריע").'
        : 'הדפדפן לא הציג את ההתראה.');
    } catch (e) {
      status('הצגת ההתראה נכשלה: ' + e.message);
    }
  });
})();
</script>
<?php endif; ?>
