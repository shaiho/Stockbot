// Lightweight Charts helpers — theme-aware, swap-safe.
window.__lw = window.__lw || [];

window.lwcIsDark = () =>
  document.documentElement.dataset.theme === 'dark' ||
  (!document.documentElement.dataset.theme && matchMedia('(prefers-color-scheme: dark)').matches);

window.lwcTheme = () => (window.lwcIsDark()
  ? { text: '#9ca3af', grid: '#333a47', cross: '#6b7280' }
  : { text: '#6b7280', grid: '#e5e7eb', cross: '#9ca3af' });

// Create a chart that tracks theme and cleans up after content swaps.
window.mkChart = (el, opts = {}) => {
  if (el.__lwChart) { return el.__lwChart; }
  const t = window.lwcTheme();
  const chart = LightweightCharts.createChart(el, Object.assign({
    autoSize: true,
    height: 280,
    layout: { background: { type: 'solid', color: 'transparent' }, textColor: t.text, attributionLogo: false },
    grid: { vertLines: { color: t.grid }, horzLines: { color: t.grid } },
    crosshair: {
      vertLine: { color: t.cross, labelBackgroundColor: '#2563eb' },
      horzLine: { color: t.cross, labelBackgroundColor: '#2563eb' },
    },
    rightPriceScale: { borderColor: t.grid },
    timeScale: { borderColor: t.grid, rightOffset: 2 },
    localization: { locale: 'he-IL' },
  }, opts));
  window.__lw.push({ c: chart, el });
  el.__lwChart = chart;
  return chart;
};

window.lwcRetheme = () => {
  const t = window.lwcTheme();
  window.__lw = window.__lw.filter(({ c, el }) => {
    if (!el.isConnected) { try { c.remove(); } catch (e) {} return false; }
    c.applyOptions({
      layout: { textColor: t.text },
      grid: { vertLines: { color: t.grid }, horzLines: { color: t.grid } },
      crosshair: { vertLine: { color: t.cross }, horzLine: { color: t.cross } },
      rightPriceScale: { borderColor: t.grid },
      timeScale: { borderColor: t.grid },
    });
    return true;
  });
};

// Register a re-apply callback per element (survives content swaps via data-keep).
window.__lwApply = window.__lwApply || {};
window.lwRegister = (el, fn) => { window.__lwApply[el.id] = { el, fn }; };
window.lwReapply = () => {
  Object.values(window.__lwApply).forEach(({ el, fn }) => { if (el.isConnected) try { fn(); } catch (e) {} });
};

