// Sell preview: while a sell (or sell order) is being typed, show what it would realize under average cost.
// The numbers come from Calc::sellPreview via ?p=sell_preview, so the page and the saved trade agree.
(() => {
  const fmt = (v, cur, sign = false) => {
    const s = (cur === 'ILS' ? '₪' : '$') + Math.abs(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 4 });
    return (v < -0.004 ? '-' : (sign && v > 0.004 ? '+' : '')) + s;
  };
  const span = (text, cls = '') => { const e = document.createElement('span'); e.textContent = text; if (cls) e.className = cls; return e; };
  const tone = v => (Math.abs(v) < 0.005 ? '' : (v > 0 ? 'pos' : 'neg'));

  window.attachSellPreview = (form, portfolioId) => {
    if (!form || form.__sellPreview) return;
    form.__sellPreview = true;
    const box = document.createElement('div');
    box.className = 'sell-preview muted';
    box.hidden = true;
    const submit = form.querySelector('button.primary') || form.querySelector('button');
    form.insertBefore(box, submit);
    const val = n => (form.querySelector(`[name=${n}]`) || {}).value || '';
    let timer = 0, seq = 0;
    const run = async () => {
      const qty = parseFloat(val('quantity')), price = parseFloat(val('price'));
      if (val('action_type') !== 'sell' || !(qty > 0) || !(price > 0) || !val('symbol')) { box.hidden = true; return; }
      const id = val('portfolio_id') || portfolioId;
      const q = new URLSearchParams({ p: 'sell_preview', id, symbol: val('symbol'), market: val('market'), qty, price, commission: val('commission') });
      const mine = ++seq;
      let d;
      try { d = await (await fetch('?' + q)).json(); } catch (e) { return; }
      if (mine !== seq) return;
      box.replaceChildren();
      box.hidden = false;
      if (!d.ok) { box.append(span(d.error === 'no_position' ? 'אין החזקה בנייר הזה בתיק' : '')); return; }
      const c = d.currency;
      const line = (...parts) => { const p = document.createElement('div'); p.append(...parts); box.append(p); };
      line(span('מימוש משוער: '), span(fmt(d.realized, c, true), tone(d.realized)),
        span(` · מול עלות ממוצעת ${fmt(d.avg_cost, c)} · עמלה ${fmt(d.commission, c)}`));
      line(span('ממומש בנייר: '), span(fmt(d.realized_before, c, true), tone(d.realized_before)), span(' → '),
        span(fmt(d.realized_after, c, true), tone(d.realized_after)), span(` · יישארו ${+d.qty_after.toFixed(6)} יח׳`));
      line(span(`מחיר איזון (כולל עמלה): ${fmt(d.breakeven, c)}`));
      if (d.exceeds) line(span(`⚠️ הכמות גדולה מההחזקה (${+d.held.toFixed(6)})`, 'neg'));
    };
    const schedule = () => { clearTimeout(timer); timer = setTimeout(run, 250); };
    form.addEventListener('input', schedule);
    form.addEventListener('change', schedule);
    form.__refreshPreview = run;
  };
})();