// Value chart: ₪ raw / ₪ adjusted (ex deposits) / % (time-weighted, vs SPY and TA-35) modes + range selector.
window.mkValueChart = (el, data, legend, flows = {}, store = '', intradayUrl = '', benchUrl = '') => {
  if (el.__lwReady) { return { chart: el.__lwChart }; }
  el.__lwReady = true;
  const chart = window.mkChart(el);
  const ilsFmt = v => '₪' + v.toLocaleString('he-IL', { maximumFractionDigits: 0 });
  const pctFmt = v => (v >= 0 ? '+' : '') + v.toFixed(1) + '%';
  const area = chart.addAreaSeries({
    lineColor: '#2563eb', lineWidth: 2,
    topColor: 'rgba(37,99,235,.28)', bottomColor: 'rgba(37,99,235,0)',
    priceFormat: { type: 'custom', formatter: ilsFmt, minMove: 0.01 },
  });
  const base = chart.addBaselineSeries({
    baseValue: { type: 'price', price: 0 },
    topLineColor: '#16a34a', topFillColor1: 'rgba(22,163,74,.3)', topFillColor2: 'rgba(22,163,74,.05)',
    bottomLineColor: '#dc2626', bottomFillColor1: 'rgba(220,38,38,.05)', bottomFillColor2: 'rgba(220,38,38,.3)',
    lineWidth: 2, visible: false,
    priceFormat: { type: 'custom', formatter: pctFmt, minMove: 0.01 },
  });

  // adjusted = value minus cumulative external flow (deposits - withdrawals)
  const fKeys = Object.keys(flows).sort();
  const cumAt = t => { let c = 0; for (const k of fKeys) { if (k <= t) c = flows[k]; else break; } return c; };
  const adj = data.map(d => ({ time: d.time, value: d.value - cumAt(d.time) }));
  // Time-weighted index: each day's return excludes that day's deposits/withdrawals, so % is comparable to a benchmark.
  let idx = 1;
  const twr = data.map((d, i) => {
    if (i > 0) {
      const prev = data[i - 1].value, flow = cumAt(d.time) - cumAt(data[i - 1].time);
      if (prev > 0) idx *= (d.value - flow) / prev;
    }
    return { time: d.time, value: idx };
  });
  const BENCH = [['SPY', 'S&P 500', '#d97706'], ['TA35', 'ת"א 35', '#7c3aed']];
  const benchSeries = BENCH.map(([, , color]) => chart.addLineSeries({
    color, lineWidth: 1.5, visible: false, priceLineVisible: false, lastValueVisible: true,
    priceFormat: { type: 'custom', formatter: pctFmt, minMove: 0.01 },
  }));
  let bench = null;
  const benchPct = [];
  const drawBench = async vis => {
    const show = mode === 'pct' && range !== 'd' && benchUrl && vis.length > 1;
    benchSeries.forEach(s => s.applyOptions({ visible: false }));
    benchPct.length = 0;
    if (!show) return;
    bench = bench || await fetch(benchUrl).then(r => r.json()).catch(() => ({}));
    const t0 = vis[0].time;
    BENCH.forEach(([key], i) => {
      const rows = bench[key] || [];
      const base = rows.filter(r => r[0] <= t0).pop() || rows[0];
      if (!base) return;
      const pts = rows.filter(r => r[0] >= t0).map(r => ({ time: r[0], value: (r[1] / base[1] - 1) * 100 }));
      if (!pts.length) return;
      benchSeries[i].setData(pts);
      benchSeries[i].applyOptions({ visible: true });
      benchPct[i] = pts[pts.length - 1].value;
    });
  };

  const RANGES = [['d', 'היום', 0], ['w', 'שבוע', 7], ['m', 'חודש', 30], ['q', 'רבעון', 92], ['y', 'שנה', 365], ['all', 'הכל', 0]];
  const MODES = [['ils', '₪'], ['adj', 'מתואם'], ['pct', '%']];
  const saved = store && JSON.parse(localStorage.getItem('vc_' + store) || 'null');
  let mode = saved && MODES.some(m => m[0] === saved.mode) ? saved.mode : 'adj';
  let range = saved && RANGES.some(r => r[0] === saved.range) ? saved.range : 'all';
  const persist = () => { if (store) localStorage.setItem('vc_' + store, JSON.stringify({ mode, range })); };
  const src = () => mode === 'pct' ? twr : (mode === 'adj' ? adj : data);
  const filtered = () => {
    const days = (RANGES.find(r => r[0] === range) || [])[2];
    if (!days || !data.length) return src();
    const end = Date.parse(data[data.length - 1].time) / 1000;
    return src().filter(d => Date.parse(d.time) / 1000 >= end - days * 86400);
  };
  const fmt = () => mode === 'pct' ? pctFmt : ilsFmt;

  let cur = [];
  const apply = async () => {
    if (range === 'd' && intradayUrl) {
      const pts = await fetch(intradayUrl).then(r => r.json()).catch(() => []);
      cur = pts.map(p => ({ time: p[0], value: p[1] }));
      area.setData(pts.map(p => ({ time: p[0], value: p[1] })));
      area.applyOptions({ visible: true });
      base.applyOptions({ visible: false });
      benchSeries.forEach(s => s.applyOptions({ visible: false }));
      chart.applyOptions({ localization: { priceFormatter: ilsFmt } });
      chart.applyOptions({ timeScale: { timeVisible: true, tickMarkFormatter: t => new Date(t * 1000).toLocaleTimeString('he-IL', { hour: '2-digit', minute: '2-digit' }) } });
      chart.timeScale().fitContent();
      showLast();
      return;
    }
    chart.applyOptions({ timeScale: { timeVisible: false, tickMarkFormatter: t => typeof t === 'string' ? t.slice(8) + '/' + t.slice(5, 7) : new Date(t * 1000).toLocaleDateString('he-IL', { day: 'numeric', month: 'numeric' }) } });
    const vis = filtered();
    cur = vis;
    chart.applyOptions({ localization: { priceFormatter: mode === 'pct' ? pctFmt : ilsFmt } });
    if (mode === 'pct') {
      const b0 = vis.length ? vis[0].value : 1;
      base.setData(vis.map(d => ({ time: d.time, value: b0 ? (d.value / b0 - 1) * 100 : 0 })));
      base.applyOptions({ visible: true });
      area.applyOptions({ visible: false });
    } else {
      area.setData(vis);
      area.applyOptions({ visible: true });
      base.applyOptions({ visible: false });
    }
    await drawBench(vis);
    chart.timeScale().fitContent();
    showLast();
  };

  const btns = document.createElement('span');
  btns.className = 'chart-btns';
  const mkBtns = (items, cur, set) => {
    const g = document.createElement('span');
    items.forEach(([id, label]) => {
      const b = document.createElement('button');
      b.textContent = label;
      b.classList.toggle('on', id === cur());
      b.onclick = () => { set(id); persist(); g.querySelectorAll('button').forEach(x => x.classList.toggle('on', x === b)); };
      g.appendChild(b);
    });
    return g;
  };
  btns.appendChild(mkBtns(MODES, () => mode, m => { mode = m; apply(); }));
  btns.appendChild(mkBtns(RANGES.map(r => [r[0], r[1]]), () => range, r => { range = r; apply(); }));
  legend && legend.parentElement && legend.parentElement.appendChild(btns);

  const tOf = t => typeof t === 'string' ? t : new Date(t * 1000).toLocaleString('he-IL', { day: 'numeric', month: 'numeric', hour: '2-digit', minute: '2-digit' });
  const showLast = () => {
    if (!legend) return;
    const l = cur[cur.length - 1];
    if (!l) { legend.textContent = ''; return; }
    const vs = mode === 'pct' ? BENCH.map(([, name], i) => benchPct[i] === undefined ? '' : ` · ${name} ${pctFmt(benchPct[i])}`).join('') : '';
    legend.textContent = `${tOf(l.time)} · ${fmt()(mode === 'pct' && cur[0].value ? (l.value / cur[0].value - 1) * 100 : l.value)}${vs}`;
  };
  chart.subscribeCrosshairMove(p => {
    if (!legend) return;
    const s = mode === 'pct' ? base : area;
    const v = p.seriesData && p.seriesData.get(s);
    if (v === undefined || p.time === undefined) { showLast(); return; }
    const val = v.value !== undefined ? v.value : v;
    legend.textContent = `${tOf(p.time)} · ${fmt()(val)}`;
  });
  apply();
  window.lwRegister(el, apply);
  return { chart, area, base };
};

// Area series for a value-over-time chart with a hover legend.
window.mkAreaChart = (el, data, legend, priceFmt) => {
  const chart = window.mkChart(el);
  const fmt = priceFmt || (v => '₪' + v.toLocaleString('he-IL', { maximumFractionDigits: 0 }));
  const series = chart.addAreaSeries({
    lineColor: '#2563eb', lineWidth: 2,
    topColor: 'rgba(37,99,235,.28)', bottomColor: 'rgba(37,99,235,0)',
    priceFormat: { type: 'custom', formatter: fmt, minMove: 0.01 },
  });
  series.setData(data);
  chart.timeScale().fitContent();
  if (legend) {
    const last = data[data.length - 1];
    const set = (t, v) => { legend.textContent = `${t} · ${fmt(v)}`; };
    if (last) set(last.time, last.value);
    chart.subscribeCrosshairMove(p => {
      const v = p.seriesData && p.seriesData.get(series);
      if (v !== undefined && p.time !== undefined) set(typeof p.time === 'string' ? p.time : new Date(p.time * 1000).toLocaleDateString('he-IL'), v.value !== undefined ? v.value : v);
    });
  }
  return { chart, series };
};
