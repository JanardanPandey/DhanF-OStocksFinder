(() => {
  'use strict';

  const state = {
    setups: [],
    breadth: null,
    watchlist: [],
    liveMomentum: [],
    watchlistDates: [],
    watchlistDate: '',
    userSelectedLiquidityDate: null,
    liqPreset: 'CONFIRMED_REVERSALS',
    selectedSymbol: null,
    selectedSetup: null,
    timeframe: '15m',
    portfolio: null,
    positions: [],
    trades: [],
    universe: [],
    liveAlerts: [],
    knownAlertIds: new Set(),
    soundEnabled: true,
    initialAlertsLoaded: false,
    chart: null,
    candleSeries: null,
    volumeSeries: null,
    priceLines: [],
    chartData: null,
    chartLayers: {
      trade: true,
      sr: false,
      zones: false,
      signals: false,
    },
  };

  let audioContext = null;
  function playAlertChime() {
    if (!state.soundEnabled) return;
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return;
      if (!audioContext) audioContext = new AudioCtx();
      if (audioContext.state === 'suspended') {
        audioContext.resume();
      }
      const now = audioContext.currentTime;
      const osc = audioContext.createOscillator();
      const gain = audioContext.createGain();
      osc.type = 'sine';
      osc.frequency.setValueAtTime(880, now);
      osc.frequency.exponentialRampToValueAtTime(1320, now + 0.12);
      gain.gain.setValueAtTime(0.18, now);
      gain.gain.exponentialRampToValueAtTime(0.001, now + 0.35);
      osc.connect(gain);
      gain.connect(audioContext.destination);
      osc.start(now);
      osc.stop(now + 0.35);
    } catch {
      // Audio autoplay policy
    }
  }

  const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });
  const fmtInr = (n) =>
    '₹' + Number(n || 0).toLocaleString('en-IN', { maximumFractionDigits: 2 });

  function getHtfBadgeClass(name) {
    if (!name) return 'badge-lvl-daily';
    const s = String(name);
    if (s.includes('Weekly')) return 'badge-lvl-weekly';
    if (s.includes('20D') || s.includes('EQH') || s.includes('EQL') || s.includes('Swing')) return 'badge-lvl-swing';
    if (s.includes('Call') || s.includes('Put') || s.includes('OI')) return 'badge-lvl-oi';
    return 'badge-lvl-daily';
  }

  function getAiBadgeClass(grade) {
    if (!grade) return 'badge-ai-c';
    if (grade === 'A+') return 'badge-ai-a-plus';
    if (grade === 'A') return 'badge-ai-a';
    if (grade === 'B') return 'badge-ai-b';
    return 'badge-ai-c';
  }

  async function api(url, options = {}) {
    const isGet = (options.method || 'GET').toUpperCase() === 'GET';
    const reqUrl = isGet
      ? url + (url.includes('?') ? '&' : '?') + `_t=${Date.now()}`
      : url;
    const res = await fetch(reqUrl, {
      headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
      cache: 'no-store',
      ...options,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
    return data;
  }

  function toast(msg) {
    const region = document.getElementById('toast-region');
    const el = document.createElement('div');
    el.className = 'toast';
    el.textContent = msg;
    region.appendChild(el);
    setTimeout(() => el.remove(), 4200);
  }

  /* ------------------ Accessible Tabs ------------------ */
  function initTabs() {
    const tabs = [...document.querySelectorAll('[role="tab"]')];
    const panels = [...document.querySelectorAll('[role="tabpanel"]')];

    function activate(tab) {
      for (const t of tabs) {
        const active = t === tab;
        t.setAttribute('aria-selected', String(active));
        t.tabIndex = active ? 0 : -1;
      }
      for (const p of panels) {
        p.hidden = p.id !== tab.dataset.panel;
      }
      if (tab.dataset.panel === 'panel-ideas' && state.chart) {
        requestAnimationFrame(() => resizeChart());
      }
      if (tab.dataset.panel === 'panel-watchlist') {
        loadWatchlist().catch((err) => toast(err.message));
        loadLiveMomentum().catch((err) => toast(err.message));
      }
      if (tab.dataset.panel === 'panel-alerts') {
        loadLiveAlerts().catch((err) => toast(err.message));
      }
      if (tab.dataset.panel === 'panel-liquidity') {
        state.liqPreset = tab.dataset.liqPreset || 'ALL';
        const capEl = document.getElementById('liquidity-caption');
        if (capEl) {
          capEl.textContent = state.liqPreset === 'CONFIRMED_REVERSALS'
            ? '🔄 Confirmed HTF Reversals (Body ≥70% + VWAP + RVOL ≥1.0x | 95.3% +1R · Trail SL to Cost @ +1R)'
            : (state.liqPreset === 'CONFIRMED_BREAKOUTS'
              ? '🚀 Confirmed HTF Breakouts (Color + VWAP + Daily EMA20 + Body ≥55% + RVOL ≥1.0x | 100% +1R)'
              : '🎯 HTF Liquidity Radar (Daily & Weekly BSL / SSL)');
        }
        loadLiquidityRadar().catch((err) => toast(err.message));
      }
      if (tab.dataset.panel === 'panel-ai') {
        const gradeEl = document.getElementById('ai-grade-filter');
        if (gradeEl && tab.dataset.aiPreset) {
          gradeEl.value = tab.dataset.aiPreset;
        }
        const captionEl = document.getElementById('ai-caption');
        if (captionEl) {
          const titles = {
            ALL: '🤖 360° Institutional AI Confluence Command Center',
            OPTION_BUYER_SNIPER: '🎯 Option Buyer Sniper (Pure ML ≥65% + Stacked / LVP)',
            LVP: '📉 Lowest-Vol Pullback Strategy (09:30–10:30 Continuation)',
          };
          captionEl.textContent = titles[tab.dataset.aiPreset || 'ALL'] || titles.ALL;
        }
        loadAiConfluenceRadar().catch((err) => toast(err.message));
      }
      if (tab.dataset.panel === 'panel-tradefinder') {
        loadTradeFinderRadar(state.userSelectedTfDate).catch((err) => toast(err.message));
        loadSectorPulseRadar(state.userSelectedTfDate).catch((err) => toast(err.message));
      }
      if (tab.dataset.panel === 'panel-coil-radar') {
        loadCoilRadar(state.userSelectedCoilDate).catch((err) => toast(err.message));
      }
      if (tab.dataset.panel === 'panel-smart-money') {
        loadSmartMoneyRadar(state.userSelectedSmDate).catch((err) => toast(err.message));
      }
    }

    tabs.forEach((tab, idx) => {
      tab.addEventListener('click', () => activate(tab));
      tab.addEventListener('keydown', (e) => {
        let next = null;
        if (e.key === 'ArrowRight') next = tabs[(idx + 1) % tabs.length];
        if (e.key === 'ArrowLeft') next = tabs[(idx - 1 + tabs.length) % tabs.length];
        if (next) {
          e.preventDefault();
          next.focus();
          activate(next);
        }
      });
    });
  }

  /* ------------------ Sortable Tables ------------------ */
  function initSortableTable(tableId, statusId) {
    const table = document.getElementById(tableId);
    const statusEl = document.getElementById(statusId);
    if (!table) return;

    const buttons = table.querySelectorAll('thead th button.sort-btn');
    buttons.forEach((btn) => {
      btn.addEventListener('click', () => {
        const th = btn.closest('th');
        const tbody = table.tBodies[0];
        const dir = th.getAttribute('aria-sort') === 'ascending' ? 'descending' : 'ascending';
        for (const h of table.tHead.rows[0].cells) h.removeAttribute('aria-sort');
        th.setAttribute('aria-sort', dir);

        const factor = dir === 'ascending' ? 1 : -1;
        const type = th.dataset.type || 'text';
        const colIdx = th.cellIndex;
        const rows = [...tbody.rows];
        rows.sort((a, b) => {
          const va = a.cells[colIdx]?.dataset.value ?? a.cells[colIdx]?.textContent.trim() ?? '';
          const vb = b.cells[colIdx]?.dataset.value ?? b.cells[colIdx]?.textContent.trim() ?? '';
          if (type === 'number') return factor * (Number(va) - Number(vb));
          return factor * collator.compare(va, vb);
        });

        for (const row of rows) {
          if (typeof tbody.moveBefore === 'function') tbody.moveBefore(row, null);
          else tbody.appendChild(row);
        }
        if (statusEl) {
          statusEl.textContent = `Sorted by ${btn.textContent.trim()}, ${dir}, ${rows.length} rows`;
        }
      });
    });
  }

  /* ------------------ Native Dialog Light Dismiss Fallback ------------------ */
  function initDialogs() {
    if (!('closedBy' in HTMLDialogElement.prototype)) {
      const outside = (e, dialog) => {
        const r = dialog.getBoundingClientRect();
        return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
      };
      for (const dialog of document.querySelectorAll('dialog[closedby="any"]')) {
        let downOutside = false;
        dialog.addEventListener('pointerdown', (e) => {
          downOutside = outside(e, dialog);
        });
        dialog.addEventListener('pointerup', (e) => {
          if (downOutside && outside(e, dialog)) dialog.close();
        });
      }
    }
    for (const dialog of document.querySelectorAll('dialog')) {
      dialog.addEventListener('close', () => {
        dialog.returnValue = '';
      });
    }
  }

  /* ------------------ Charting (Lightweight Charts) ------------------ */
  function ensureChart() {
    const container = document.getElementById('chart-container');
    if (state.chart || !window.LightweightCharts) return;

    state.chart = window.LightweightCharts.createChart(container, {
      layout: {
        background: { color: '#0f141f' },
        textColor: '#93a1bd',
      },
      grid: {
        vertLines: { color: 'rgba(37, 48, 71, 0.4)' },
        horzLines: { color: 'rgba(37, 48, 71, 0.4)' },
      },
      timeScale: {
        timeVisible: true,
        secondsVisible: false,
        borderColor: '#253047',
        rightOffset: 4,
        barSpacing: 10,
        minBarSpacing: 3,
      },
      rightPriceScale: { borderColor: '#253047' },
      crosshair: { mode: 0 },
    });

    state.candleSeries = state.chart.addCandlestickSeries({
      upColor: '#10b981',
      downColor: '#ef4444',
      borderVisible: false,
      wickUpColor: '#10b981',
      wickDownColor: '#ef4444',
    });

    state.volumeSeries = state.chart.addHistogramSeries({
      priceFormat: { type: 'volume' },
      priceScaleId: '',
    });
    state.volumeSeries.priceScale().applyOptions({
      scaleMargins: { top: 0.82, bottom: 0 },
    });

    const ro = new ResizeObserver(() => resizeChart());
    ro.observe(container);
  }

  function resizeChart() {
    const container = document.getElementById('chart-container');
    if (state.chart && container && container.clientWidth > 0) {
      state.chart.applyOptions({
        width: container.clientWidth,
        height: container.clientHeight || 540,
      });
    }
  }

  async function openChartModal(symbol, preferredTf = null, setupOverride = null) {
    if (!symbol) return;
    const dlg = document.getElementById('chart-dialog');
    if (dlg && !dlg.open) {
      dlg.showModal();
    }
    await loadChart(symbol, preferredTf, setupOverride);
    requestAnimationFrame(() => {
      resizeChart();
      state.chart?.timeScale().fitContent();
    });
  }

  function clearPriceLines() {
    if (!state.candleSeries) return;
    for (const pl of state.priceLines) {
      state.candleSeries.removePriceLine(pl);
    }
    state.priceLines = [];
  }

  function addLine(price, color, title, style = 2, axisLabelVisible = false, lineWidth = 1) {
    if (!state.candleSeries || !price) return;
    const pl = state.candleSeries.createPriceLine({
      price: Number(price),
      color,
      lineWidth,
      lineStyle: style,
      axisLabelVisible,
      title,
    });
    state.priceLines.push(pl);
  }

  function renderChartOverlays() {
    if (!state.candleSeries || !state.chartData) return;
    const data = state.chartData;
    const struct = data.structure || {};
    const activeSetup = state.selectedSetup;
    const layers = state.chartLayers;
    const istOffset = 19800;

    clearPriceLines();
    state.candleSeries.setMarkers([]);

    const drawnPrices = [];
    const nearExisting = (p) =>
      drawnPrices.some((x) => x > 0 && Math.abs(p - x) / x < 0.0025);
    const drawFiltered = (price, color, title, style, axisLabel, width = 1) => {
      const num = Number(price);
      if (!num || nearExisting(num)) return;
      drawnPrices.push(num);
      addLine(num, color, title, style, axisLabel, width);
    };

    const noteEl = document.getElementById('chart-layer-note');
    const anyExtraOn = layers.sr || layers.zones || layers.signals;

    // 1) Setup Trade Levels (clean Y-axis labels only for trade plan)
    if (layers.trade && activeSetup) {
      drawFiltered(activeSetup.entry_price, '#3b82f6', 'ENTRY', 0, true, 2);
      drawFiltered(activeSetup.stop_loss, '#ef4444', `SL ${activeSetup.sl_pct}%`, 2, true, 1);
      drawFiltered(activeSetup.tp1, '#22c55e', 'TP1', 3, true, 1);
      drawFiltered(activeSetup.tp2, '#10b981', `TP2 ${activeSetup.rr_ratio}R`, 3, true, 1);
    }

    // 2) Nearest 1 Support + 1 Resistance (auto-fallback if no setup & no extras active)
    const showFallbackSr = !activeSetup && !layers.sr && !layers.zones && !layers.signals;
    if (layers.sr || showFallbackSr) {
      const candles = data.candles || [];
      const ltp = candles.length ? candles[candles.length - 1].close : 0;
      const srList = struct.sr_zones || [];
      const sups = srList.filter((z) => z.kind === 'SUPPORT');
      const ress = srList.filter((z) => z.kind !== 'SUPPORT');
      const nearestSup = ltp
        ? sups.filter((z) => z.mid <= ltp).sort((a, b) => b.mid - a.mid)[0] || sups[0]
        : sups[0];
      const nearestRes = ltp
        ? ress.filter((z) => z.mid >= ltp).sort((a, b) => a.mid - b.mid)[0] || ress[0]
        : ress[0];
      const showSrAxis = !activeSetup || !layers.trade;
      if (nearestSup) drawFiltered(nearestSup.mid, '#64748b', 'SUP', 2, showSrAxis, 1);
      if (nearestRes) drawFiltered(nearestRes.mid, '#94a3b8', 'RES', 2, showSrAxis, 1);
    }

    // 3) Latest 1 OB + Latest 1 FVG (hidden axis pills to keep scale clutter-free)
    if (layers.zones) {
      const obs = struct.order_blocks || [];
      const dirPref = activeSetup?.direction === 'SHORT' ? 'BEARISH' : activeSetup?.direction === 'LONG' ? 'BULLISH' : null;
      const pickedOb = (dirPref && obs.filter((o) => o.direction === dirPref).slice(-1)[0]) || obs.slice(-1)[0];
      if (pickedOb) {
        const obColor = pickedOb.direction === 'BULLISH' ? '#10b981' : '#ef4444';
        const obTag = pickedOb.direction === 'BULLISH' ? 'OB+' : 'OB-';
        drawFiltered(pickedOb.high, obColor, `${obTag} Hi`, 1, false, 1);
        drawFiltered(pickedOb.low, obColor, `${obTag} Lo`, 1, false, 1);
      }
      const fvg = (struct.fvgs || []).slice(-1)[0];
      if (fvg) {
        drawFiltered(fvg.high, '#f59e0b', 'FVG Hi', 3, false, 1);
        drawFiltered(fvg.low, '#f59e0b', 'FVG Lo', 3, false, 1);
      }
    }

    // 4) Deduplicated, capped BOS / CHoCH / Sweep markers (max 1 marker per candle)
    if (layers.signals) {
      const byTime = new Map();
      const sweeps = (struct.sweeps || []).slice(-6);
      let keptSweeps = 0;
      let lastSweepTs = 0;
      for (let i = sweeps.length - 1; i >= 0 && keptSweeps < 2; i--) {
        const sw = sweeps[i];
        const ts = sw.ts + istOffset;
        if (!lastSweepTs || Math.abs(lastSweepTs - ts) > 0) {
          byTime.set(ts, {
            time: ts,
            position: sw.direction === 'BULLISH' ? 'belowBar' : 'aboveBar',
            color: 'var(--info-text)',
            shape: 'square',
            text: 'SWP',
          });
          lastSweepTs = ts;
          keptSweeps += 1;
        }
      }
      for (const b of (struct.bos || []).slice(-2)) {
        const ts = b.ts + istOffset;
        byTime.set(ts, {
          time: ts,
          position: b.direction === 'BULLISH' ? 'aboveBar' : 'belowBar',
          color: b.direction === 'BULLISH' ? '#10b981' : '#ef4444',
          shape: b.direction === 'BULLISH' ? 'arrowUp' : 'arrowDown',
          text: 'BOS',
        });
      }
      for (const c of (struct.choch || []).slice(-2)) {
        const ts = c.ts + istOffset;
        byTime.set(ts, {
          time: ts,
          position: c.direction === 'BULLISH' ? 'belowBar' : 'aboveBar',
          color: '#f59e0b',
          shape: 'circle',
          text: 'CH',
        });
      }
      const markers = Array.from(byTime.values()).sort((a, b) => a.time - b.time);
      state.candleSeries.setMarkers(markers);
    }

    if (noteEl) {
      if (showFallbackSr) {
        noteEl.textContent = 'No setup triggered · Showing nearest S/R';
      } else if (!anyExtraOn && activeSetup) {
        noteEl.textContent = 'Clean view · Toggle S/R, OB/FVG or BOS to inspect';
      } else {
        noteEl.textContent = '';
      }
    }
  }

  async function loadChart(symbol, preferredTf = null, setupOverride = null) {
    if (!symbol) return;
    state.selectedSymbol = symbol;
    if (preferredTf) {
      state.timeframe = preferredTf;
      document.querySelectorAll('.tf-btn').forEach((b) => {
        b.classList.toggle('active', b.dataset.tf === state.timeframe);
      });
    }

    try {
      const data = await api(`/api/chart/${encodeURIComponent(symbol)}?timeframe=${state.timeframe}`);
      const struct = data.structure || {};
      const activeSetup = setupOverride || (data.setups && data.setups[0]) || null;
      state.selectedSetup = activeSetup;
      state.chartData = data;

      document.getElementById('chart-symbol-title').textContent =
        `${data.symbol} · ${struct.trend || 'RANGING'} (${struct.structure_label || ''})`;
      document.getElementById('chart-symbol-meta').textContent =
        `${data.name} · Lot: ${data.lot_size} · TF: ${data.timeframe} · RSI: ${struct.rsi} · VWAP: ₹${struct.vwap} · Source: ${data.data_source.toUpperCase()}`;

      ensureChart();
      if (state.candleSeries && data.candles?.length) {
        // Shift timestamps by +19800s so Lightweight Charts renders IST cleanly
        const istOffset = 19800;
        const candles = data.candles.map((c) => ({
          time: c.time + istOffset,
          open: c.open,
          high: c.high,
          low: c.low,
          close: c.close,
        }));
        const vols = data.candles.map((c) => ({
          time: c.time + istOffset,
          value: c.volume,
          color: c.close >= c.open ? 'rgba(16, 185, 129, 0.35)' : 'rgba(239, 68, 68, 0.35)',
        }));
        state.candleSeries.setData(candles);
        state.volumeSeries.setData(vols);

        renderChartOverlays();
        resizeChart();
        state.chart.timeScale().fitContent();
      }

      renderSelectedSetupDetails(activeSetup, data);
    } catch (err) {
      toast(err.message);
    }
  }

  function renderSelectedSetupDetails(setup, chartData) {
    const box = document.getElementById('selected-setup-details');
    if (!setup) {
      box.innerHTML = `
        <p class="muted">No tight-SL setup triggered on ${chartData.symbol} right now. Inspecting raw OB, FVG &amp; S/R structure.</p>
      `;
      return;
    }

    const dirClass = setup.direction === 'LONG' ? 'tag-long' : 'tag-short';
    const reasonsHtml = (setup.reasons || []).map((r) => `<li>${escapeHtml(r)}</li>`).join('');
    const rankNum = setup.rank ? `#${setup.rank}` : '—';
    const pbTag = setup.playbook_tag || 'SMC_OB';
    const monsterBadge = setup.monster_runner
      ? '<span class="badge badge-monster">MONSTER DNA</span>'
      : '';
    const antiBadge = setup.anti_chasing
      ? '<span class="badge badge-anti">ANTI-CHASING</span>'
      : '';

    box.innerHTML = `
      <div class="row-actions" style="justify-content: space-between; flex-wrap: wrap; gap: 0.4rem;">
        <div class="row-actions" style="flex-wrap: wrap; gap: 0.35rem;">
          <span class="rank-pill ${Number(setup.rank) <= 3 ? 'rank-top' : ''}">Rank ${rankNum}</span>
          <span class="badge ${dirClass}">${setup.direction}</span>
          <span class="badge ${pbTag === 'CREAM_BULL_V2' ? 'badge-cream' : pbTag === 'STRICT_BEAR_V2' ? 'badge-bear' : ''}">${escapeHtml(pbTag)}</span>
          ${monsterBadge}
          ${antiBadge}
          <span class="badge ${setup.grade === 'A+' ? 'grade-aplus' : 'grade-a'}">${setup.grade} (${setup.score}/100)</span>
        </div>
        <button type="button" class="btn btn-primary btn-sm" id="btn-take-selected-trade">
          Take Paper Trade
        </button>
      </div>
      <div class="detail-grid">
        <div class="detail-metric"><span>Trigger Time</span><strong>${escapeHtml(setup.trigger_time || '—')}</strong></div>
        <div class="detail-metric"><span>Entry (${escapeHtml(setup.entry_mode)})</span><strong>₹${setup.entry_price}</strong></div>
        <div class="detail-metric"><span>Tight SL (${setup.sl_pct}%)</span><strong class="pnl-neg">₹${setup.stop_loss}</strong></div>
        <div class="detail-metric"><span>TP1 (50% + BE)</span><strong class="pnl-pos">₹${setup.tp1}</strong></div>
        <div class="detail-metric"><span>TP2 (${setup.rr_ratio}R)</span><strong class="pnl-pos">₹${setup.tp2}</strong></div>
        <div class="detail-metric"><span>Qty / F&amp;O Lot (${setup.lot_size})</span><strong>${setup.suggested_qty} sh (~${setup.fno_lots_equiv} lot)</strong></div>
      </div>
      <ul class="reason-list">${reasonsHtml}</ul>
    `;

    document.getElementById('btn-take-selected-trade')?.addEventListener('click', () => {
      openOrderModalFromSetup(setup);
    });
  }

  function escapeHtml(str) {
    return String(str)
      .replaceAll('&', '&amp;')
      .replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;')
      .replaceAll('"', '&quot;');
  }

  function renderBreadth(breadth, setups) {
    state.breadth = breadth || null;
    const vwapEl = document.getElementById('breadth-vwap-pct');
    const openEl = document.getElementById('breadth-open-pct');
    const advEl = document.getElementById('breadth-adv-pct');
    const regEl = document.getElementById('breadth-regime-badge');
    const topBtn = document.getElementById('btn-jump-rank1');
    const liqEl = document.getElementById('breadth-liquidity-counts');

    if (!breadth) {
      if (liqEl) liqEl.textContent = '—';
      vwapEl.textContent = '—';
      openEl.textContent = '—';
      advEl.textContent = '—';
      regEl.textContent = '—';
      regEl.className = 'badge';
    } else {
      if (liqEl) {
        const bull = breadth.bullish_count || 0;
        const bear = breadth.bearish_count || 0;
        const macro = breadth.macro_bias ? ` (${breadth.macro_bias.replace('_', ' ')})` : '';
        liqEl.innerHTML = `<span style="color:#10b981;">🟢 ${bull} Bull</span> · <span style="color:#ef4444;">🔴 ${bear} Bear</span> <span style="font-size:0.72rem;font-weight:normal;color:#94a3b8;">${macro}</span>`;
      }
      const v = Number(breadth.abv_vwap_pct || 0);
      vwapEl.textContent = `${v}% (${breadth.sample_size || 0})`;
      vwapEl.className = v > 55 ? 'pnl-pos' : v < 45 ? 'pnl-neg' : '';
      openEl.textContent = `${breadth.green_open_pct ?? '—'}%`;
      advEl.textContent = `${breadth.nse_adv_pct ?? '—'}%`;
      const reg = breadth.regime || 'BALANCED';
      if (reg === 'BULL_FAVORABLE') {
        regEl.textContent = 'BULL (>55% · Bear Blocked)';
        regEl.className = 'badge badge-cream';
      } else if (reg === 'BEAR_FAVORABLE') {
        regEl.textContent = 'BEAR (<45% · Short Active)';
        regEl.className = 'badge badge-bear';
      } else {
        regEl.textContent = 'BALANCED (45–55%)';
        regEl.className = 'badge';
      }
    }

    const top = setups && setups.length ? setups[0] : null;
    if (top) {
      topBtn.textContent = `#${top.rank || 1} ${top.symbol} (${top.direction} · ${top.score})`;
      topBtn.disabled = false;
    } else {
      topBtn.textContent = 'No setups yet';
      topBtn.disabled = true;
    }
  }

  /* ------------------ Setups Scanner Rendering ------------------ */
  async function loadSetups() {
    const playbook = document.getElementById('filter-playbook')?.value || 'ALL';
    const style = document.getElementById('filter-style').value;
    const direction = document.getElementById('filter-dir').value;
    const grade = document.getElementById('filter-grade').value;
    const data = await api(
      `/api/setups?playbook=${encodeURIComponent(playbook)}&style=${style}&direction=${direction}&grade=${grade}`
    );
    state.setups = data.items || [];
    renderBreadth(data.breadth, state.setups);

    document.getElementById('ideas-count-badge').textContent = `${state.setups.length} setups`;
    const tabIdeasCount = document.getElementById('tab-ideas-count');
    if (tabIdeasCount) tabIdeasCount.textContent = state.setups.length;
    const scanAt = data.scanner?.last_scan_at
      ? new Date(data.scanner.last_scan_at).toLocaleTimeString('en-IN')
      : '—';
    document.getElementById('scan-meta-text').textContent =
      `Last scan: ${scanAt} · Source: ${(data.scanner?.data_source || 'demo').toUpperCase()}`;

    const tbody = document.getElementById('ideas-tbody');
    tbody.innerHTML = '';

    for (const s of state.setups) {
      const tr = document.createElement('tr');
      if (state.selectedSetup?.id === s.id) tr.classList.add('row-selected');
      const rank = Number(s.rank || 999);
      const dirCls = s.direction === 'LONG' ? 'tag-long' : 'tag-short';
      const gradeCls = s.grade === 'A+' ? 'grade-aplus' : s.grade === 'A' ? 'grade-a' : '';
      const pbTag = s.playbook_tag || 'SMC_OB';
      const pbCls = pbTag === 'CREAM_BULL_V2' ? 'badge-cream' : pbTag === 'STRICT_BEAR_V2' ? 'badge-bear' : '';
      const monsterBadge = s.monster_runner ? ' <span class="badge badge-monster">MONSTER</span>' : '';
      const reasonShort = s.reason_summary || (s.reasons || []).slice(0, 2).join(' | ');

      tr.innerHTML = `
        <td data-value="${rank}"><span class="rank-pill ${rank <= 3 ? 'rank-top' : ''}">#${rank}</span></td>
        <td data-value="${s.symbol}"><strong>${s.symbol}</strong> ${s.sector ? `<span class="sector-pill">${escapeHtml(s.sector)}</span>` : ''}<div class="muted" style="font-size:0.72rem;">${s.style}</div></td>
        <td data-value="${escapeHtml(pbTag + ' ' + (s.trigger_time || ''))}">
          <div><span class="badge ${pbCls}">${escapeHtml(pbTag)}</span>${monsterBadge}</div>
          <div class="trigger-cell">${escapeHtml(s.trigger_time || '—')}</div>
        </td>
        <td data-value="${s.direction}"><span class="badge ${dirCls}">${s.direction}</span></td>
        <td data-value="${s.score}"><span class="badge ${gradeCls}">${s.grade} · ${s.score}</span></td>
        <td data-value="${s.entry_price}">₹${s.entry_price}</td>
        <td data-value="${s.sl_pct}">${s.sl_pct}%</td>
        <td data-value="${s.rr_ratio}">1:${s.rr_ratio}</td>
        <td data-value="${escapeHtml(reasonShort)}" class="reason-cell" title="${escapeHtml((s.reasons || []).join('\n'))}">${escapeHtml(reasonShort)}</td>
        <td><button type="button" class="btn btn-primary btn-sm btn-paper-row">Paper</button></td>
      `;

      tr.addEventListener('click', (e) => {
        if (e.target.closest('.btn-paper-row')) return;
        tbody.querySelectorAll('tr').forEach((r) => r.classList.remove('row-selected'));
        tr.classList.add('row-selected');
        const tf = s.style === 'SWING' ? '1h' : '15m';
        openChartModal(s.symbol, tf, s);
      });

      tr.querySelector('.btn-paper-row').addEventListener('click', () => {
        openOrderModalFromSetup(s);
      });

      tbody.appendChild(tr);
    }
  }

  /* ------------------ Paper Portfolio Rendering ------------------ */
  async function loadPortfolio() {
    const data = await api('/api/paper/portfolio');
    renderPortfolioData(data.portfolio, data.positions, data.trades);
  }

  function renderPortfolioData(p, positions, trades) {
    state.portfolio = p;
    state.positions = positions || [];
    if (trades) state.trades = trades;

    document.getElementById('header-equity').textContent = fmtInr(p.equity);
    const hdrPnl = document.getElementById('header-pnl');
    hdrPnl.textContent = `${p.total_pnl >= 0 ? '+' : ''}${fmtInr(p.total_pnl)} (${p.return_pct}%)`;
    hdrPnl.className = p.total_pnl >= 0 ? 'pnl-pos' : 'pnl-neg';

    document.getElementById('tab-open-count').textContent = String(p.open_count);
    document.getElementById('kpi-equity').textContent = fmtInr(p.equity);
    const kReal = document.getElementById('kpi-realized');
    kReal.textContent = fmtInr(p.realized_pnl);
    kReal.className = p.realized_pnl >= 0 ? 'pnl-pos' : 'pnl-neg';

    const kUnr = document.getElementById('kpi-unrealized');
    kUnr.textContent = fmtInr(p.unrealized_pnl);
    kUnr.className = p.unrealized_pnl >= 0 ? 'pnl-pos' : 'pnl-neg';

    document.getElementById('kpi-winrate').textContent = `${p.win_rate}% (${p.closed_trades_count})`;
    document.getElementById('kpi-pf').textContent = String(p.profit_factor);
    document.getElementById('kpi-avgr').textContent = `${p.avg_r_multiple}R`;

    // Sync risk inputs
    if (p.settings) {
      document.getElementById('cfg-risk-inr').value = p.settings.risk_per_trade_inr;
      document.getElementById('cfg-min-rr').value = p.settings.min_rr_ratio;
      document.getElementById('cfg-max-sl-intra').value = p.settings.max_sl_pct_intraday;
      document.getElementById('cfg-max-sl-swing').value = p.settings.max_sl_pct_swing;
      document.getElementById('cfg-auto-paper').checked = Boolean(p.settings.auto_paper_trade);
    }

    const posBody = document.getElementById('positions-tbody');
    posBody.innerHTML = '';
    if (!state.positions.length) {
      posBody.innerHTML = `<tr><td colspan="11" class="muted">No open paper positions. Click "Paper" on any setup to start tracking.</td></tr>`;
    } else {
      for (const pos of state.positions) {
        const tr = document.createElement('tr');
        const dirCls = pos.direction === 'LONG' ? 'tag-long' : 'tag-short';
        const pnlCls = pos.unrealized_pnl >= 0 ? 'pnl-pos' : 'pnl-neg';
        tr.innerHTML = `
          <td><strong>${pos.symbol}</strong></td>
          <td>${pos.style}</td>
          <td><span class="badge ${dirCls}">${pos.direction}</span></td>
          <td>${pos.remaining_qty}/${pos.initial_qty}</td>
          <td>₹${pos.entry_price}</td>
          <td>₹${pos.current_price}</td>
          <td>₹${pos.stop_loss} <span class="muted">(₹${pos.initial_stop_loss})</span></td>
          <td>₹${pos.tp1} / ₹${pos.tp2}</td>
          <td class="${pnlCls}">${fmtInr(pos.unrealized_pnl)}</td>
          <td class="${pnlCls}">${pos.current_r}R</td>
          <td>
            <div class="row-actions">
              <button type="button" class="btn btn-ghost btn-sm act-be">SL→BE</button>
              <button type="button" class="btn btn-danger-ghost btn-sm act-close">Close</button>
            </div>
          </td>
        `;
        tr.querySelector('.act-be').addEventListener('click', async () => {
          await api(`/api/paper/positions/${pos.id}/breakeven`, { method: 'POST' });
          toast(`${pos.symbol}: SL moved to breakeven ₹${pos.entry_price}`);
          loadPortfolio();
        });
        tr.querySelector('.act-close').addEventListener('click', async () => {
          await api(`/api/paper/positions/${pos.id}/close`, { method: 'POST' });
          toast(`${pos.symbol}: Paper position closed`);
          loadPortfolio();
        });
        posBody.appendChild(tr);
      }
    }

    if (trades) {
      const trBody = document.getElementById('trades-tbody');
      trBody.innerHTML = '';
      for (const t of trades) {
        const tr = document.createElement('tr');
        const dirCls = t.direction === 'LONG' ? 'tag-long' : 'tag-short';
        const pnlCls = t.net_pnl >= 0 ? 'pnl-pos' : 'pnl-neg';
        tr.innerHTML = `
          <td data-value="${t.symbol}"><strong>${t.symbol}</strong></td>
          <td data-value="${t.style}">${t.style}</td>
          <td data-value="${t.direction}"><span class="badge ${dirCls}">${t.direction}</span></td>
          <td data-value="${t.qty}">${t.qty}</td>
          <td data-value="${t.entry_price}">₹${t.entry_price}</td>
          <td data-value="${t.exit_price}">₹${t.exit_price}</td>
          <td data-value="${t.net_pnl}" class="${pnlCls}">${fmtInr(t.net_pnl)}</td>
          <td data-value="${t.r_multiple}" class="${pnlCls}">${t.r_multiple}R</td>
          <td data-value="${t.exit_reason}">${t.exit_reason}</td>
        `;
        trBody.appendChild(tr);
      }
    }
  }

  /* ------------------ Universe ------------------ */
  async function loadUniverse(q = '') {
    const data = await api(`/api/universe?q=${encodeURIComponent(q)}`);
    state.universe = data.items || [];
    if (!q) {
      document.getElementById('tab-universe-count').textContent = String(data.total);
    }
    const tbody = document.getElementById('universe-tbody');
    tbody.innerHTML = '';
    for (const item of state.universe.slice(0, 120)) {
      const tr = document.createElement('tr');
      tr.innerHTML = `
        <td><strong>${item.symbol}</strong></td>
        <td>${escapeHtml(item.name)}</td>
        <td>${item.equity_security_id}</td>
        <td>${item.fno_lot_size}</td>
        <td><button type="button" class="btn btn-ghost btn-sm">Inspect Chart</button></td>
      `;
      tr.querySelector('button').addEventListener('click', () => {
        openChartModal(item.symbol, state.timeframe, null);
      });
      tbody.appendChild(tr);
    }
  }

  /* ------------------ Date-Wise T-1 Watchlist ------------------ */
  let lastCopyAnnouncement = '';
  const copyTimers = new WeakMap();

  function reportCopyFeedback(button, ok, count = 0) {
    const tip = document.getElementById('watchlist-copy-tip');
    if (!button || !tip) return;
    clearTimeout(copyTimers.get(button));
    button.removeAttribute('data-copied');
    button.removeAttribute('data-failed');
    let msg = ok ? `Copied ${count}` : 'Copy failed';
    if (msg === lastCopyAnnouncement) msg += '\u00A0';
    lastCopyAnnouncement = msg;
    tip.textContent = '';
    void button.offsetWidth;
    button.setAttribute(ok ? 'data-copied' : 'data-failed', '');
    requestAnimationFrame(() => {
      tip.textContent = msg;
    });
    copyTimers.set(
      button,
      setTimeout(() => {
        button.removeAttribute('data-copied');
        button.removeAttribute('data-failed');
        tip.textContent = '';
      }, 2200)
    );
  }

  function legacyCopyText(text) {
    const field = Object.assign(document.createElement('textarea'), { value: text });
    field.setAttribute('readonly', '');
    field.style.cssText = 'position:fixed;inset-block-start:0;opacity:0';
    document.body.append(field);
    field.select();
    try {
      return document.execCommand('copy');
    } finally {
      field.remove();
    }
  }

  async function copyWatchlistSymbols(button) {
    const srcEl = document.getElementById('watchlist-copy-source');
    const text = (srcEl?.textContent || '').trim();
    if (!text) {
      reportCopyFeedback(button, false);
      return;
    }
    try {
      await navigator.clipboard.writeText(text);
      reportCopyFeedback(button, true, state.watchlist.length);
    } catch {
      if (legacyCopyText(text)) {
        reportCopyFeedback(button, true, state.watchlist.length);
      } else {
        reportCopyFeedback(button, false);
      }
    }
  }

  async function loadWatchlist(explicitDate = null) {
    const dateSelect = document.getElementById('watchlist-date-select');
    const biasSelect = document.getElementById('watchlist-bias-filter');
    const chosenDate = explicitDate !== null ? explicitDate : (dateSelect?.value || state.watchlistDate || '');
    const bias = biasSelect?.value || 'ALL';
    const qs = new URLSearchParams({ bias });
    if (chosenDate) qs.set('target_date', chosenDate);

    const data = await api(`/api/watchlist?${qs.toString()}`);
    state.watchlist = data.items || [];
    state.watchlistDates = data.dates || [];
    state.watchlistDate = data.target_date || '';

    document.getElementById('tab-watchlist-count').textContent = String(data.total || 0);
    document.getElementById('watchlist-meta-badge').textContent =
      data.target_date
        ? `Target: ${data.target_date} (from T-1 ${data.t1_date || '—'}) · ${data.total} picks`
        : `${data.total} picks`;

    if (dateSelect) {
      dateSelect.innerHTML = '';
      for (const d of state.watchlistDates) {
        const opt = document.createElement('option');
        opt.value = d.target_date;
        opt.textContent = `${d.target_date} (T-1 ${d.t1_date} · #1 ${d.top_symbol || ''})`;
        if (d.target_date === state.watchlistDate) opt.selected = true;
        dateSelect.appendChild(opt);
      }
    }

    const csvLink = document.getElementById('btn-download-watchlist-csv');
    if (csvLink) {
      csvLink.href = state.watchlistDate
        ? `/api/watchlist/csv?target_date=${encodeURIComponent(state.watchlistDate)}`
        : '/api/watchlist/csv';
    }
    const copySrc = document.getElementById('watchlist-copy-source');
    if (copySrc) copySrc.textContent = data.copy_text || '';

    const tbody = document.getElementById('watchlist-tbody');
    tbody.innerHTML = '';
    if (!state.watchlist.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="muted">No watchlist candidates match this filter. Click "Rebuild T-1".</td></tr>`;
      return;
    }

    for (const w of state.watchlist) {
      const tr = document.createElement('tr');
      const rank = Number(w.rank || 999);
      const dirCls = w.bias_hint === 'LONG' ? 'tag-long' : 'tag-short';
      const reasonsStr = (w.reasons || []).join(' | ');
      const tagCls = String(w.tags || '').includes('MONSTER')
        ? 'badge-monster'
        : w.anti_chasing
        ? 'badge-anti'
        : '';
      tr.innerHTML = `
        <td data-value="${rank}"><span class="rank-pill ${rank <= 3 ? 'rank-top' : ''}">#${rank}</span></td>
        <td data-value="${w.symbol}"><strong>${w.symbol}</strong><div class="muted" style="font-size:0.72rem;">PM ${w.pm_rv || 0}x · ATR ${w.atr_pct || 0}%</div></td>
        <td data-value="${w.bias_hint}"><span class="badge ${dirCls}">${w.bias_hint}</span></td>
        <td data-value="${w.score}"><strong>${w.score}</strong></td>
        <td data-value="${escapeHtml(w.trigger_time)}" class="trigger-cell">${escapeHtml(w.trigger_time)}</td>
        <td data-value="${escapeHtml((w.tags || '') + ' ' + reasonsStr)}" class="reason-cell">
          <div style="margin-bottom:0.2rem;"><span class="badge ${tagCls}">${escapeHtml(w.tags || 'WATCH')}</span></div>
          <div>${escapeHtml(reasonsStr)}</div>
        </td>
        <td><button type="button" class="btn btn-ghost btn-sm btn-wl-chart">Inspect</button></td>
      `;
      tr.querySelector('.btn-wl-chart').addEventListener('click', () => {
        const matchSetup = state.setups.find((s) => s.symbol === w.symbol) || null;
        openChartModal(w.symbol, '15m', matchSetup);
      });
      tbody.appendChild(tr);
    }
  }

  async function loadLiveMomentum(forceRefresh = false) {
    const bias = document.getElementById('live-mom-bias-filter')?.value || 'OPTION_READY';
    if (forceRefresh) {
      await api('/api/watchlist/live/refresh', { method: 'POST' });
    }
    const data = await api(`/api/watchlist/live?bias=${encodeURIComponent(bias)}`);
    state.liveMomentum = data.items || [];

    const badge = document.getElementById('live-momentum-badge');
    if (badge) {
      const timeStr = new Date().toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
      badge.textContent = `${state.liveMomentum.length} confirmed · ${timeStr} IST`;
    }

    if (data.breadth) {
      renderBreadth(data.breadth, state.setups);
    }

    const tbody = document.getElementById('live-momentum-tbody');
    if (!tbody) return;
    tbody.innerHTML = '';
    if (!state.liveMomentum.length) {
      const emptyMsg = bias === 'OPTION_READY'
        ? 'No low-decay Pullback/Breakout option entries right now. Switch Filter to "All Momentum Movers" to inspect extended or pulling-back stocks.'
        : 'No stocks currently match all live momentum &amp; VWAP conditions for this filter. Click "Refresh Live Momentum" during market hours.';
      tbody.innerHTML = `<tr><td colspan="8" class="muted">${emptyMsg}</td></tr>`;
      return;
    }

    for (const m of state.liveMomentum) {
      const tr = document.createElement('tr');
      const rank = Number(m.rank || 999);
      const dirCls = m.direction === 'LONG' ? 'tag-long' : 'tag-short';
      const pbCls = m.status_tag === 'CREAM_BULL_V2'
        ? 'badge-cream'
        : m.status_tag === 'STRICT_BEAR_V2'
        ? 'badge-bear'
        : '';
      const optCls = m.option_safe
        ? 'badge-opt-ready'
        : m.option_phase === 'WAIT_PULLBACK'
        ? 'badge-opt-warn'
        : 'badge-opt-decay';
      const optPill = m.option_label
        ? `<span class="badge ${optCls}">${escapeHtml(m.option_label)}</span>`
        : '';
      const wlPill = m.in_watchlist
        ? ` <span class="badge badge-wl">T-1 #${m.watchlist_rank || ''}</span>`
        : '';
      const monsterBadge = m.monster_runner
        ? ' <span class="badge badge-monster">MONSTER</span>'
        : '';
      const moveCls = Number(m.move_pct) >= 0 ? 'pnl-pos' : 'pnl-neg';
      const reasonsStr = (m.reasons || []).join(' | ');
      const matchSetup = state.setups.find((s) => s.id === m.setup_id) ||
        state.setups.find((s) => s.symbol === m.symbol && s.direction === m.direction) ||
        null;

      const ob = m.order_block || {};
      const obStatus = ob.status || 'OB ACTIVE';
      const obCls = obStatus === 'OB_BREAKOUT_CONFIRMED'
        ? 'badge-cream'
        : obStatus === 'OB_RETEST_BOUNCE'
        ? 'badge-opt-ready'
        : 'badge-opt-warn';
      const opt = m.option_strike || {};
      const rankPercentile = m.percentile_rank ? m.percentile_rank.split(' ')[0] : '';

      tr.innerHTML = `
        <td data-value="${rank}">
          <span class="rank-pill ${rank <= 3 ? 'rank-top' : ''}">#${rank}</span>
          ${rankPercentile ? `<div class="muted" style="font-size:0.68rem;font-weight:700;margin-top:0.18rem;color:var(--info-text);">${rankPercentile}</div>` : ''}
        </td>
        <td data-value="${m.symbol}">
          <div><strong>${m.symbol}</strong>${wlPill}</div>
          <div style="font-size:0.74rem;font-weight:700;color:${m.direction === 'LONG' ? '#10b981' : '#ef4444'}">${escapeHtml(m.oi_build_up || '')}</div>
          <div class="muted" style="font-size:0.70rem;">Δ ${escapeHtml(m.vol_delta_shares || '—')} (${escapeHtml(m.vol_delta_status || '')})</div>
        </td>
        <td data-value="${m.direction}">
          <span class="badge ${dirCls}">${m.direction}</span>
          <div style="display:flex;flex-wrap:wrap;gap:0.25rem;margin-top:0.25rem;">${optPill}<span class="badge ${pbCls}">${escapeHtml(m.status_tag)}</span>${monsterBadge}</div>
          <div class="muted" style="font-size:0.68rem;margin-top:0.15rem;">Conv: ${m.conviction_score || m.score}/100</div>
        </td>
        <td data-value="${ob.ob_low || 0}">
          <div style="font-size:0.78rem;font-weight:700;">${escapeHtml(ob.ob_zone || '—')}</div>
          <div style="margin-top:0.15rem;"><span class="badge ${obCls}" style="font-size:0.66rem;">${escapeHtml(obStatus)}</span></div>
          <div style="font-size:0.68rem;color:#94a3b8;margin-top:0.2rem;line-height:1.2;">
            ${ob.weekly_ob?.zone && ob.weekly_ob.zone !== 'None' ? `<div><strong style="color:#f59e0b;">W:</strong> ${escapeHtml(ob.weekly_ob.zone)}</div>` : ''}
            ${ob.daily_ob?.zone && ob.daily_ob.zone !== 'None' ? `<div><strong style="color:var(--info-text);">D:</strong> ${escapeHtml(ob.daily_ob.zone)}</div>` : ''}
            ${ob.hourly_ob?.zone && ob.hourly_ob.zone !== 'None' ? `<div><strong style="color:#a855f7;">1H:</strong> ${escapeHtml(ob.hourly_ob.zone)}</div>` : ''}
            ${ob.htf_warning ? `<div style="color:#ef4444;font-weight:700;">⚠️ ${escapeHtml(ob.htf_warning)}</div>` : ''}
          </div>
          <div class="muted" style="font-size:0.68rem;margin-top:0.15rem;">SL ₹${ob.s1 ?? '—'} · R1 ₹${ob.r1 ?? '—'}</div>
        </td>
        <td data-value="${opt.strike || 0}">
          <div style="font-size:0.82rem;font-weight:700;color:var(--info-text);">🎯 ${escapeHtml(opt.option_name || '—')}</div>
          <div style="font-size:0.72rem;color:#cbd5e1;">~₹${opt.est_premium ?? '—'} · 1L (x${opt.lot_size ?? 1}): ₹${Number(opt.est_capital_inr || 0).toLocaleString('en-IN')}</div>
          <div class="muted" style="font-size:0.70rem;">SL ₹${opt.sl_premium ?? '—'} | TP ₹${opt.tp1_premium ?? '—'} (${opt.expected_roi || '+45%'})</div>
        </td>
        <td data-value="${m.move_pct}">
          <span class="${moveCls}" style="font-weight:700;">${m.move_pct >= 0 ? '+' : ''}${m.move_pct}% Open</span>
          <div class="muted" style="font-size:0.70rem;">Day ${m.day_pct >= 0 ? '+' : ''}${m.day_pct}%</div>
          <div class="muted" style="font-size:0.70rem;">VWAP ${m.vwap_diff_pct >= 0 ? '+' : ''}${m.vwap_diff_pct}% (₹${m.vwap})</div>
        </td>
        <td data-value="${escapeHtml(reasonsStr)}" class="reason-cell">
          <div class="trigger-cell" style="margin-bottom:0.15rem;font-size:0.74rem;font-weight:600;">${escapeHtml(m.trigger_time || '')}</div>
          <div class="muted" style="font-size:0.70rem;">${escapeHtml(reasonsStr)}</div>
        </td>
        <td>
          <div class="row-actions">
            <button type="button" class="btn btn-ghost btn-sm btn-lm-chart">Chart</button>
            <button type="button" class="btn btn-ghost btn-sm btn-lm-oc">Option Chain</button>
            ${matchSetup ? '<button type="button" class="btn btn-primary btn-sm btn-lm-paper">Paper</button>' : ''}
          </div>
        </td>
      `;

      tr.querySelector('.btn-lm-chart').addEventListener('click', () => {
        openChartModal(m.symbol, '15m', matchSetup);
      });
      tr.querySelector('.btn-lm-oc')?.addEventListener('click', () => {
        openOptionChainModal(m.symbol);
      });
      tr.querySelector('.btn-lm-paper')?.addEventListener('click', () => {
        if (matchSetup) openOrderModalFromSetup(matchSetup);
      });
      tbody.appendChild(tr);
    }
  }

  /* ------------------ Live Alerts Audit Timeline ------------------ */
  async function loadLiveAlerts(explicitDate = null) {
    const dateSelEl = document.getElementById('alerts-date-select');
    const eventFilter = document.getElementById('alerts-event-filter')?.value || 'ALL';
    const symFilter = (document.getElementById('alerts-symbol-search')?.value || '').trim().toUpperCase();
    const selectedDate = explicitDate !== null ? explicitDate : (state.userSelectedAlertsDate || '');

    let url = `/api/alerts/live?event_type=${encodeURIComponent(eventFilter)}&limit=250`;
    if (selectedDate) {
      url += `&trade_date=${encodeURIComponent(selectedDate)}`;
    }
    const data = await api(url);
    const alerts = data.alerts || [];
    const avail = data.available_dates || [];
    const todayStr = data.today_date || '';
    const activeDate = data.trade_date || avail[0] || todayStr;

    // Dynamically populate session date dropdown
    if (dateSelEl && avail.length > 0) {
      const targetToSelect = state.userSelectedAlertsDate && avail.includes(state.userSelectedAlertsDate)
        ? state.userSelectedAlertsDate
        : activeDate;

      if (dateSelEl.options.length !== avail.length || (avail[0] && !dateSelEl.options[0]?.text.includes(avail[0]))) {
        dateSelEl.innerHTML = avail
          .map((d, idx) => {
            let label;
            if (d === todayStr) {
              label = `Today (${d}) - LIVE 🟢`;
            } else if (idx === 1 && avail[0] === todayStr) {
              label = `Yesterday (${d})`;
            } else {
              label = `Historical (${d})`;
            }
            const isSel = (d === targetToSelect) ? 'selected' : '';
            return `<option value="${d}" ${isSel}>${label}</option>`;
          })
          .join('');
      }
      dateSelEl.value = targetToSelect;
    }

    // Ensure newest alerts are always displayed on top
    alerts.sort((a, b) => (b.epoch_ts || 0) - (a.epoch_ts || 0));
    state.liveAlerts = alerts;

    let hasNew = false;
    for (const a of alerts) {
      if (a.alert_id && !state.knownAlertIds.has(a.alert_id)) {
        state.knownAlertIds.add(a.alert_id);
        hasNew = true;
      }
    }
    if (hasNew && state.initialAlertsLoaded) {
      playAlertChime();
    }
    state.initialAlertsLoaded = true;

    const badge = document.getElementById('alerts-count-badge');
    if (badge) badge.textContent = `${alerts.length} alerts`;
    const tabCount = document.getElementById('tab-alerts-count');
    if (tabCount) tabCount.textContent = alerts.length;

    const tbody = document.getElementById('live-alerts-tbody');
    if (!tbody) return;
    tbody.innerHTML = '';

    const filtered = symFilter ? alerts.filter((a) => a.symbol.toUpperCase().includes(symFilter)) : alerts;

    if (!filtered.length) {
      tbody.innerHTML = `<tr><td colspan="8" class="muted">No live alerts logged yet today. Ticks and Order Block triggers are actively monitored.</td></tr>`;
      return;
    }

    for (const a of filtered) {
      const tr = document.createElement('tr');
      const dirCls = a.direction === 'LONG' ? 'tag-long' : 'tag-short';
      const ev = a.event_type || 'TRIGGER';
      const evCls = ev === 'OB_BREAKOUT'
        ? 'badge-breakout'
        : ev === 'TARGET_R1_HIT'
        ? 'badge-target'
        : ev.includes('EXIT') || ev === 'INVALIDATION_EXIT'
        ? 'badge-exit'
        : ev === 'INSTITUTIONAL_SQUEEZE'
        ? 'badge-squeeze'
        : ev === 'OB_RETEST_BOUNCE' || ev === 'SWEEP_REVERSAL'
        ? 'badge-retest'
        : 'badge-cream';

      const moveCls = Number(a.move_pct) >= 0 ? 'pnl-pos' : 'pnl-neg';
      const reasonMain = (a.reasons && a.reasons[0]) || '';

      tr.innerHTML = `
        <td data-value="${a.epoch_ts || 0}">
          <span class="time-pill">${escapeHtml(a.timestamp_ist || '—')}</span>
        </td>
        <td data-value="${a.symbol}">
          <div><strong>${a.symbol}</strong> <span class="badge ${dirCls}">${a.direction}</span></div>
          <div class="muted" style="font-size:0.70rem;">₹${Number(a.price).toLocaleString('en-IN', {minimumFractionDigits: 2})}</div>
          ${a.rr_ratio ? `<div style="font-size:0.68rem;color:var(--info-text);font-weight:700;margin-top:2px;">RR ${escapeHtml(a.rr_ratio)} (+${a.reward_pts} pts)</div>` : ''}
        </td>
        <td data-value="${ev}">
          <div><span class="badge ${evCls}">${escapeHtml(ev.replaceAll('_', ' '))}</span></div>
          <div class="muted" style="font-size:0.72rem;margin-top:0.2rem;">${escapeHtml(reasonMain)}</div>
        </td>
        <td data-value="${a.move_pct}">
          <span class="${moveCls}" style="font-weight:700;">${a.move_pct >= 0 ? '+' : ''}${a.move_pct}%</span>
          <div class="muted" style="font-size:0.70rem;">VWAP ₹${a.vwap}</div>
        </td>
        <td data-value="${a.ob_zone}">
          <div style="font-size:0.78rem;font-weight:700;">${escapeHtml(a.ob_zone || '—')}</div>
          ${a.htf_level_name ? `<div class="badge ${getHtfBadgeClass(a.htf_level_name)}" style="padding:1px 6px;margin:2px 0;">🏛️ ${escapeHtml(a.htf_level_name)}</div>` : ''}
          <div class="muted" style="font-size:0.70rem;">S1 ₹${a.s1} · R1 ₹${a.r1}</div>
        </td>
        <td data-value="${a.option_est_premium}">
          <div style="font-size:0.80rem;font-weight:700;color:var(--info-text);">🎯 ${escapeHtml(a.option_strike_name || '—')}</div>
          ${a.option_chain_sr ? `<div style="font-size:0.70rem;color:#cbd5e1;font-weight:600;margin:2px 0;">📊 ${escapeHtml(a.option_chain_sr)}</div>` : ''}
          <div class="muted" style="font-size:0.70rem;">Prem: ~₹${a.option_est_premium} · 1L: ₹${Number(a.option_lot_capital || 0).toLocaleString('en-IN')}</div>
          <div class="muted" style="font-size:0.70rem;">SL ₹${a.option_sl_premium} | TP1 ₹${a.option_tp1_premium}</div>
        </td>
        <td data-value="${escapeHtml(a.oi_build_up)}">
          <div style="font-size:0.76rem;font-weight:700;color:${a.direction === 'LONG' ? '#10b981' : '#ef4444'}">${escapeHtml(a.oi_build_up || '—')}</div>
          ${a.candle_pattern ? `<div class="badge badge-pattern" style="margin-top:2px;">🕯️ ${escapeHtml(a.candle_pattern)}</div>` : ''}
          ${a.volume_reaction ? `<div style="font-size:0.68rem;color:var(--warn-text);font-weight:600;margin-top:2px;">${escapeHtml(a.volume_reaction)}</div>` : ''}
          <div class="muted" style="font-size:0.70rem;">Delta ${escapeHtml(a.vol_delta_shares || '—')}</div>
        </td>
        <td>
          <div class="row-actions">
            <button type="button" class="btn btn-ghost btn-sm btn-alt-oc">Option Chain</button>
            <button type="button" class="btn btn-primary btn-sm btn-alt-chart">Chart</button>
          </div>
        </td>
      `;

      tr.querySelector('.btn-alt-oc').addEventListener('click', () => {
        openOptionChainModal(a.symbol);
      });
      tr.querySelector('.btn-alt-chart').addEventListener('click', () => {
        const matchSetup = state.setups.find((s) => s.symbol === a.symbol);
        openChartModal(a.symbol, '15m', matchSetup);
      });

      tbody.appendChild(tr);
    }
  }

  /* ------------------ HTF Liquidity Radar (BSL / SSL) ------------------ */
  async function loadLiquidityRadar(explicitDate = null) {
    const dateSelEl = document.getElementById('liquidity-date-select');
    const statusSelEl = document.getElementById('liquidity-status-filter');
    const aiFilterEl = document.getElementById('liquidity-ai-filter');
    const selectedDate = explicitDate !== null ? explicitDate : (state.userSelectedLiquidityDate || '');
    const selectedStatus = statusSelEl?.value || 'ALL';
    const selectedAi = aiFilterEl?.value || 'ALL';
    const tbody = document.getElementById('liquidity-tbody');
    if (!tbody) return;

    try {
      let url = selectedDate
        ? `/api/liquidity/radar?trade_date=${encodeURIComponent(selectedDate)}`
        : '/api/liquidity/radar';
      if (selectedStatus && selectedStatus !== 'ALL') {
        url += (url.includes('?') ? '&' : '?') + `outcome=${encodeURIComponent(selectedStatus)}`;
      }
      state.liqCache = state.liqCache || {};
      const cachedLiq = state.liqCache[url];
      let data = cachedLiq ? cachedLiq.data : null;
      if (!data) {
        data = await api(url);
        state.liqCache[url] = { ts: Date.now(), data };
      } else if (Date.now() - cachedLiq.ts > 12000) {
        api(url).then((fresh) => {
          state.liqCache[url] = { ts: Date.now(), data: fresh };
        }).catch(() => {});
      }
      let setups = data.setups || [];
      // Apply AI Confluence Grade filter
      if (selectedAi === 'GRADE_A_PLUS') {
        setups = setups.filter((s) => (s.ai_score || 0) >= 75);
      } else if (selectedAi === 'GRADE_A') {
        setups = setups.filter((s) => (s.ai_score || 0) >= 60);
      }

      const allLiqCount = setups.length;
      const revLiqCount = setups.filter((s) => s.is_confirmed_reversal).length;
      const boLiqCount = setups.filter((s) => s.is_confirmed_breakout).length;
      const htfCard = document.getElementById('htf-pb-monitor-card');
      if (htfCard) {
        if (state.liqPreset === 'CONFIRMED_REVERSALS') {
          htfCard.hidden = false;
          loadHtfPbMonitor(data.trade_date || selectedDate).catch(() => {});
        } else {
          htfCard.hidden = true;
        }
      }
      if (state.liqPreset === 'CONFIRMED_REVERSALS') {
        setups = setups.filter((s) => s.is_confirmed_reversal === true);
        setups.sort((a, b) => (Number(b.is_max_acc_reversal ? 1 : 0) - Number(a.is_max_acc_reversal ? 1 : 0)) || ((b.epoch_ts || 0) - (a.epoch_ts || 0)));
      } else if (state.liqPreset === 'CONFIRMED_BREAKOUTS') {
        setups = setups.filter((s) => s.is_confirmed_breakout === true);
        setups.sort((a, b) => (Number(b.is_max_acc_breakout ? 1 : 0) - Number(a.is_max_acc_breakout ? 1 : 0)) || ((b.epoch_ts || 0) - (a.epoch_ts || 0)));
      } else {
        setups.sort((a, b) => (b.epoch_ts || 0) - (a.epoch_ts || 0));
      }
      const avail = data.available_dates || [];
      const todayStr = data.today_date || '';
      const activeDate = data.trade_date || avail[0] || todayStr;

      // Dynamically populate date dropdown ensuring today's date is selected by default
      if (dateSelEl && avail.length > 0) {
        const targetToSelect = state.userSelectedLiquidityDate && avail.includes(state.userSelectedLiquidityDate)
          ? state.userSelectedLiquidityDate
          : activeDate;

        if (dateSelEl.options.length !== avail.length || (avail[0] && !dateSelEl.options[0]?.text.includes(avail[0]))) {
          dateSelEl.innerHTML = avail
            .map((d, idx) => {
              let label;
              if (d === todayStr) {
                label = `Today (${d}) - LIVE 🟢`;
              } else if (idx === 1 && avail[0] === todayStr) {
                label = `Yesterday (${d})`;
              } else {
                label = `Historical (${d})`;
              }
              const isSel = (d === targetToSelect) ? 'selected' : '';
              return `<option value="${d}" ${isSel}>${label}</option>`;
            })
            .join('');
        }
        dateSelEl.value = targetToSelect;
      }

      const badge = document.getElementById('liquidity-count-badge');
      if (badge) badge.textContent = `${setups.length} setups`;
      const tabCount = document.getElementById('tab-liquidity-count');
      if (tabCount) tabCount.textContent = allLiqCount;
      const revTabCount = document.getElementById('tab-reversals-count');
      if (revTabCount) revTabCount.textContent = revLiqCount;
      const boTabCount = document.getElementById('tab-breakouts-count');
      if (boTabCount) boTabCount.textContent = boLiqCount;

      if (!setups.length) {
        const isToday = (data.trade_date === data.today_date);
        const msg = isToday
          ? `⚡ Today's Market Session (${escapeHtml(data.trade_date)}) is starting / LIVE. Point-in-time setups and proximity alerts will stream in automatically as 5m candles close.`
          : `No liquidity setups found for ${escapeHtml(data.trade_date || selectedDate)} (Filter: ${escapeHtml(selectedStatus)}, AI: ${escapeHtml(selectedAi)}).`;
        tbody.innerHTML = `<tr><td colspan="9" class="muted" style="text-align:center;padding:1.5rem;">${msg}</td></tr>`;
        return;
      }

      tbody.innerHTML = '';
      for (const s of setups) {
        const tr = document.createElement('tr');
        const isApproaching = s.setup_name.includes('Approaching');
        const dirCls = s.direction.includes('LONG') ? 'tag-long' : s.direction.includes('SHORT') ? 'tag-short' : 'tag-neutral';
        const setupCls = isApproaching ? 'badge-approaching' : (s.setup_name.includes('Sweep') ? 'badge-breakout' : 'badge-retest');
        const lvlCls = getHtfBadgeClass(s.level_type);
        const aiScore = Number(s.ai_score ?? 50).toFixed(0);
        const aiGrade = s.ai_grade || 'C';
        const aiCls = getAiBadgeClass(aiGrade);
        const aiTooltip = (s.ai_drivers && s.ai_drivers.length)
          ? `360° AI Confluence: ${aiScore}% (${aiGrade})\nKey Drivers:\n• ${s.ai_drivers.join('\n• ')}`
          : `360° AI Confluence: ${aiScore}% (${aiGrade})`;

        const locState = s.t1_location_state || '';
        const locBadge = locState === 'AIR_POCKET_VACUUM'
          ? `<span class="badge" style="background:rgba(16,185,129,0.18);color:var(--bull-text);border:1px solid rgba(16,185,129,0.35);font-size:0.71rem;" title="${escapeHtml(s.t1_location_summary || 'Air Pocket')}">🚀 Air Pocket (${s.air_pocket_headroom_pct || 0}%)</span>`
          : (locState === 'GATE_S&R_TEST'
            ? `<span class="badge" style="background:rgba(239,68,68,0.18);color:var(--bear-text);border:1px solid rgba(239,68,68,0.35);font-size:0.71rem;" title="${escapeHtml(s.t1_location_summary || 'At-The-Gate S&R')}">🎯 S&amp;R Gate</span>`
            : (locState === 'DAY2_FOLLOW_THROUGH'
              ? `<span class="badge" style="background:rgba(168,85,247,0.18);color:#c084fc;border:1px solid rgba(168,85,247,0.35);font-size:0.71rem;" title="${escapeHtml(s.t1_location_summary || 'Day-2 Follow-Through')}">⚡ Day-2 Sprint</span>`
              : ''));

        const arch = s.m5_archetype || '';
        const archBadge = arch === 'OPEN_DRIVE'
          ? `<span class="badge" style="background:rgba(245,158,11,0.18);color:var(--warn-text);border:1px solid rgba(245,158,11,0.35);font-size:0.71rem;">🏎️ Open-Drive</span>`
          : (arch === 'SPRING_ABSORPTION'
            ? `<span class="badge" style="background:rgba(14,165,233,0.18);color:var(--info-text);border:1px solid rgba(14,165,233,0.35);font-size:0.71rem;">🌊 Spring Sweep</span>`
            : (arch === 'VWAP_HOLD_BOUNCE'
              ? `<span class="badge" style="background:rgba(99,102,241,0.18);color:#818cf8;border:1px solid rgba(99,102,241,0.35);font-size:0.71rem;">⚓ VWAP Hold</span>`
              : (arch === 'BREAKOUT_DRY_SHELF'
                ? `<span class="badge" style="background:rgba(234,179,8,0.18);color:var(--warn-text);border:1px solid rgba(234,179,8,0.35);font-size:0.71rem;">📦 Dry Shelf</span>`
                : '')));

        const oiBadge = s.oi_badge && !s.oi_badge.includes('Neutral')
          ? `<span class="badge" style="background:${s.oi_badge.includes('Long Buildup') ? 'rgba(16,185,129,0.18)' : (s.oi_badge.includes('Short Buildup') ? 'rgba(239,68,68,0.18)' : 'rgba(245,158,11,0.18)')};color:${s.oi_badge.includes('Long Buildup') ? 'var(--bull-text)' : (s.oi_badge.includes('Short Buildup') ? 'var(--bear-text)' : 'var(--warn-text)')};border:1px solid rgba(255,255,255,0.15);font-size:0.71rem;" title="Futures Open Interest 4-Quadrant Buildup">${escapeHtml(s.oi_badge)}</span>`
          : '';

        const optLiquidityBadge = s.opt_liquidity_badge
          ? `<span class="badge" style="background:${s.opt_liquidity_ok !== false ? 'rgba(16,185,129,0.16)' : 'rgba(245,158,11,0.18)'};color:${s.opt_liquidity_ok !== false ? 'var(--bull-text)' : 'var(--warn-text)'};border:1px solid ${s.opt_liquidity_ok !== false ? 'rgba(16,185,129,0.35)' : 'rgba(245,158,11,0.4)'};font-size:0.71rem;" title="ATM Option OI & Bid-Ask Spread Guard (Dhan Live)">${escapeHtml(s.opt_liquidity_badge)}</span>`
          : '';
        const revConfBadge = s.is_confirmed_reversal
          ? `<span class="badge" style="background:rgba(16,185,129,0.2);color:var(--bull-text);border:1px solid rgba(16,185,129,0.45);font-size:0.71rem;font-weight:700;" title="4-Point Reversal Confirmation: Color + Body >= 70% + VWAP + RVOL >= 1.0x">🔄 Confirmed (${escapeHtml(s.reversal_metrics || '')})</span>`
          : '';
        const maxAccBadge = (s.is_max_acc_reversal || s.is_max_acc_breakout)
          ? `<span class="badge" style="background:linear-gradient(135deg,rgba(245,158,11,0.28),rgba(16,185,129,0.28));color:var(--warn-text);border:1px solid rgba(245,158,11,0.7);font-size:0.71rem;font-weight:700;" title="Max Accuracy Sniper Tier">🏆 MAX ACC</span>`
          : '';
        const boConfBadge = s.is_confirmed_breakout
          ? `<span class="badge" style="background:rgba(56,189,248,0.18);color:var(--info-text);border:1px solid rgba(56,189,248,0.45);font-size:0.71rem;font-weight:700;" title="Confirmed Breakout: Color + VWAP + Daily EMA20 + (Body>=55% & RVOL>=1.0x or AI>=70)">🚀 Confirmed BO (${escapeHtml(s.breakout_metrics || '')})</span>`
          : '';

        tr.innerHTML = `
          <td data-value="${s.epoch_ts || 0}">
            <span class="time-pill">${escapeHtml(s.trigger_time)}</span>
            ${s.seen_time ? `<div class="muted" style="font-size:0.68rem;margin-top:2px;">Seen: ${escapeHtml(s.seen_time)}</div>` : ''}
          </td>
          <td data-value="${escapeHtml(s.symbol)}">
            <div style="display:flex;align-items:center;gap:0.35rem;flex-wrap:wrap;"><strong>${escapeHtml(s.symbol)}</strong> <span class="sector-pill">${escapeHtml(s.sector || 'F&O')}</span> <span class="badge ${dirCls}">${escapeHtml(s.direction)}</span></div>
          </td>
          <td data-value="${s.level_price}">
            <div><span class="badge ${lvlCls}">${escapeHtml(s.level_type)}</span></div>
            <div class="muted" style="font-size:0.72rem;margin-top:0.2rem;">Level: ₹${Number(s.level_price).toLocaleString('en-IN', {minimumFractionDigits: 2})}</div>
          </td>
          <td data-value="${escapeHtml(s.setup_name)}">
            <div style="display:flex;align-items:center;gap:0.35rem;flex-wrap:wrap;">
              <span class="badge ${setupCls}">${escapeHtml(s.setup_name)}</span>
              <span class="badge ${aiCls}" title="${escapeHtml(aiTooltip)}" style="cursor:help;">🤖 AI ${aiScore}% [${escapeHtml(aiGrade)}]</span>
              ${locBadge}
              ${archBadge}
              ${oiBadge}
              ${optLiquidityBadge}
              ${revConfBadge}
              ${boConfBadge}
              ${maxAccBadge}
            </div>
            ${(s.entry_candle_pattern || s.candle_pattern) ? `<div style="font-size:0.75rem;font-weight:600;color:var(--warn-text);margin-top:0.25rem;">🕯️ ${escapeHtml(s.entry_candle_pattern || s.candle_pattern)}${s.reversal_metrics && !s.is_confirmed_reversal ? ` <span class="muted">(${escapeHtml(s.reversal_metrics)})</span>` : ''}</div>` : ''}
            <div class="muted" style="font-size:0.72rem;margin-top:0.15rem;">${escapeHtml(s.notes || '')}</div>
          </td>
          <td data-value="${s.entry_price}">
            <div>Entry: <strong>₹${Number(s.entry_price).toLocaleString('en-IN', {minimumFractionDigits: 2})}</strong></div>
            <div class="muted" style="font-size:0.72rem;color:#ef4444;">SL: ₹${Number(s.stop_loss).toLocaleString('en-IN', {minimumFractionDigits: 2})} (Risk: ${s.risk_pts} pts)</div>
          </td>
          <td data-value="${s.target_price}">
            <div style="color:#10b981;font-weight:700;">₹${Number(s.target_price).toLocaleString('en-IN', {minimumFractionDigits: 2})}</div>
            <div class="muted" style="font-size:0.72rem;">Reward: +${s.reward_pts} pts</div>
          </td>
          <td data-value="${s.current_pnl ?? 0}">
            <div><span class="badge ${s.outcome_badge || 'badge-retest'}">${escapeHtml(s.outcome_label || s.outcome || 'Active')}</span></div>
            ${s.outcome_time ? `<div class="muted" style="font-size:0.72rem;margin-top:0.2rem;">Hit: ${escapeHtml(s.outcome_time)}</div>` : ''}
          </td>
          <td data-value="${s.risk_pts > 0 ? (s.reward_pts / s.risk_pts) : 0}">
            <div style="font-weight:700;color:var(--info-text);">${escapeHtml(s.rr_ratio)}</div>
            <div class="muted" style="font-size:0.72rem;font-weight:600;color:#94a3b8;">${escapeHtml(s.volume_signature || `RVOL ${s.rvol}x`)}</div>
          </td>
          <td>
            <div class="row-actions">
              <button type="button" class="btn btn-ghost btn-sm btn-liq-oc" title="Inspect Option Chain and Strike Squeeze">Options</button>
              <button type="button" class="btn btn-primary btn-sm btn-liq-chart" title="View 15m Chart">Chart</button>
            </div>
          </td>
        `;

        tr.querySelector('.btn-liq-oc').addEventListener('click', () => {
          openOptionChainModal(s.symbol);
        });
        tr.querySelector('.btn-liq-chart').addEventListener('click', () => {
          const matchSetup = state.setups.find((st) => st.symbol === s.symbol);
          openChartModal(s.symbol, '15m', matchSetup);
        });
        tbody.appendChild(tr);
      }
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="9" class="muted error">Failed to load liquidity radar: ${escapeHtml(err.message)}</td></tr>`;
    }
  }

  /* ------------------ 360° Dedicated AI Confluence Radar ------------------ */
  const _hasSetupMatch = (s, keywords) => {
    const stackText = [s.setup_name || '', ...(s.setup_stack || [])].join(' ').toLowerCase();
    return keywords.some((kw) => stackText.includes(kw));
  };

  async function loadAiConfluenceRadar(explicitDate = null, forceRefresh = false) {
    const dateSelEl = document.getElementById('ai-date-select');
    const gradeFilterEl = document.getElementById('ai-grade-filter');
    const selectedDate = explicitDate !== null ? explicitDate : (state.userSelectedAiDate || '');
    const selectedGrade = gradeFilterEl?.value || 'ALL';
    const tbody = document.getElementById('ai-tbody');
    if (!tbody) return;

    try {
      const cacheKey = selectedDate || '__DEFAULT__';
      state.aiCache = state.aiCache || {};
      const cached = state.aiCache[cacheKey];
      let data;
      if (!forceRefresh && cached) {
        data = cached.data;
        // Stale-while-revalidate: render instantly from cache; refresh silently in background if >= 60s old
        if (Date.now() - cached.ts >= 12000 && !state._aiRefreshing?.[cacheKey]) {
          state._aiRefreshing = state._aiRefreshing || {};
          state._aiRefreshing[cacheKey] = true;
          const bgUrl = selectedDate
            ? `/api/ai/setups?trade_date=${encodeURIComponent(selectedDate)}`
            : '/api/ai/setups';
          api(bgUrl)
            .then((fresh) => {
              state.aiCache[cacheKey] = { ts: Date.now(), data: fresh };
              loadAiConfluenceRadar(selectedDate, false);
            })
            .catch(() => {})
            .finally(() => { state._aiRefreshing[cacheKey] = false; });
        }
      } else {
        const url = selectedDate
          ? `/api/ai/setups?trade_date=${encodeURIComponent(selectedDate)}`
          : '/api/ai/setups';
        data = await api(url);
        state.aiCache[cacheKey] = { ts: Date.now(), data };
      }
      let allSetups = data.setups || [];
      const avail = data.available_dates || [];
      const todayStr = data.today_date || '';
      const activeDate = data.trade_date || avail[0] || todayStr;

      // Dynamically populate date dropdown
      if (dateSelEl && avail.length > 0) {
        const targetToSelect = state.userSelectedAiDate && avail.includes(state.userSelectedAiDate)
          ? state.userSelectedAiDate
          : activeDate;

        if (dateSelEl.options.length !== avail.length || (avail[0] && !dateSelEl.options[0]?.text.includes(avail[0]))) {
          dateSelEl.innerHTML = avail
            .map((d, idx) => {
              let label;
              if (d === todayStr) {
                label = `Today (${d}) - LIVE 🟢`;
              } else if (idx === 1 && avail[0] === todayStr) {
                label = `Yesterday (${d})`;
              } else {
                label = `Historical (${d})`;
              }
              const isSel = (d === targetToSelect) ? 'selected' : '';
              return `<option value="${d}" ${isSel}>${label}</option>`;
            })
            .join('');
        }
        dateSelEl.value = targetToSelect;
      }

      // Exclude WATCH_ONLY / LOW_CONVICTION_SUPPRESS from UI (always show formed Lowest-Vol Pullback setups with their AI score)
      allSetups = allSetups.filter((s) => Boolean(s.is_lvp) || (s.ai_verdict !== 'WATCH_ONLY' && s.ai_verdict !== 'LOW_CONVICTION_SUPPRESS'));

      // Compute AI KPI summary metrics across all setups
      const aPlusSetups = allSetups.filter((s) => (s.ai_score || 0) >= 75);
      const aSetups = allSetups.filter((s) => (s.ai_score || 0) >= 60 && (s.ai_score || 0) < 75);
      const shortCount = allSetups.filter((s) => s.direction?.includes('SHORT')).length;
      const longCount = allSetups.filter((s) => s.direction?.includes('LONG')).length;

      const kpiAPlus = document.getElementById('ai-kpi-a-plus');
      if (kpiAPlus) kpiAPlus.textContent = aPlusSetups.length;
      const kpiA = document.getElementById('ai-kpi-a');
      if (kpiA) kpiA.textContent = aSetups.length;
      const tabAiCount = document.getElementById('tab-ai-count');
      if (tabAiCount) tabAiCount.textContent = allSetups.length;
      const tabOptEl = document.getElementById('tab-opt-sniper-count');
      if (tabOptEl) tabOptEl.textContent = allSetups.filter((s) => Boolean(s.is_option_buyer_sniper)).length;
      const tabLvpEl = document.getElementById('tab-lvp-count');
      if (tabLvpEl) tabLvpEl.textContent = allSetups.filter((s) => Boolean(s.is_lvp) || _hasSetupMatch(s, ['lowest-vol pullback'])).length;

      const regimeEl = document.getElementById('ai-regime-text');
      const breadthEl = document.getElementById('ai-kpi-breadth');
      if (regimeEl) {
        if (shortCount >= longCount * 2 && shortCount >= 10) {
          regimeEl.textContent = 'INSTITUTIONAL LIQUIDATION 📉';
          regimeEl.style.color = '#ef4444';
        } else if (longCount >= shortCount * 2 && longCount >= 10) {
          regimeEl.textContent = 'BULLISH SHORT SQUEEZE 🚀';
          regimeEl.style.color = '#10b981';
        } else {
          regimeEl.textContent = 'SELECTIVE ROTATION 🎯';
          regimeEl.style.color = 'var(--info-text)';
        }
      }
      if (breadthEl) {
        breadthEl.textContent = `${shortCount} Shorts / ${longCount} Longs`;
      }

      // Filter setups based on selected AI conviction grade
      let displaySetups = [...allSetups];
      if (selectedGrade === 'BEST_OF_DAY') {
        displaySetups = displaySetups.filter((s) => Boolean(s.is_best_of_day));
      } else if (selectedGrade === 'OPTION_BUYER_SNIPER') {
        displaySetups = displaySetups.filter((s) => Boolean(s.is_option_buyer_sniper));
      } else if (selectedGrade === 'LVP') {
        displaySetups = displaySetups.filter((s) => Boolean(s.is_lvp) || _hasSetupMatch(s, ['lowest-vol pullback']));
      } else if (selectedGrade === 'GRADE_A_PLUS') {
        displaySetups = displaySetups.filter((s) => (s.ai_score || 0) >= 75);
      } else if (selectedGrade === 'GRADE_A') {
        displaySetups = displaySetups.filter((s) => (s.ai_score || 0) >= 60);
      }
      // Sort all tabs by latest trigger time on top, then ML prob / AI score
      displaySetups.sort((a, b) => ((b.epoch_ts || 0) - (a.epoch_ts || 0)) || ((b.ml_prob || 0) - (a.ml_prob || 0)) || ((b.ai_score || 0) - (a.ai_score || 0)));

      const countBadge = document.getElementById('ai-count-badge');
      if (countBadge) countBadge.textContent = `${displaySetups.length} setups`;

      if (!displaySetups.length) {
        let msg;
        if (selectedGrade === 'BEST_OF_DAY') {
          msg = `🏆 No <strong>Best of the Day (Early)</strong> setups (AI ≥ 75% + Leading/Lagging Sector + Stair ≥ 0.85 + R-Factor ≥ 2.0) currently active in session ${escapeHtml(data.trade_date || selectedDate)}.<br><span style="font-size:0.84rem;color:var(--info-text);margin-top:0.4rem;display:inline-block;">💡 Switch filter above to <strong>"Grade A+ Only"</strong> or <strong>"All Setups"</strong> to view all ${allSetups.length} setups.</span>`;
        } else if (selectedGrade === 'OPTION_BUYER_SNIPER') {
          msg = `🎯 No <strong>Option Buyer Sniper</strong> setups (Pure ML ≥ 65% + 2x/3x Stacked or Lowest-Vol Pullback ≥ 60%) currently active in session ${escapeHtml(data.trade_date || selectedDate)}.<br><span style="font-size:0.84rem;color:var(--info-text);margin-top:0.4rem;display:inline-block;">💡 Switch filter above to <strong>"All Setups"</strong> to view all ${allSetups.length} setups.</span>`;
        } else if (selectedGrade === 'GRADE_A_PLUS') {
          msg = `⚠️ No Grade A+ setups (≥75%) currently active in session ${escapeHtml(data.trade_date || selectedDate)}.<br><span style="font-size:0.84rem;color:var(--info-text);margin-top:0.4rem;display:inline-block;">💡 Found ${aSetups.length} Grade A setups (60%-74%) and ${allSetups.length} total setups. Switch filter above to <strong>"Grade A &amp; Above"</strong> or <strong>"All Setups"</strong> to view.</span>`;
        } else if (selectedGrade === 'GRADE_A') {
          msg = `⚠️ No Grade A setups (≥60%) currently active.<br><span style="font-size:0.84rem;color:var(--info-text);margin-top:0.4rem;display:inline-block;">💡 Switch filter above to <strong>"All Setups"</strong> to view all ${allSetups.length} ranked setups.</span>`;
        } else {
          msg = `⚡ Session ${escapeHtml(data.trade_date || selectedDate)} is LIVE. Point-in-time setups will stream in as 5m candles close and liquidity triggers match.`;
        }
        tbody.innerHTML = `<tr><td colspan="9" class="muted" style="text-align:center;padding:2.5rem;line-height:1.6;">${msg}</td></tr>`;
        return;
      }

      tbody.innerHTML = '';
      for (const s of displaySetups) {
        const tr = document.createElement('tr');
        const dirCls = s.direction.includes('LONG') ? 'tag-long' : s.direction.includes('SHORT') ? 'tag-short' : 'tag-neutral';
        const aiScore = Number(s.ai_score ?? 50).toFixed(0);
        const aiGrade = s.ai_grade || 'C';
        const aiCls = getAiBadgeClass(aiGrade);
        const isApproaching = s.setup_name.includes('Approaching');
        const setupCls = isApproaching ? 'badge-approaching' : (s.setup_name.includes('Sweep') ? 'badge-breakout' : 'badge-retest');

        const locState = s.t1_location_state || '';
        const locBadge = locState === 'AIR_POCKET_VACUUM'
          ? `<span class="badge" style="background:rgba(16,185,129,0.18);color:var(--bull-text);border:1px solid rgba(16,185,129,0.35);font-size:0.71rem;" title="${escapeHtml(s.t1_location_summary || 'Air Pocket')}">🚀 Air Pocket (${s.air_pocket_headroom_pct || 0}%)</span>`
          : (locState === 'GATE_S&R_TEST'
            ? `<span class="badge" style="background:rgba(239,68,68,0.18);color:var(--bear-text);border:1px solid rgba(239,68,68,0.35);font-size:0.71rem;" title="${escapeHtml(s.t1_location_summary || 'At-The-Gate S&R')}">🎯 S&amp;R Gate</span>`
            : (locState === 'DAY2_FOLLOW_THROUGH'
              ? `<span class="badge" style="background:rgba(168,85,247,0.18);color:#c084fc;border:1px solid rgba(168,85,247,0.35);font-size:0.71rem;" title="${escapeHtml(s.t1_location_summary || 'Day-2 Follow-Through')}">⚡ Day-2 Sprint</span>`
              : ''));

        const arch = s.m5_archetype || '';
        const archBadge = arch === 'OPEN_DRIVE'
          ? `<span class="badge" style="background:rgba(245,158,11,0.18);color:var(--warn-text);border:1px solid rgba(245,158,11,0.35);font-size:0.71rem;">🏎️ Open-Drive</span>`
          : (arch === 'SPRING_ABSORPTION'
            ? `<span class="badge" style="background:rgba(14,165,233,0.18);color:var(--info-text);border:1px solid rgba(14,165,233,0.35);font-size:0.71rem;">🌊 Spring Sweep</span>`
            : (arch === 'VWAP_HOLD_BOUNCE'
              ? `<span class="badge" style="background:rgba(99,102,241,0.18);color:#818cf8;border:1px solid rgba(99,102,241,0.35);font-size:0.71rem;">⚓ VWAP Hold</span>`
              : (arch === 'BREAKOUT_DRY_SHELF'
                ? `<span class="badge" style="background:rgba(234,179,8,0.18);color:var(--warn-text);border:1px solid rgba(234,179,8,0.35);font-size:0.71rem;">📦 Dry Shelf</span>`
                : '')));

        const oiBadge = s.oi_badge && !s.oi_badge.includes('Neutral')
          ? `<span class="badge" style="background:${s.oi_badge.includes('Long Buildup') ? 'rgba(16,185,129,0.18)' : (s.oi_badge.includes('Short Buildup') ? 'rgba(239,68,68,0.18)' : 'rgba(245,158,11,0.18)')};color:${s.oi_badge.includes('Long Buildup') ? 'var(--bull-text)' : (s.oi_badge.includes('Short Buildup') ? 'var(--bear-text)' : 'var(--warn-text)')};border:1px solid rgba(255,255,255,0.15);font-size:0.71rem;" title="Futures Open Interest 4-Quadrant Buildup">${escapeHtml(s.oi_badge)}</span>`
          : '';

        const optLiquidityBadge = s.opt_liquidity_badge
          ? `<span class="badge" style="background:${s.opt_liquidity_ok !== false ? 'rgba(16,185,129,0.16)' : 'rgba(245,158,11,0.18)'};color:${s.opt_liquidity_ok !== false ? 'var(--bull-text)' : 'var(--warn-text)'};border:1px solid ${s.opt_liquidity_ok !== false ? 'rgba(16,185,129,0.35)' : 'rgba(245,158,11,0.4)'};font-size:0.71rem;" title="ATM Option OI & Bid-Ask Spread Guard (Dhan Live)">${escapeHtml(s.opt_liquidity_badge)}</span>`
          : '';
        const revConfBadge = s.is_confirmed_reversal
          ? `<span class="badge" style="background:rgba(16,185,129,0.2);color:var(--bull-text);border:1px solid rgba(16,185,129,0.45);font-size:0.71rem;font-weight:700;" title="4-Point Reversal Confirmation: Color + Body >= 70% + VWAP + RVOL >= 1.0x">🔄 Confirmed (${escapeHtml(s.reversal_metrics || '')})</span>`
          : '';
        const maxAccBadge = (s.is_max_acc_reversal || s.is_max_acc_breakout)
          ? `<span class="badge" style="background:linear-gradient(135deg,rgba(245,158,11,0.28),rgba(16,185,129,0.28));color:var(--warn-text);border:1px solid rgba(245,158,11,0.7);font-size:0.71rem;font-weight:700;" title="Max Accuracy Sniper Tier">🏆 MAX ACC</span>`
          : '';
        const boConfBadge = s.is_confirmed_breakout
          ? `<span class="badge" style="background:rgba(56,189,248,0.18);color:var(--info-text);border:1px solid rgba(56,189,248,0.45);font-size:0.71rem;font-weight:700;" title="Confirmed Breakout: Color + VWAP + Daily EMA20 + (Body>=55% & RVOL>=1.0x or AI>=70)">🚀 Confirmed BO (${escapeHtml(s.breakout_metrics || '')})</span>`
          : '';

        const bestDayBadge = s.is_best_of_day
          ? `<span class="badge" style="background:linear-gradient(135deg,rgba(245,158,11,0.28),rgba(16,185,129,0.25));color:var(--warn-text);border:1px solid rgba(245,158,11,0.65);font-size:0.72rem;font-weight:700;" title="AI ≥ 75% + Leading/Lagging Sector + Staircase ≥ 0.85 + R-Factor ≥ 2.0">🏆 Best of the Day (Early)</span>`
          : '';
        const optSniperBadge = s.is_option_buyer_sniper
          ? `<span class="badge" style="background:linear-gradient(135deg,rgba(16,185,129,0.25),rgba(56,189,248,0.25));color:#6ee7b7;border:1px solid rgba(16,185,129,0.6);font-size:0.71rem;font-weight:700;" title="Option Buyer Sniper: Pure ML ≥ 65% + Stacked (or Lowest-Vol Pullback ≥ 60%)">🎯 OPT SNIPER</span>`
          : '';

        const tfMetaStr = s.sector
          ? `<div class="muted" style="font-size:0.7rem;margin-top:0.15rem;">${escapeHtml(s.sector)} · Stair ${Number(s.staircase || 0).toFixed(2)} · RF ${Number(s.r_factor || 0).toFixed(1)}</div>`
          : '';

        const drivers = s.ai_drivers || [];
        const driversHtml = drivers.length > 0
          ? drivers.map((d) => `<span class="driver-pill" style="display:inline-block;background:rgba(56,189,248,0.12);color:var(--info-text);padding:2px 7px;border-radius:4px;font-size:0.71rem;margin:2px 3px 2px 0;border:1px solid rgba(56,189,248,0.25);">✓ ${escapeHtml(d)}</span>`).join('')
          : '<span class="muted" style="font-size:0.72rem;">Baseline Technicals</span>';

        tr.innerHTML = `
          <td data-value="${s.epoch_ts || 0}">
            <span class="time-pill">${escapeHtml(s.trigger_time)}</span>
            ${s.seen_time ? `<div class="muted" style="font-size:0.68rem;margin-top:2px;">Seen: ${escapeHtml(s.seen_time)}</div>` : ''}
          </td>
          <td data-value="${escapeHtml(s.symbol)}">
            <div style="display:flex;align-items:center;gap:0.35rem;flex-wrap:wrap;">
              <strong style="font-size:0.95rem;">${escapeHtml(s.symbol)}</strong>
              <span class="sector-pill">${escapeHtml(s.sector || 'F&O')}</span>
              <span class="badge ${dirCls}">${escapeHtml(s.direction)}</span>
              ${bestDayBadge}
              ${optSniperBadge}
            </div>
            <div class="muted" style="font-size:0.72rem;margin-top:0.15rem;">₹${Number(s.entry_price || s.level_price).toLocaleString('en-IN', {minimumFractionDigits: 2})}</div>
            ${tfMetaStr}
          </td>
          <td data-value="${s.ai_score || 0}">
            <div style="display:flex;flex-direction:column;gap:3px;">
              <span class="badge ${aiCls}" style="font-size:0.86rem;padding:3px 8px;font-weight:700;">🤖 ${aiScore}% [${escapeHtml(aiGrade)}]</span>
              ${Number(s.ml_prob || 0) > 0 ? `<span style="font-size:0.68rem;font-weight:700;color:var(--info-text);">Pure ML: ${Number(s.ml_prob).toFixed(1)}%</span>` : ''}
              <span style="font-size:0.68rem;font-weight:700;color:${s.ai_verdict === 'WATCH_ONLY' ? 'var(--warn-text)' : (aiGrade === 'A+' ? '#10b981' : (aiGrade === 'A' ? 'var(--info-text)' : 'var(--warn-text)'))};">${escapeHtml(s.ai_verdict || 'NEUTRAL')}</span>
            </div>
          </td>
          <td data-value="${escapeHtml(s.setup_name)}">
            <div style="display:flex;align-items:center;gap:0.3rem;flex-wrap:wrap;">
              <span class="badge ${setupCls}">${escapeHtml(s.setup_name)}</span>
              ${locBadge}
              ${archBadge}
              ${oiBadge}
              ${optLiquidityBadge}
            </div>
            ${s.candle_pattern ? `<div style="font-size:0.74rem;font-weight:600;color:var(--warn-text);margin-top:0.25rem;">🕯️ ${escapeHtml(s.candle_pattern)}</div>` : ''}
          </td>
          <td>
            <div style="max-width:320px;line-height:1.4;">${driversHtml}</div>
          </td>
          <td data-value="${s.entry_price}">
            <div>Entry: <strong>₹${Number(s.entry_price).toLocaleString('en-IN', {minimumFractionDigits: 2})}</strong></div>
            <div class="muted" style="font-size:0.72rem;color:#ef4444;">SL: ₹${Number(s.stop_loss).toLocaleString('en-IN', {minimumFractionDigits: 2})} (${s.risk_pts} pts)</div>
          </td>
          <td data-value="${s.target_price}">
            <div style="color:#10b981;font-weight:700;">₹${Number(s.target_price).toLocaleString('en-IN', {minimumFractionDigits: 2})}</div>
            <div class="muted" style="font-size:0.72rem;">Reward: +${s.reward_pts} pts</div>
          </td>
          <td data-value="${s.risk_pts > 0 ? (s.reward_pts / s.risk_pts) : 0}">
            <div><span class="badge ${s.outcome_badge || 'badge-retest'}">${escapeHtml(s.outcome_label || s.outcome || 'Active')}</span></div>
            <div style="font-weight:700;color:var(--info-text);font-size:0.76rem;margin-top:0.15rem;">RR ${escapeHtml(s.rr_ratio)}</div>
          </td>
          <td>
            <div class="row-actions">
              <button type="button" class="btn btn-ghost btn-sm btn-ai-oc" title="Inspect Option Chain and Strike Squeeze">Options</button>
              <button type="button" class="btn btn-primary btn-sm btn-ai-chart" title="View 15m Chart">Chart</button>
            </div>
          </td>
        `;

        tr.querySelector('.btn-ai-oc').addEventListener('click', () => {
          openOptionChainModal(s.symbol);
        });
        tr.querySelector('.btn-ai-chart').addEventListener('click', () => {
          const matchSetup = (state.setups && state.setups.find((st) => st.symbol === s.symbol)) || s;
          openChartModal(s.symbol, '15m', matchSetup);
        });
        tbody.appendChild(tr);
      }
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="9" class="muted error">Failed to load AI Confluence radar: ${escapeHtml(err.message)}</td></tr>`;
    }
  }

  /* ------------------ TradeFinder R-Factor & OrderBlock.com Tabs ------------------ */
  function _populateSessionSelect(selEl, avail, todayStr, activeDate, userSel) {
    if (!selEl || !avail || !avail.length) return;
    const targetToSelect = userSel && avail.includes(userSel) ? userSel : activeDate;
    if (selEl.options.length !== avail.length || (avail[0] && !selEl.options[0]?.text.includes(avail[0]))) {
      selEl.innerHTML = avail
        .map((d, idx) => {
          const label = d === todayStr ? `Today (${d}) - LIVE 🟢` : (idx === 1 && avail[0] === todayStr ? `Yesterday (${d})` : `Historical (${d})`);
          return `<option value="${d}" ${d === targetToSelect ? 'selected' : ''}>${label}</option>`;
        })
        .join('');
    }
    selEl.value = targetToSelect;
  }

  async function loadTradeFinderRadar(explicitDate = null) {
    const dateSelEl = document.getElementById('tf-date-select');
    const selectedDate = explicitDate !== null ? explicitDate : (state.userSelectedTfDate || '');
    if (!dateSelEl) return;
    try {
      const url = selectedDate ? `/api/tradefinder/radar?trade_date=${encodeURIComponent(selectedDate)}` : '/api/tradefinder/radar';
      state.liqCache = state.liqCache || {};
      const cachedLiq = state.liqCache[url];
      let data = cachedLiq ? cachedLiq.data : null;
      if (!data) {
        data = await api(url);
        state.liqCache[url] = { ts: Date.now(), data };
      } else if (Date.now() - cachedLiq.ts > 12000) {
        api(url).then((fresh) => {
          state.liqCache[url] = { ts: Date.now(), data: fresh };
        }).catch(() => {});
      }
      const all = data.setups || [];
      _populateSessionSelect(dateSelEl, data.available_dates || [], data.today_date || '', data.trade_date || '', state.userSelectedTfDate);

      const sum = data.summary || {};
      const tabCnt = document.getElementById('tab-tf-count');
      if (tabCnt) tabCnt.textContent = all.length;
      const badge = document.getElementById('tf-count-badge');
      if (badge) badge.textContent = `${all.length} / 10`;

      const sentPct = Number(sum.sentiment_pct ?? 50);
      const deg = ((sentPct - 50) / 50) * 85;
      const needle = document.getElementById('tf-dial-needle');
      if (needle) needle.style.transform = `translateX(-50%) rotate(${deg.toFixed(1)}deg)`;
      const pcrNeedle = document.getElementById('tf-pcr-needle');
      if (pcrNeedle) pcrNeedle.style.transform = `translateX(-50%) rotate(${deg.toFixed(1)}deg)`;

      const dialLbl = document.getElementById('tf-dial-label');
      if (dialLbl) {
        const tag = sentPct >= 65 ? 'STRONG BUY' : (sentPct >= 55 ? 'BUY' : (sentPct <= 35 ? 'STRONG SELL' : (sentPct <= 45 ? 'SELL' : 'NEUTRAL')));
        dialLbl.textContent = `${tag} (${sentPct.toFixed(0)}%)`;
        dialLbl.style.color = sentPct >= 55 ? 'var(--info-text)' : (sentPct <= 45 ? 'var(--bear-text)' : '#94a3b8');
      }

      const kpiPulse = document.getElementById('tf-kpi-pulse');
      if (kpiPulse) kpiPulse.textContent = `${sum.bullish_count || 0} Bull / ${sum.bearish_count || 0} Bear`;
      const kpiTop = document.getElementById('tf-kpi-top');
      if (kpiTop) kpiTop.textContent = sum.top_symbol && sum.top_symbol !== '—' ? `${sum.top_symbol} (${sum.top_rfactor})` : '—';
      const kpiSec = document.getElementById('tf-kpi-sector');
      if (kpiSec) {
        const secName = sum.leading_sector || '—';
        const topSecObj = (data.sector_scope || []).find((x) => x.sector === secName);
        const isBullSec = sum.leading_sector_dir
          ? sum.leading_sector_dir === 'BULLISH'
          : (topSecObj ? Number(topSecObj.r_factor || 0) >= 0 : true);
        kpiSec.textContent = secName !== '—' ? `${secName} ${isBullSec ? '▲' : '▼'}` : '—';
        kpiSec.style.color = secName === '—' ? 'var(--info-text)' : (isBullSec ? '#10b981' : '#ef4444');
      }
      const kpiAvg = document.getElementById('tf-kpi-avg');
      if (kpiAvg) kpiAvg.textContent = Number(sum.avg_rfactor || 0).toFixed(2);
      const kpiSc = document.getElementById('tf-kpi-scanned');
      if (kpiSc) kpiSc.textContent = sum.total_scanned || 0;

      state.tfLastData = data;
      _renderTfFusionScanner(data);
    } catch (err) {
      toast(err.message);
    }
  }

  function _fmtVol(v) {
    const n = Number(v || 0);
    if (n >= 1e5) return `${(n / 1e5).toFixed(2)} L`;
    if (n >= 1e3) return `${(n / 1e3).toFixed(2)} K`;
    return String(Math.round(n));
  }

  function _renderTfFusionScanner(data) {
    const nif = data.nifty_signal || {};
    const banner = document.getElementById('tf-nifty-banner');
    if (banner) {
      const isBull = (nif.direction || 'NEUTRAL') === 'Bullish';
      const bullPct = Number(nif.bull_pct || 50).toFixed(1);
      const bearPct = Number(nif.bear_pct || 50).toFixed(1);
      const domBear = Number(bearPct) > Number(bullPct);
      banner.innerHTML = `
        <div class="tf-nifty-badge ${isBull ? 'bull' : 'bear'}">
          <div>NIFTY 50 SIGNAL</div>
          <div style="font-size:0.95rem;margin-top:2px;">${escapeHtml(nif.direction || 'NEUTRAL')}</div>
        </div>
        <div>
          <div style="display:flex;align-items:baseline;gap:0.6rem;flex-wrap:wrap;">
            <strong>NIFTY 50</strong>
            <span style="font-weight:800;font-size:1rem;">${Number(nif.ltp || 0).toFixed(2)}</span>
            <span style="font-weight:700;color:${Number(nif.change_pct || 0) >= 0 ? 'var(--bull-text)' : 'var(--bear-text)'};">(${Number(nif.change_pct || 0) >= 0 ? '+' : ''}${Number(nif.change_pct || 0).toFixed(2)}%)</span>
            <span class="muted" style="font-size:0.72rem;">${escapeHtml(nif.time || data.trade_date || '')}</span>
          </div>
          <div class="tf-ad-pills">
            <span style="color:var(--bull-text);">▲ ${nif.advances || 0} Advances</span>
            <span style="color:var(--bear-text);">▼ ${nif.declines || 0} Declines</span>
            <span class="muted">— ${nif.unchanged || 0} Unchanged</span>
          </div>
        </div>
        <div style="display:flex;align-items:center;gap:0.75rem;">
          <div style="text-align:center;padding:0.4rem 0.7rem;border-radius:999px;border:3px solid ${domBear ? 'var(--bear)' : 'var(--bull)'};font-weight:800;font-size:0.78rem;">
            <div>${domBear ? bearPct : bullPct}%</div>
            <div style="font-size:0.62rem;color:${domBear ? 'var(--bear-text)' : 'var(--bull-text)'};">${domBear ? 'BEARISH' : 'BULLISH'}</div>
          </div>
          <div style="font-size:0.72rem;line-height:1.5;">
            <div style="color:var(--bull-text);font-weight:700;">● Bullish: ${bullPct}%</div>
            <div style="color:var(--bear-text);font-weight:700;">● Bearish: ${bearPct}%</div>
          </div>
        </div>
      `;
    }

    const activeFilter = state.tfCardFilter || 'ALL';
    const filterFn = (c) => {
      if (activeFilter === 'IN_RANGE') return c.range_status === 'IN RANGE';
      if (activeFilter === 'BREAKOUT') return c.range_status === 'BREAKOUT';
      if (activeFilter === 'PAUSE') return Boolean(c.has_pause);
      if (activeFilter === 'OI_SPURT') return Math.abs(Number(c.oi_spurt_pct || 0)) > 0;
      if (activeFilter === 'TF_CONFIRMED') return Boolean(c.tf_confirmed);
      return true;
    };

    const gainers = (data.top_gainers || []).filter(filterFn);
    const losers = (data.top_losers || []).filter(filterFn);

    const gCnt = document.getElementById('tf-gainers-count');
    if (gCnt) gCnt.textContent = gainers.length;
    const lCnt = document.getElementById('tf-losers-count');
    if (lCnt) lCnt.textContent = losers.length;

    const renderCard = (c, isGainer) => {
      const rankDelta = c.is_new
        ? `<span class="tf-pill tf-pill-new">NEW</span>`
        : (c.prev_rank && c.prev_rank !== c.rank
          ? `<span class="tf-pill tf-pill-rank">#${c.prev_rank} → #${c.rank} ${c.prev_rank > c.rank ? '▲' : '▼'}</span>`
          : '');
      const pausePill = c.has_pause
        ? `<span class="tf-pill tf-pill-pause">Pause Candle @ ${escapeHtml(c.pause_time)}</span>`
        : `<span class="tf-pill tf-pill-nopause">No Pause (09:15–10:30)</span>`;
      const oiPct = Number(c.oi_spurt_pct || 0);
      const oiChg = Number(c.oi_spurt_chg || 0);
      const oiPill = `<span class="tf-pill tf-pill-oi">OI Spurt: ${oiPct >= 0 && oiPct !== 0 ? '+' : ''}${oiPct}% (${oiChg})</span>`;
      const secPill = `<span class="tf-pill ${c.sector_bull ? 'tf-pill-sec-bull' : 'tf-pill-sec-bear'}">${escapeHtml(c.sector_badge || c.sector)}</span>`;
      const tfPill = c.tf_confirmed
        ? `<span class="tf-pill tf-pill-tf">⚡ TF ${escapeHtml(c.tf_signal || 'CONF')} · R ${c.r_factor}</span>`
        : `<span class="tf-pill tf-pill-nopause">R-Fac ${c.r_factor} · RVOL ${c.rvol}x</span>`;

      const chgCol = isGainer ? 'var(--bull-text)' : 'var(--bear-text)';
      const intraCol = Number(c.intraday_pct || 0) >= 0 ? 'var(--bull-text)' : 'var(--bear-text)';
      const rngCls = c.range_status === 'BREAKOUT' ? 'breakout' : 'in-range';
      const vbCol = c.volume_bias === 'Bullish' ? 'var(--bull-text)' : (c.volume_bias === 'Bearish' ? 'var(--bear-text)' : 'var(--muted)');

      return `
        <div class="tf-stock-card ${c.tf_confirmed ? 'tf-confirmed' : ''}">
          <div class="tf-card-top">
            <div class="tf-card-title">
              <span class="tf-rank-num">#${c.rank}</span>
              <span class="tf-sym-name">${escapeHtml(c.symbol)}</span>
              ${rankDelta}
            </div>
            <div style="text-align:right;">
              <div style="font-weight:800;font-size:0.9rem;color:${chgCol};">${c.change_pct >= 0 ? '+' : ''}${Number(c.change_pct).toFixed(2)}%</div>
              <div style="font-size:0.68rem;font-weight:700;color:${intraCol};">${c.intraday_pct >= 0 ? '▲' : '▼'} ${Number(c.intraday_pct).toFixed(2)}%</div>
            </div>
          </div>
          <div style="display:flex;flex-wrap:wrap;gap:0.35rem;">
            ${pausePill}
            ${oiPill}
            ${secPill}
            ${tfPill}
          </div>
          <div class="tf-metrics-grid">
            <div><div class="tf-metric-lbl">LTP</div><div class="tf-metric-val">${Number(c.ltp).toFixed(2)}</div></div>
            <div><div class="tf-metric-lbl">OPEN</div><div class="tf-metric-val">${Number(c.open).toFixed(2)}</div></div>
            <div><div class="tf-metric-lbl">HIGH / LOW</div><div class="tf-metric-val">${Number(c.high).toFixed(2)} / ${Number(c.low).toFixed(2)}</div></div>
            <div><div class="tf-metric-lbl">PREV CLOSE</div><div class="tf-metric-val">${Number(c.prev_close).toFixed(2)}</div></div>
            <div><div class="tf-metric-lbl">VOLUME</div><div class="tf-metric-val">${_fmtVol(c.volume)}</div></div>
            <div><div class="tf-metric-lbl">TURNOVER</div><div class="tf-metric-val">${Number(c.turnover_cr).toFixed(2)} Cr</div></div>
          </div>
          <div class="tf-range-box">
            <div class="tf-range-head">
              <span>Range Consolidation</span>
              <span class="tf-range-badge ${rngCls}">${escapeHtml(c.range_status)}</span>
            </div>
            <div class="tf-range-row"><span>Duration</span><strong>${c.duration_days} days</strong></div>
            <div class="tf-range-row"><span>Range</span><strong>${c.range_low} - ${c.range_high}</strong></div>
            <div class="tf-range-row"><span>Range %</span><strong>${Number(c.range_pct).toFixed(2)}%</strong></div>
            <div class="tf-range-row"><span>Period</span><strong>${escapeHtml(c.period)}</strong></div>
            <div class="tf-range-row"><span>Volume Bias</span><strong style="color:${vbCol};">${escapeHtml(c.volume_bias)}</strong></div>
          </div>
          <div style="display:flex;justify-content:flex-end;">
            <button type="button" class="btn btn-sm btn-ghost tf-open-chart-btn" data-sym="${escapeHtml(c.symbol)}">📈 Open Chart</button>
          </div>
        </div>
      `;
    };

    const gGrid = document.getElementById('tf-gainers-grid');
    if (gGrid) {
      gGrid.innerHTML = gainers.length
        ? gainers.map((c) => renderCard(c, true)).join('')
        : '<div class="muted">No matching gainers for this filter.</div>';
    }
    const lGrid = document.getElementById('tf-losers-grid');
    if (lGrid) {
      lGrid.innerHTML = losers.length
        ? losers.map((c) => renderCard(c, false)).join('')
        : '<div class="muted">No matching losers for this filter.</div>';
    }

    document.querySelectorAll('.tf-open-chart-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const sym = btn.getAttribute('data-sym');
        if (sym) openChart(sym, '5m');
      });
    });
  }

  function _buildSparklineSvg(pts, isBull) {
    if (!pts || pts.length < 2) return '';
    const w = 88, h = 28, pad = 2;
    const mn = Math.min(...pts), mx = Math.max(...pts);
    const rng = Math.max(0.01, mx - mn);
    const coords = pts.map((v, i) => {
      const x = pad + (i / (pts.length - 1)) * (w - 2 * pad);
      const y = h - pad - ((v - mn) / rng) * (h - 2 * pad);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
    const stroke = isBull ? '#10b981' : '#ef4444';
    const fill = isBull ? 'rgba(16,185,129,0.18)' : 'rgba(239,68,68,0.18)';
    const areaPts = `${pad},${h - pad} ${coords.join(' ')} ${w - pad},${h - pad}`;
    return `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}"><polygon points="${areaPts}" fill="${fill}"/><polyline points="${coords.join(' ')}" fill="none" stroke="${stroke}" stroke-width="1.6"/></svg>`;
  }

  function _buildObChartSvg(s) {
    const bars = s.candles_5m || [];
    if (!bars.length) return '<div class="muted" style="text-align:center;padding:1.5rem 0;font-size:0.74rem;">No 5m candles available</div>';
    const w = 420, h = 165, padL = 8, padR = 54, padT = 10, padB = 10;
    const allPrices = [
      ...bars.flatMap((b) => [b.h, b.l, b.w]),
      Number(s.ob_low), Number(s.ob_high), Number(s.z_entry),
      Number(s.sl_invalidation), Number(s.tp1), Number(s.tp2),
    ].filter((x) => Number.isFinite(x) && x > 0);
    const mn = Math.min(...allPrices), mx = Math.max(...allPrices);
    const rng = Math.max(0.1, mx - mn);
    const yFn = (p) => padT + ((mx - p) / rng) * (h - padT - padB);
    const plotW = w - padL - padR;
    const stepX = plotW / Math.max(1, bars.length);
    const cw = Math.max(2.5, Math.min(7, stepX * 0.65));
    const isBull = s.direction === 'LONG';

    const obY1 = yFn(s.ob_high), obY2 = yFn(s.ob_low);
    const obFill = isBull ? 'rgba(16,185,129,0.20)' : 'rgba(239,68,68,0.20)';
    const obStroke = isBull ? 'rgba(16,185,129,0.65)' : 'rgba(239,68,68,0.65)';
    const vwapPts = bars.map((b, i) => `${(padL + (i + 0.5) * stepX).toFixed(1)},${yFn(b.w).toFixed(1)}`).join(' ');

    const lvlLine = (px, lbl, col) => {
      const y = yFn(px);
      return `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${w - padR}" y2="${y.toFixed(1)}" stroke="${col}" stroke-width="1" stroke-dasharray="3,2"/><text x="${w - padR + 3}" y="${(y + 3).toFixed(1)}" fill="${col}" font-size="8.5" font-weight="700">${lbl} ${Number(px).toFixed(1)}</text>`;
    };

    const candlesSvg = bars.map((b, i) => {
      const cx = padL + (i + 0.5) * stepX;
      const col = b.c >= b.o ? '#10b981' : '#ef4444';
      const yo = yFn(b.o), yc = yFn(b.c), yh = yFn(b.h), yl = yFn(b.l);
      const top = Math.min(yo, yc), bh = Math.max(1.5, Math.abs(yc - yo));
      return `<line x1="${cx.toFixed(1)}" y1="${yh.toFixed(1)}" x2="${cx.toFixed(1)}" y2="${yl.toFixed(1)}" stroke="${col}" stroke-width="1"/><rect x="${(cx - cw / 2).toFixed(1)}" y="${top.toFixed(1)}" width="${cw.toFixed(1)}" height="${bh.toFixed(1)}" fill="${col}"/>`;
    }).join('');

    return `
      <svg viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;display:block;">
        <rect x="${padL}" y="${Math.min(obY1, obY2).toFixed(1)}" width="${plotW}" height="${Math.max(3, Math.abs(obY2 - obY1)).toFixed(1)}" fill="${obFill}" stroke="${obStroke}" stroke-width="0.8"/>
        ${lvlLine(s.tp2, 'R2', '#10b981')}
        ${lvlLine(s.tp1, 'R1', 'var(--bull-text)')}
        ${lvlLine(s.z_entry, 'Z', 'var(--warn-text)')}
        ${lvlLine(s.sl_invalidation, 'S1', '#ef4444')}
        <polyline points="${vwapPts}" fill="none" stroke="#94a3b8" stroke-width="1.2" stroke-dasharray="4,3"/>
        ${candlesSvg}
      </svg>
    `;
  }

  function _renderObInspector(s) {
    const el = document.getElementById('ob-inspector');
    if (!el || !s) return;
    const isBull = s.direction === 'LONG';
    const vwapDist = Number(s.vwap_dist_pct ?? 0);

    el.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;gap:0.5rem;flex-wrap:wrap;">
        <div>
          <strong style="font-size:1.1rem;">${escapeHtml(s.symbol)}</strong>
          <span class="muted" style="font-size:0.75rem;margin-left:4px;">· ${escapeHtml(s.sector || 'F&O')}</span>
          <span class="badge ${isBull ? 'tag-long' : 'tag-short'}" style="margin-left:4px;">${escapeHtml(s.direction)}</span>
        </div>
        <div style="display:flex;align-items:center;gap:5px;">
          <span class="badge badge-ai-a-plus">CONF ${s.conf || 85}</span>
          <span class="badge badge-retest">p${s.percentile} · #${s.rank}</span>
        </div>
      </div>
      <div style="display:flex;justify-content:space-between;align-items:center;margin-top:0.35rem;font-size:0.76rem;">
        <span><strong>₹${Number(s.cmp || s.z_entry).toLocaleString('en-IN')}</strong> <span style="color:${isBull ? 'var(--bull-text)' : 'var(--bear-text)'};">(${s.move_pct >= 0 ? '+' : ''}${s.move_pct || 0}%)</span></span>
        <span class="badge" style="background:rgba(56,189,248,0.14);color:var(--info-text);font-size:0.68rem;">${escapeHtml(s.buildup || (isBull ? 'LONG BUILD-UP' : 'SHORT BUILD-UP'))} · ${vwapDist >= 0 ? '+' : ''}${vwapDist}% VWAP</span>
      </div>
      <div class="ob-chart-box">${_buildObChartSvg(s)}</div>
      <div class="ob-kv-grid">
        <div class="ob-kv"><span>OB Zone</span><strong>₹${Number(s.ob_low).toLocaleString('en-IN')} – ₹${Number(s.ob_high).toLocaleString('en-IN')}</strong></div>
        <div class="ob-kv"><span>RULE &amp; R:R</span><strong>PICK #${s.rank} · ${escapeHtml(s.rr_ratio)}</strong></div>
        <div class="ob-kv"><span>Z Entry / S1 Stop</span><strong style="color:var(--warn-text);">₹${Number(s.z_entry).toLocaleString('en-IN')}</strong> <span style="color:var(--bear-text);font-size:0.76rem;">/ ₹${Number(s.sl_invalidation).toLocaleString('en-IN')}</span></div>
        <div class="ob-kv"><span>Targets R1 / R2</span><strong style="color:var(--bull-text);">₹${Number(s.tp1).toLocaleString('en-IN')} / ₹${Number(s.tp2).toLocaleString('en-IN')}</strong></div>
      </div>
      <div style="display:flex;justify-content:space-between;align-items:center;margin-top:0.5rem;">
        <span class="badge ${escapeHtml(s.outcome_badge)}">${escapeHtml(s.outcome_label)}</span>
        <div>
          <button type="button" id="ob-insp-oc" class="btn btn-sm" style="margin-right:4px;">Option Chain</button>
          <button type="button" id="ob-insp-ch" class="btn btn-primary btn-sm">Full 5m Chart</button>
        </div>
      </div>
    `;
    el.querySelector('#ob-insp-oc')?.addEventListener('click', () => openOptionChainModal(s.symbol));
    el.querySelector('#ob-insp-ch')?.addEventListener('click', () => openChartModal(s.symbol, '5m', s));
  }

  async function loadOrderBlockRadar(explicitDate = null) {
    const dateSelEl = document.getElementById('ob-date-select');
    const selectedDate = explicitDate !== null ? explicitDate : (state.userSelectedObDate || '');
    const bullList = document.getElementById('ob-bull-list');
    const bearList = document.getElementById('ob-bear-list');
    if (!bullList || !bearList) return;
    try {
      const url = selectedDate ? `/api/orderblock/radar?trade_date=${encodeURIComponent(selectedDate)}` : '/api/orderblock/radar';
      state.liqCache = state.liqCache || {};
      const cachedLiq = state.liqCache[url];
      let data = cachedLiq ? cachedLiq.data : null;
      if (!data) {
        data = await api(url);
        state.liqCache[url] = { ts: Date.now(), data };
      } else if (Date.now() - cachedLiq.ts > 12000) {
        api(url).then((fresh) => {
          state.liqCache[url] = { ts: Date.now(), data: fresh };
        }).catch(() => {});
      }
      const all = data.setups || [];
      const bullTop = data.bullish_top || all.filter((s) => s.direction === 'LONG').slice(0, 5);
      const bearTop = data.bearish_top || all.filter((s) => s.direction === 'SHORT').slice(0, 5);
      _populateSessionSelect(dateSelEl, data.available_dates || [], data.today_date || '', data.trade_date || '', state.userSelectedObDate);

      const sum = data.summary || {};
      const tabCnt = document.getElementById('tab-ob-count');
      if (tabCnt) tabCnt.textContent = all.length;
      const badge = document.getElementById('ob-count-badge');
      if (badge) badge.textContent = `${all.length} / 10`;
      const kpiXray = document.getElementById('ob-kpi-xray');
      if (kpiXray) kpiXray.textContent = `${sum.bullish_count || 0} Bull / ${sum.bearish_count || 0} Bear`;
      const kpiCh = document.getElementById('ob-kpi-choppy');
      if (kpiCh) kpiCh.textContent = sum.choppy_filtered || 0;
      const kpiAct = document.getElementById('ob-kpi-active');
      if (kpiAct) kpiAct.textContent = sum.active_ob_count || 0;

      const bullCntEl = document.getElementById('ob-bull-cnt');
      if (bullCntEl) bullCntEl.textContent = bullTop.length;
      const bearCntEl = document.getElementById('ob-bear-cnt');
      if (bearCntEl) bearCntEl.textContent = bearTop.length;

      const renderPickList = (container, list, isBull) => {
        if (!list.length) {
          container.innerHTML = '<p class="muted" style="text-align:center;padding:1.25rem 0;">No unmitigated 5m OB retests.</p>';
          return;
        }
        container.innerHTML = '';
        list.forEach((s) => {
          const row = document.createElement('div');
          row.className = 'ob-rich-card';
          row.innerHTML = `
            <div class="ob-rich-top">
              <div>
                <span class="rank-pill ${s.rank <= 3 ? 'rank-top' : ''}">#${s.side_rank || s.rank}</span>
                <strong style="margin-left:4px;font-size:0.92rem;">${escapeHtml(s.symbol)}</strong>
                <span class="sector-pill" style="margin-left:4px;">${escapeHtml(s.sector || 'F&O')}</span>
                <span class="badge ${isBull ? 'tag-long' : 'tag-short'}" style="font-size:0.62rem;margin-left:3px;">${escapeHtml(s.buildup || (isBull ? 'LONG BUILD-UP' : 'SHORT BUILD-UP'))}</span>
              </div>
              <span class="muted" style="font-size:0.7rem;">CONF <strong>${s.conf || 85}</strong></span>
            </div>
            <div class="ob-rich-mid">
              <div>
                <div class="ob-rich-move" style="color:${isBull ? 'var(--bull-text)' : 'var(--bear-text)'};">${s.move_pct >= 0 ? '+' : ''}${s.move_pct ?? 0}%</div>
                <div class="muted" style="font-size:0.68rem;">₹${Number(s.cmp || s.z_entry).toLocaleString('en-IN')} · ${escapeHtml(s.trigger_time)}</div>
              </div>
              <div>${_buildSparklineSvg(s.sparkline || [], isBull)}</div>
            </div>
            <div class="ob-rich-strip">
              <div><span>S1 STOP</span><strong>₹${Number(s.sl_invalidation).toLocaleString('en-IN')}</strong></div>
              <div><span>Z ENTRY</span><strong style="color:var(--warn-text);">₹${Number(s.z_entry).toLocaleString('en-IN')}</strong></div>
              <div><span>R1 TGT</span><strong style="color:var(--bull-text);">₹${Number(s.tp1).toLocaleString('en-IN')}</strong></div>
              <div><span>R:R</span><strong>${escapeHtml(s.rr_ratio)}</strong></div>
            </div>
          `;
          row.addEventListener('click', () => {
            document.querySelectorAll('.ob-rich-card').forEach((r) => r.classList.remove('active'));
            row.classList.add('active');
            _renderObInspector(s);
          });
          container.appendChild(row);
        });
      };
      renderPickList(bullList, bullTop, true);
      renderPickList(bearList, bearTop, false);

      if (all.length > 0) {
        _renderObInspector(all[0]);
      }
    } catch (err) {
      bullList.innerHTML = `<p class="muted error">Failed: ${escapeHtml(err.message)}</p>`;
      bearList.innerHTML = '';
    }
  }

  /* ------------------ Option Chain & Squeeze Modal ------------------ */
  async function openOptionChainModal(symbol) {
    const ocDlg = document.getElementById('option-chain-dialog');
    if (!ocDlg) return;
    ocDlg.showModal();

    document.getElementById('oc-title').textContent = `Option Chain — ${symbol}`;
    document.getElementById('oc-meta').textContent = 'Loading live strikes, Open Interest and unwinding squeeze...';
    document.getElementById('oc-summary-card').innerHTML = '<p class="muted">Fetching real-time chain...</p>';
    document.getElementById('oc-tbody').innerHTML = '<tr><td colspan="7" class="muted">Loading...</td></tr>';

    try {
      const data = await api(`/api/option-chain/${encodeURIComponent(symbol)}`);
      const spotPx = Number(data.underlying_ltp ?? data.underlying_price ?? 0);
      document.getElementById('oc-title').textContent = `Option Chain — ${data.symbol} (Spot ₹${spotPx.toLocaleString('en-IN', {minimumFractionDigits: 2})})`;
      document.getElementById('oc-meta').textContent = `Lot Size: ${data.lot_size} · ATM: ${data.atm_strike} · Max Call OI: ${data.max_call_oi_strike} · Max Put OI: ${data.max_put_oi_strike}`;

      const sq = data.squeeze_active ? '🔥 YES (CALL SQUEEZE)' : 'NORMAL';
      const optName = data.recommended_option || data.recommended_strike_name || '—';
      const prem = data.recommended_premium ?? '—';
      const sl = data.recommended_sl ?? '—';
      const tp1 = data.recommended_tp1 ?? '—';
      const cap = data.recommended_capital ? ` · 1L: ₹${Number(data.recommended_capital).toLocaleString('en-IN')}` : '';

      document.getElementById('oc-summary-card').innerHTML = `
        <div class="oc-summary-item">
          <span>Underlying Spot</span>
          <strong>₹${spotPx.toLocaleString('en-IN', {minimumFractionDigits: 2})}</strong>
        </div>
        <div class="oc-summary-item">
          <span>ATM Strike</span>
          <strong>${data.atm_strike}</strong>
        </div>
        <div class="oc-summary-item">
          <span>Max Call OI (Wall)</span>
          <strong style="color:#ef4444;">${data.max_call_oi_strike}</strong>
        </div>
        <div class="oc-summary-item">
          <span>Squeeze Status</span>
          <strong style="color:${data.squeeze_active ? '#ec4899' : '#10b981'};">${sq}</strong>
        </div>
        <div class="oc-summary-item" style="grid-column: span 2;">
          <span>Recommended Strike Pick</span>
          <strong style="color:#f59e0b;">🎯 ${escapeHtml(optName)} (~₹${prem}${cap} · SL ₹${sl} · TP ₹${tp1})</strong>
        </div>
      `;

      const tbody = document.getElementById('oc-tbody');
      tbody.innerHTML = '';
      const recStrike = Number(data.recommended_strike || 0);
      const atmStrike = Number(data.atm_strike || 0);

      for (const s of (data.strikes || [])) {
        const tr = document.createElement('tr');
        const stNum = Number(s.strike ?? s.strike_price ?? 0);
        if (stNum === recStrike) {
          tr.classList.add('strike-row-rec');
        } else if (stNum === atmStrike) {
          tr.classList.add('strike-row-atm');
        }

        const ceOi = Number(s.ce_oi ?? s.call_oi ?? 0);
        const ceChg = Number(s.ce_chg_oi ?? s.call_oi_change_pct ?? 0);
        const ceLtp = Number(s.ce_ltp ?? s.call_ltp ?? 0);

        const peOi = Number(s.pe_oi ?? s.put_oi ?? 0);
        const peChg = Number(s.pe_chg_oi ?? s.put_oi_change_pct ?? 0);
        const peLtp = Number(s.pe_ltp ?? s.put_ltp ?? 0);

        const cUnw = ceChg < 0 ? 'unwinding-cell' : ceChg > 0 ? 'buildup-cell' : '';
        const pUnw = peChg < 0 ? 'unwinding-cell' : peChg > 0 ? 'buildup-cell' : '';

        tr.innerHTML = `
          <td>${ceOi.toLocaleString('en-IN')}</td>
          <td class="${cUnw}">${ceChg > 0 ? '+' : ''}${ceChg.toLocaleString('en-IN')}</td>
          <td style="font-weight:700;">₹${ceLtp.toFixed(1)}</td>
          <td class="oc-strike-head" style="font-size:0.88rem;"><strong>${stNum}</strong>${stNum === recStrike ? ' <span class="badge badge-target" style="font-size:0.62rem;">PICK</span>' : ''}${stNum === atmStrike ? ' <span class="badge" style="font-size:0.62rem;">ATM</span>' : ''}</td>
          <td style="font-weight:700;">₹${peLtp.toFixed(1)}</td>
          <td class="${pUnw}">${peChg > 0 ? '+' : ''}${peChg.toLocaleString('en-IN')}</td>
          <td>${peOi.toLocaleString('en-IN')}</td>
        `;
        tbody.appendChild(tr);
      }
    } catch (err) {
      toast(err.message);
      document.getElementById('oc-summary-card').innerHTML = `<p class="pnl-neg">${escapeHtml(err.message)}</p>`;
    }
  }

  /* ------------------ Modals & Actions ------------------ */
  function openOrderModalFromSetup(s) {
    const dlg = document.getElementById('order-dialog');
    document.getElementById('ord-setup-id').value = s.id || '';
    document.getElementById('ord-symbol').value = s.symbol;
    document.getElementById('ord-style').value = s.style;
    document.getElementById('ord-direction').value = s.direction;
    document.getElementById('ord-qty').value = s.suggested_qty;
    document.getElementById('ord-entry').value = s.entry_price;
    document.getElementById('ord-sl').value = s.stop_loss;
    document.getElementById('ord-tp1').value = s.tp1;
    document.getElementById('ord-tp2').value = s.tp2;
    updateOrderPreview();
    dlg.showModal();
  }

  function updateOrderPreview() {
    const entry = Number(document.getElementById('ord-entry').value || 0);
    const sl = Number(document.getElementById('ord-sl').value || 0);
    const tp2 = Number(document.getElementById('ord-tp2').value || 0);
    const qty = Number(document.getElementById('ord-qty').value || 0);
    const risk = Math.abs(entry - sl) * qty;
    const reward = Math.abs(tp2 - entry) * qty;
    const rr = risk > 0 ? (reward / risk).toFixed(2) : '0.00';
    document.getElementById('ord-risk-preview').textContent =
      `Planned Risk: ${fmtInr(risk)} · Potential Reward (TP2): ${fmtInr(reward)} · R:R 1:${rr}`;
  }

  async function refreshHealth() {
    const h = await api('/api/health');
    const pill = document.getElementById('dhan-status-pill');
    const txt = document.getElementById('dhan-status-text');
    const diag = document.getElementById('auth-diag-msg');
    const banner = document.getElementById('token-expired-banner');

    const angelActive = Boolean(
      h.angel?.connected ||
      h.scanner?.data_source === 'live_angel' ||
      h.breadth?.source === 'live_angel'
    );

    if (banner) {
      const isLive = Boolean(h.auth?.connected);
      banner.hidden = isLive;
      banner.style.display = isLive ? 'none' : 'flex';
    }

    if (h.auth?.connected) {
      pill.classList.add('status-live');
      pill.classList.remove('status-demo');
      txt.textContent = `LIVE DHAN (${h.auth.client_id})`;
      diag.textContent = `Connected to DhanHQ v2 as Client ${h.auth.client_id}.`;
    } else if (angelActive) {
      pill.classList.add('status-live');
      pill.classList.remove('status-demo');
      txt.textContent = 'LIVE ANGELONE (Fallback)';
      diag.textContent = `Dhan token expired — AngelOne SmartAPI TOTP fallback is active (${h.universe_count || 216} F&O symbols).`;
    } else if (h.scanner?.data_source === 'cached') {
      pill.classList.remove('status-live');
      pill.classList.add('status-demo');
      txt.textContent = 'CACHED F&O DATA (Real 216 Stocks)';
      diag.textContent = `Offline / Cached mode active (${h.universe_count || 216} F&O symbols loaded from SQLite cache). Save a fresh 24h Dhan token anytime for live ticks.`;
    } else {
      pill.classList.remove('status-live');
      pill.classList.add('status-demo');
      txt.textContent = 'DEMO DATA (Connect Dhan Token)';
      diag.textContent = `Dhan status: ${h.auth?.error || 'Not connected'}. Running local simulator until valid 24h access token is saved.`;
    }
    if (h.auth?.client_id) {
      if (!document.getElementById('cfg-client-id').value) {
        document.getElementById('cfg-client-id').value = h.auth.client_id;
      }
      if (!document.getElementById('quick-client-id').value) {
        document.getElementById('quick-client-id').value = h.auth.client_id;
      }
    }
    if (h.auth?.app_id && !document.getElementById('cfg-app-id').value) {
      document.getElementById('cfg-app-id').value = h.auth.app_id;
    }
    const hint = document.getElementById('oauth-env-hint');
    if (hint) {
      hint.textContent = h.auth?.has_api_key && h.auth?.has_api_secret
        ? `API Key (${h.auth.app_id}) & Secret loaded from .env. Enter your Dhan Client ID above and click Generate Dhan Login Link.`
        : 'Enter your Dhan App ID and App Secret (or set DHAN_API_KEY & DHAN_API_SECRET in .env).';
    }
  }

  // =========================================================================
  // SECTOR PULSE & TOP-5 RANGE BREAKOUT RADAR
  // =========================================================================
  const SP_PALETTE = [
    '#22c55e', '#38bdf8', '#f59e0b', '#ec4899', '#a855f7', '#14b8a6',
    '#f97316', '#eab308', '#6366f1', '#ef4444', '#84cc16', '#06b6d4',
  ];
  state.spHiddenSectors = state.spHiddenSectors || new Set();
  state.spLastData = null;

  function _drawSingleLineChart(canvas, timestamps, mainArr, mainColor, refArr, showXLabels) {
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    const W = canvas.width;
    const H = canvas.height;
    ctx.clearRect(0, 0, W, H);
    if (!timestamps || timestamps.length < 2 || !mainArr || !mainArr.length) {
      ctx.fillStyle = '#94a3b8';
      ctx.font = '12px sans-serif';
      ctx.fillText('Not enough 15m data points.', 16, H / 2);
      return;
    }

    let minY = -0.35;
    let maxY = 0.35;
    [mainArr, refArr || []].forEach((arr) => {
      arr.forEach((v) => {
        if (v < minY) minY = v;
        if (v > maxY) maxY = v;
      });
    });
    const padY = Math.max(0.2, (maxY - minY) * 0.14);
    minY -= padY;
    maxY += padY;

    const padL = 44;
    const padR = 14;
    const padT = 10;
    const padB = showXLabels ? 22 : 10;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const xOf = (i) => padL + (i / Math.max(1, timestamps.length - 1)) * plotW;
    const yOf = (v) => padT + ((maxY - v) / Math.max(0.01, maxY - minY)) * plotH;

    // Horizontal grid & Y labels
    ctx.strokeStyle = 'rgba(148, 163, 184, 0.16)';
    ctx.lineWidth = 1;
    ctx.font = '10px monospace';
    ctx.fillStyle = '#94a3b8';
    for (let i = 0; i <= 2; i++) {
      const val = minY + ((maxY - minY) * i) / 2;
      const y = yOf(val);
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(W - padR, y);
      ctx.stroke();
      ctx.fillText(`${val >= 0 ? '+' : ''}${val.toFixed(1)}%`, 3, y + 3);
    }

    // 0% dashed baseline
    const yZero = yOf(0);
    if (yZero >= padT && yZero <= H - padB) {
      ctx.save();
      ctx.setLineDash([4, 4]);
      ctx.strokeStyle = 'rgba(148, 163, 184, 0.5)';
      ctx.beginPath();
      ctx.moveTo(padL, yZero);
      ctx.lineTo(W - padR, yZero);
      ctx.stroke();
      ctx.restore();
    }

    if (showXLabels) {
      const xStep = Math.max(1, Math.floor(timestamps.length / 8));
      for (let i = 0; i < timestamps.length; i += xStep) {
        ctx.fillStyle = '#94a3b8';
        ctx.fillText(timestamps[i], xOf(i) - 14, H - 5);
      }
    }

    // Optional Nifty50 reference line
    if (refArr && refArr.length) {
      ctx.save();
      ctx.setLineDash([4, 3]);
      ctx.strokeStyle = '#fbbf24';
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      refArr.forEach((v, i) => {
        const x = xOf(i);
        const y = yOf(v);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.stroke();
      ctx.restore();
    }

    // Main series line
    ctx.save();
    ctx.strokeStyle = mainColor;
    ctx.lineWidth = 2.4;
    ctx.beginPath();
    mainArr.forEach((v, i) => {
      const x = xOf(i);
      const y = yOf(v);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();
    ctx.restore();
  }

  function drawSectorPulseCharts(timeline, sectorsList) {
    if (!timeline) return;
    const ts = timeline.timestamps || [];
    const nifty = timeline.nifty_series || [];
    const secMap = timeline.sector_series || {};

    const niftyCanvas = document.getElementById('sp-nifty-canvas');
    const niftyLast = nifty.length ? nifty[nifty.length - 1] : 0;
    _drawSingleLineChart(niftyCanvas, ts, nifty, niftyLast >= 0 ? '#22c55e' : '#ef4444', null, true);

    const gridEl = document.getElementById('sp-sector-charts-grid');
    if (!gridEl) return;
    // Render mini-charts in the exact top-to-down sorted order of sectorsList (with horizontal bar & Adv/Dec/Count merged in)
    const orderedSecs = (sectorsList || []).filter((s) => secMap[s.sector]);
    gridEl.innerHTML = orderedSecs.map((sec, idx) => {
      const color = sec.avg_pct >= 0 ? '#22c55e' : '#ef4444';
      const isBull = sec.direction === 'BULLISH';
      const isBear = sec.direction === 'BEARISH';
      const dirCls = isBull ? 'tag-long' : isBear ? 'tag-short' : '';
      return `
        <div class="sp-mini-chart-card">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:0.3rem;font-size:0.8rem;">
            <strong style="color:${color};font-size:0.86rem;">${escapeHtml(sec.sector)}</strong>
            <span class="badge ${dirCls}" style="font-size:0.7rem;">${sec.bullish_pct}% Bull (${sec.avg_pct >= 0 ? '+' : ''}${sec.avg_pct}%)</span>
          </div>
          <div class="sp-sector-bar" style="margin-bottom:0.3rem;"><div style="width:${sec.bullish_pct}%;"></div></div>
          <div style="display:flex;justify-content:space-between;align-items:center;font-size:0.7rem;margin-bottom:0.3rem;">
            <span><span style="color:var(--bull-text);font-weight:700;">▲ ${sec.advances}</span> · <span style="color:var(--bear-text);font-weight:700;">▼ ${sec.declines}</span> · vs Nifty <strong>${sec.vs_nifty >= 0 ? '+' : ''}${sec.vs_nifty}%</strong></span>
            <span class="muted" style="font-weight:600;">${sec.total} stocks →</span>
          </div>
          <canvas id="sp-mini-c-${idx}" width="320" height="105"></canvas>
        </div>
      `;
    }).join('');

    orderedSecs.forEach((sec, idx) => {
      const c = document.getElementById(`sp-mini-c-${idx}`);
      const color = sec.avg_pct >= 0 ? '#22c55e' : '#ef4444';
      _drawSingleLineChart(c, ts, secMap[sec.sector], color, nifty, false);
      c?.closest('.sp-mini-chart-card')?.addEventListener('click', () => openSectorDrawer(sec));
    });
  }

  function openSectorDrawer(sec) {
    const dlg = document.getElementById('sp-sector-drawer');
    const titleEl = document.getElementById('sp-drawer-title');
    const metaEl = document.getElementById('sp-drawer-meta');
    const bodyEl = document.getElementById('sp-drawer-body');
    if (!dlg || !sec) return;

    if (titleEl) titleEl.textContent = `🏭 ${sec.sector} — All Stocks (${sec.total})`;
    if (metaEl) {
      metaEl.innerHTML = `${sec.bullish_pct}% Bullish · Avg <strong>${sec.avg_pct >= 0 ? '+' : ''}${sec.avg_pct}%</strong> · vs Nifty <strong>${sec.vs_nifty >= 0 ? '+' : ''}${sec.vs_nifty}%</strong> · ▲ ${sec.advances} Adv / ▼ ${sec.declines} Dec`;
    }
    const stocks = sec.stocks || [];
    if (bodyEl) {
      bodyEl.innerHTML = `
        <table class="data-table">
          <thead>
            <tr>
              <th>Stock</th>
              <th>LTP &amp; % Chg</th>
              <th>Gap / RVOL</th>
              <th>Box &amp; Vol</th>
              <th>VWAP / R1 / S2</th>
              <th>OI Buildup</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            ${stocks.map((st, idx) => {
              const isPos = st.change_pct >= 0;
              const coilBadge = st.prev_coil_days >= 3
                ? '<span class="badge tag-long" style="font-size:0.62rem;">💎 3D COIL</span>'
                : (st.prev_coil_days === 2
                  ? '<span class="badge tag-long" style="font-size:0.62rem;">🔥 2D COIL</span>'
                  : (st.prev_coil_days === 1 ? '<span class="badge" style="font-size:0.62rem;">1D COIL</span>' : ''));
              const highGap = Math.abs(Number(st.gap_pct || 0)) > 1.5;
              return `
                <tr class="sp-dr-row" data-idx="${idx}" style="cursor:pointer;">
                  <td>
                    <div style="display:flex;align-items:center;gap:0.3rem;flex-wrap:wrap;">
                      <strong>${escapeHtml(st.symbol)}</strong>
                      ${coilBadge}
                    </div>
                  </td>
                  <td>
                    <div><strong>₹${Number(st.ltp).toLocaleString('en-IN')}</strong></div>
                    <div style="color:${isPos ? 'var(--bull-text)' : 'var(--bear-text)'};font-weight:700;font-size:0.75rem;">${isPos ? '+' : ''}${st.change_pct}%</div>
                  </td>
                  <td style="font-size:0.75rem;">
                    <div style="color:${highGap ? 'var(--warn-text)' : 'inherit'};">Gap: ${st.gap_pct >= 0 ? '+' : ''}${st.gap_pct}% ${highGap ? '⚠️' : ''}</div>
                    <div class="muted">RVOL: ${st.rvol}x</div>
                  </td>
                  <td style="font-size:0.74rem;">
                    <div><span class="badge">${st.box_days}D ${escapeHtml(st.range_status)}</span></div>
                    <div class="muted">₹${st.box_lo}–₹${st.box_hi} (${st.range_vol_ratio}x)</div>
                  </td>
                  <td style="font-size:0.74rem;">
                    <div>${st.above_vwap ? '✅ > VWAP' : '🔻 < VWAP'} (₹${st.vwap})</div>
                    <div class="muted">R1 ₹${st.r1} · S2 ₹${st.s2}</div>
                  </td>
                  <td style="font-size:0.74rem;">
                    <div><strong>${escapeHtml((st.fut_buildup || 'NEUTRAL').replace('_', ' '))}</strong></div>
                    <div class="muted">${st.oi_change_pct >= 0 ? '+' : ''}${st.oi_change_pct}% OI</div>
                  </td>
                  <td>
                    <div style="display:flex;gap:0.25rem;">
                      <button type="button" class="btn btn-sm sp-dr-ch" title="Chart">📊</button>
                      <button type="button" class="btn btn-sm sp-dr-oc" title="Option Chain">⛓️</button>
                    </div>
                  </td>
                </tr>
              `;
            }).join('')}
          </tbody>
        </table>
      `;
      bodyEl.querySelectorAll('.sp-dr-row').forEach((tr) => {
        const st = stocks[Number(tr.getAttribute('data-idx'))];
        tr.querySelector('.sp-dr-ch')?.addEventListener('click', (e) => { e.stopPropagation(); openChartModal(st.symbol, '5m', null); });
        tr.querySelector('.sp-dr-oc')?.addEventListener('click', (e) => { e.stopPropagation(); openOptionChainModal(st.symbol); });
      });
    }
    document.getElementById('sp-drawer-close')?.addEventListener('click', () => dlg.close(), { once: true });
    dlg.showModal();
  }

  function renderSectorPulse(data) {
    state.spLastData = data;
    const topList = data.top10_setups || data.top5_setups || [];
    const countEl = document.getElementById('tab-sp-count');
    if (countEl) countEl.textContent = String(topList.length);

    const dateSel = document.getElementById('sp-date-select');
    if (dateSel && (data.available_dates || []).length) {
      const cur = data.target_date || dateSel.value;
      dateSel.innerHTML = data.available_dates
        .map((d) => `<option value="${escapeHtml(d)}" ${d === cur ? 'selected' : ''}>${escapeHtml(d)}</option>`)
        .join('');
    }

    const nifty = data.nifty || {};
    const banner = document.getElementById('sp-market-banner');
    if (banner) {
      const reg = nifty.regime || 'SIDEWAYS';
      const regCls = reg === 'BULLISH' ? 'tag-long' : reg === 'BEARISH' ? 'tag-short' : '';
      const sidewaysWarn = reg === 'SIDEWAYS'
        ? '<span class="badge" style="background:rgba(245,158,11,0.18);color:var(--warn-text);border:1px solid var(--warn);">⚠️ SIDEWAYS — Prioritize confirmed breakouts only</span>'
        : '';
      banner.innerHTML = `
        <div style="display:flex;align-items:center;gap:0.75rem;flex-wrap:wrap;">
          <strong style="font-size:1.02rem;">NIFTY 50</strong>
          <span class="badge ${regCls}" style="font-size:0.82rem;padding:4px 10px;">${escapeHtml(reg)}</span>
          <span style="font-weight:700;">${nifty.ltp ? `₹${Number(nifty.ltp).toLocaleString('en-IN')}` : 'Breadth Proxy'} (${nifty.nifty_pct >= 0 ? '+' : ''}${nifty.nifty_pct ?? 0}%)</span>
          <span class="muted" style="font-size:0.76rem;">EMA20: ${nifty.ema20 || '—'} · EMA50: ${nifty.ema50 || '—'} · VWAP: ${nifty.vwap || '—'}</span>
          ${sidewaysWarn}
        </div>
        <div style="display:flex;align-items:center;gap:0.7rem;flex-wrap:wrap;">
          <span style="font-size:0.8rem;font-weight:700;color:var(--bull-text);">▲ ${nifty.advances || 0} Adv</span>
          <div class="sp-breadth-bar"><div class="sp-breadth-fill" style="width:${nifty.breadth_pct ?? 50}%;"></div></div>
          <span style="font-size:0.8rem;font-weight:700;color:var(--bear-text);">▼ ${nifty.declines || 0} Dec</span>
          <span class="badge">${nifty.breadth_pct ?? 50}% Bullish</span>
        </div>
      `;
    }

    const srcEl = document.getElementById('sp-chart-source');
    if (srcEl) srcEl.textContent = `Source: ${(data.timeline_chart || {}).source || '5m_candles'} · ${data.target_date || ''}`;

    drawSectorPulseCharts(data.timeline_chart, data.sectors || []);

    const top2Wrap = document.getElementById('sp-top2-badges');
    if (top2Wrap) {
      top2Wrap.innerHTML = (data.top2_aligned_sectors || [])
        .map((sec) => `<span class="sector-pill">${escapeHtml(sec)}</span>`)
        .join('');
    }

    // Top-10 from Top 2 Aligned Sectors
    const top10Wrap = document.getElementById('sp-top10-wrap');
    if (top10Wrap) {
      const list = topList;
      if (!list.length) {
        top10Wrap.innerHTML = '<p class="muted" style="padding:0.75rem;">No aligned stocks found in Top 2 sectors for this session.</p>';
      } else {
        top10Wrap.innerHTML = `
          <table class="data-table">
            <thead>
              <tr>
                <th>#</th>
                <th>Stock &amp; Sector</th>
                <th>Signal</th>
                <th>Price / Gap</th>
                <th>Multi-Day Box &amp; Vol</th>
                <th>R1 / S2 &amp; OI Buildup</th>
                <th>Option Contract (ATM/ITM)</th>
                <th>Entry / SL / T1 / T2</th>
                <th>Rule Score</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              ${list.map((s, idx) => {
                const isLong = s.direction === 'LONG';
                const sigCls = isLong ? 'tag-long' : 'tag-short';
                const oc = s.option_contract;
                const ocHtml = oc
                  ? `<div><strong>${escapeHtml(oc.strike)} ${escapeHtml(oc.option_type)}</strong> · ₹${oc.ltp}</div>
                     <div class="muted" style="font-size:0.7rem;">OI ${Number(oc.oi || 0).toLocaleString('en-IN')} · Lot ${oc.lot_size || '—'}${oc.spread_pct != null ? ` · Spr ${oc.spread_pct}%` : ''}</div>`
                  : `<span class="muted" style="font-size:0.73rem;">${data.is_today ? 'Awaiting Live OC' : 'Historical (N/A)'}</span>`;
                return `
                  <tr class="sp-top5-row" data-idx="${idx}" style="cursor:pointer;">
                    <td><span class="rank-pill ${idx < 3 ? 'rank-top' : ''}">#${idx + 1}</span></td>
                    <td>
                      <div style="display:flex;align-items:center;gap:0.35rem;flex-wrap:wrap;">
                        <strong>${escapeHtml(s.symbol)}</strong>
                        <span class="sector-pill">${escapeHtml(s.sector)}</span>
                        ${(s.candle_pattern === 'PIN_BAR_REJECTION' || s.candle_pattern === 'STRONG_MARUBOZU') ? `<span class="badge tag-long" style="font-size:0.62rem;">🔥 ${escapeHtml(s.candle_pattern.replace('_', ' '))}</span>` : ''}
                        ${s.exhaustion_spike ? `<span class="badge" style="background:rgba(245,158,11,0.18);color:var(--warn-text);font-size:0.62rem;">⚠️ Spike ${s.bar_rvol}x</span>` : ''}
                        ${s.high_gap ? '<span class="badge" style="background:rgba(245,158,11,0.18);color:var(--warn-text);font-size:0.64rem;">⚠️ High Gap</span>' : ''}
                      </div>
                      <div class="muted" style="font-size:0.7rem;">Sector ${s.sector_avg_pct >= 0 ? '+' : ''}${s.sector_avg_pct}% (${s.sector_bullish_pct}% Bull)</div>
                    </td>
                    <td><span class="badge ${sigCls}">${escapeHtml(s.signal)}</span></td>
                    <td>
                      <div><strong>₹${Number(s.ltp).toLocaleString('en-IN')}</strong> <span style="color:${isLong ? 'var(--bull-text)' : 'var(--bear-text)'};font-weight:700;">(${s.change_pct >= 0 ? '+' : ''}${s.change_pct}% / ₹${s.rupee_move >= 0 ? '+' : ''}${s.rupee_move})</span></div>
                      <div class="muted" style="font-size:0.7rem;">Gap ${s.gap_pct >= 0 ? '+' : ''}${s.gap_pct}% · RVOL ${s.rvol}x</div>
                    </td>
                    <td>
                      <div><span class="badge">${s.box_days}D ${escapeHtml(s.range_status)}</span> (${s.range_pct}%)</div>
                      <div class="muted" style="font-size:0.7rem;">Box ₹${s.box_lo}–₹${s.box_hi} · BoxVol <strong>${s.range_vol_ratio}x</strong></div>
                    </td>
                    <td>
                      <div>${s.r1_s2_hit ? (isLong ? '✅ > R1' : '✅ < S2') : '—'} (R1 ₹${s.r1} / S2 ₹${s.s2})</div>
                      <div class="muted" style="font-size:0.7rem;">OI: <strong>${escapeHtml((s.fut_buildup || 'NEUTRAL').replace('_', ' '))}</strong> (${s.oi_change_pct >= 0 ? '+' : ''}${s.oi_change_pct}%)</div>
                    </td>
                    <td>${ocHtml}</td>
                    <td style="font-size:0.74rem;">
                      <div>In: <strong>₹${s.entry_price}</strong> · SL: <span style="color:var(--bear-text);">₹${s.stop_loss}</span></div>
                      <div>T1: <span style="color:var(--bull-text);">₹${s.target_1}</span> · T2: ₹${s.target_2}</div>
                    </td>
                    <td>
                      <span class="badge">${s.rule_score}/100</span>
                      <div class="muted" style="font-size:0.66rem;max-width:160px;">${escapeHtml((s.reasons || []).slice(0, 2).join(' · '))}</div>
                    </td>
                    <td>
                      <div style="display:flex;gap:0.3rem;">
                        <button type="button" class="btn btn-sm sp-btn-chart" title="Open Range-Box Chart">📊</button>
                        <button type="button" class="btn btn-sm sp-btn-oc" title="Open Option Chain">⛓️</button>
                      </div>
                    </td>
                  </tr>
                `;
              }).join('')}
            </tbody>
          </table>
        `;
        top10Wrap.querySelectorAll('.sp-top5-row').forEach((tr) => {
          const idx = Number(tr.getAttribute('data-idx'));
          const s = list[idx];
          const chartSetup = { ...s, target_price: s.target_1, level_type: `${s.box_days}D Box`, level_price: s.direction === 'LONG' ? s.box_hi : s.box_lo };
          tr.querySelector('.sp-btn-chart')?.addEventListener('click', (e) => { e.stopPropagation(); openChartModal(s.symbol, '5m', chartSetup); });
          tr.querySelector('.sp-btn-oc')?.addEventListener('click', (e) => { e.stopPropagation(); openOptionChainModal(s.symbol); });
        });
      }
    }
  }

  // =========================================================================
  // 3D COIL RADAR TAB (D-1 Prediction | 09:15+ Live Breakouts | 4 PM List)
  // =========================================================================
  state.coilLastData = null;

  function _coilStreakBadge(days) {
    if (days >= 3) return '<span class="badge tag-long" style="font-size:0.62rem;">💎 3D COIL</span>';
    if (days === 2) return '<span class="badge tag-long" style="font-size:0.62rem;">🔥 2D COIL</span>';
    return '<span class="badge" style="font-size:0.62rem;">1D COIL</span>';
  }

  function renderCoilRadar(data) {
    state.coilLastData = data;
    const dateSel = document.getElementById('coil-date-select');
    if (dateSel && (data.available_dates || []).length) {
      const cur = data.target_date || dateSel.value;
      dateSel.innerHTML = data.available_dates
        .map((d) => `<option value="${escapeHtml(d)}" ${d === cur ? 'selected' : ''}>${escapeHtml(d)}</option>`)
        .join('');
    }

    const filterVal = document.getElementById('coil-streak-filter')?.value || '2';
    const minDays = filterVal === 'ALL' ? 1 : Number(filterVal);
    const cleanOnly = Boolean(document.getElementById('coil-clean-only')?.checked);

    const d1List = (data.d1_predictions || []).filter((x) => x.coil_days >= minDays);
    const boList = (data.today_breakouts || []).filter((x) => x.coil_days >= minDays && (!cleanOnly || x.is_clean !== false));
    const tmList = (data.tomorrow_watchlist || []).filter((x) => x.coil_days >= minDays);

    const tabCnt = document.getElementById('tab-coil-count');
    if (tabCnt) tabCnt.textContent = String(boList.length);
    const d1Cnt = document.getElementById('coil-d1-cnt');
    if (d1Cnt) d1Cnt.textContent = String(d1List.length);
    const boCnt = document.getElementById('coil-bo-cnt');
    if (boCnt) boCnt.textContent = String(boList.length);
    const tmCnt = document.getElementById('coil-tm-cnt');
    if (tmCnt) tmCnt.textContent = String(tmList.length);

    const eodBadge = document.getElementById('coil-eod-badge');
    if (eodBadge) {
      if (data.eod_ready) {
        eodBadge.className = 'badge tag-long';
        eodBadge.textContent = '✅ 4:00 PM EOD Ready for Next Session';
      } else {
        eodBadge.className = 'badge';
        eodBadge.textContent = '⏳ Live Preview (Finalizes @ 4:00 PM IST)';
      }
    }

    const boStats = document.getElementById('coil-bo-stats');
    if (boStats) {
      const tHit = boList.filter((x) => x.outcome === 'TARGET_HIT').length;
      const slHit = boList.filter((x) => x.outcome === 'STOPPED_OUT').length;
      const grn = boList.filter((x) => x.pnl_pct > 0).length;
      boStats.textContent = boList.length ? `Target ${tHit} · SL ${slHit} · Green ${grn}/${boList.length}` : 'Scanning 09:15+';
    }

    const d1Tbody = document.getElementById('coil-d1-tbody');
    if (d1Tbody) {
      if (!d1List.length) {
        d1Tbody.innerHTML = '<tr><td colspan="4" class="muted" style="text-align:center;padding:1.2rem;">No D-1 Coil stocks in this streak filter.</td></tr>';
      } else {
        d1Tbody.innerHTML = d1List.map((c) => `
          <tr class="coil-click-row" data-sym="${escapeHtml(c.symbol)}" style="cursor:pointer;">
            <td>
              <div><strong>${escapeHtml(c.symbol)}</strong> <span class="sector-pill">${escapeHtml(c.sector)}</span> ${_coilStreakBadge(c.coil_days)}</div>
              <div class="muted" style="font-size:0.7rem;">₹${c.ltp} (${c.change_pct >= 0 ? '+' : ''}${c.change_pct}%) · Gap ${c.gap_pct >= 0 ? '+' : ''}${c.gap_pct}%</div>
            </td>
            <td style="font-size:0.75rem;">NR ${c.y_nr_ratio}x<br/><span class="muted">Vol ${c.y_vol_ratio}x</span></td>
            <td style="font-size:0.75rem;">
              <div style="color:var(--bull-text);">PDH ₹${c.pdh}</div>
              <div style="color:var(--bear-text);">PDL ₹${c.pdl}</div>
            </td>
            <td style="font-size:0.75rem;"><strong>${escapeHtml(c.today_status)}</strong></td>
          </tr>
        `).join('');
      }
    }

    const boTbody = document.getElementById('coil-bo-tbody');
    if (boTbody) {
      if (!boList.length) {
        boTbody.innerHTML = '<tr><td colspan="5" class="muted" style="text-align:center;padding:1.2rem;">No 09:15+ Coil breakouts triggered yet.</td></tr>';
      } else {
        boTbody.innerHTML = boList.map((b) => {
          const isL = b.direction === 'LONG';
          return `
            <tr class="coil-click-row" data-sym="${escapeHtml(b.symbol)}" style="cursor:pointer;">
              <td><span class="time-pill">${escapeHtml(b.trigger_time)}</span></td>
              <td>
                <div><strong>${escapeHtml(b.symbol)}</strong> <span class="sector-pill">${escapeHtml(b.sector)}</span> ${_coilStreakBadge(b.coil_days)}</div>
                <div style="margin-top:2px;display:flex;align-items:center;gap:0.25rem;flex-wrap:wrap;">
                  <span class="badge ${isL ? 'tag-long' : 'tag-short'}">${escapeHtml(b.signal)}</span>
                  ${b.exhaustion_spike ? `<span class="badge" style="background:rgba(245,158,11,0.18);color:var(--warn-text);font-size:0.62rem;">⚠️ Spike ${b.bar_rvol}x</span>` : '<span class="badge tag-long" style="font-size:0.62rem;">✅ Clean</span>'}
                  ${b.overextended ? `<span class="badge" style="background:rgba(245,158,11,0.18);color:var(--warn-text);font-size:0.62rem;">⚠️ Ext ${b.ext_pct}%</span>` : ''}
                  ${Number(b.oi_spurt_pct || 0) >= 3 ? `<span class="badge tag-long" style="font-size:0.62rem;">⚡ OI +${b.oi_spurt_pct}%</span>` : (Number(b.oi_spurt_pct || 0) > 0 ? `<span class="badge" style="font-size:0.62rem;">OI +${b.oi_spurt_pct}%</span>` : '')}
                  ${Number(b.char_ai_prob || 0) >= 55 ? `<span class="badge tag-long" style="font-size:0.62rem;">🧠 AI ${b.char_ai_prob}%</span>` : (Number(b.char_ai_prob || 0) > 0 ? `<span class="badge" style="font-size:0.62rem;">AI ${b.char_ai_prob}%</span>` : '')}
                  ${b.opt_oi_bias === 'BULLISH_OI' ? '<span class="badge tag-long" style="font-size:0.62rem;">🟢 OI Bull</span>' : (b.opt_oi_bias === 'BEARISH_OI' ? '<span class="badge tag-short" style="font-size:0.62rem;">🔴 OI Bear</span>' : '')}
                  ${b.char_type ? `<span class="muted" style="font-size:0.64rem;">${escapeHtml(b.char_type)}</span>` : ''}
                  <span class="muted" style="font-size:0.7rem;">${escapeHtml((b.fut_buildup || '').replace('_', ' '))}</span>
                </div>
              </td>
              <td style="font-size:0.74rem;">
                <div>In: <strong>₹${b.entry_price}</strong> · SL: <span style="color:var(--bear-text);">₹${b.stop_loss}</span></div>
                <div>T1: <span style="color:var(--bull-text);">₹${b.target_1}</span></div>
              </td>
              <td style="font-size:0.75rem;"><strong>${escapeHtml(b.outcome_label)}</strong></td>
              <td>
                <div style="display:flex;gap:0.25rem;">
                  <button type="button" class="btn btn-sm coil-btn-ch" title="Chart">📊</button>
                  <button type="button" class="btn btn-sm coil-btn-oc" title="Option Chain">⛓️</button>
                </div>
              </td>
            </tr>
          `;
        }).join('');
      }
    }

    const tmTbody = document.getElementById('coil-tm-tbody');
    if (tmTbody) {
      if (!tmList.length) {
        tmTbody.innerHTML = '<tr><td colspan="7" class="muted" style="text-align:center;padding:1.2rem;">No stocks met NR≤0.85 &amp; Vol≤0.85 coil criteria in this filter.</td></tr>';
      } else {
        tmTbody.innerHTML = tmList.map((c) => `
          <tr class="coil-click-row" data-sym="${escapeHtml(c.symbol)}" style="cursor:pointer;">
            <td><strong>${escapeHtml(c.symbol)}</strong> <span class="sector-pill">${escapeHtml(c.sector)}</span> ${_coilStreakBadge(c.coil_days)}</td>
            <td>₹${c.ltp} <span class="muted">(${c.change_pct >= 0 ? '+' : ''}${c.change_pct}%)</span></td>
            <td><span class="badge tag-long">${c.cur_nr_ratio}x</span></td>
            <td><span class="badge tag-long">${c.cur_vol_ratio}x</span></td>
            <td style="color:var(--bull-text);font-weight:700;">₹${c.watch_above_pdh}</td>
            <td style="color:var(--bear-text);font-weight:700;">₹${c.watch_below_pdl}</td>
            <td><button type="button" class="btn btn-sm coil-btn-ch">📊</button></td>
          </tr>
        `).join('');
      }
    }

    document.querySelectorAll('#panel-coil-radar .coil-click-row').forEach((tr) => {
      const sym = tr.getAttribute('data-sym');
      tr.querySelector('.coil-btn-oc')?.addEventListener('click', (e) => { e.stopPropagation(); openOptionChainModal(sym); });
      tr.querySelector('.coil-btn-ch')?.addEventListener('click', (e) => { e.stopPropagation(); openChartModal(sym, '5m', null); });
    });
  }

  async function loadCoilRadar(explicitDate = null) {
    const qs = new URLSearchParams();
    if (explicitDate) qs.set('trade_date', explicitDate);
    const data = await api(`/api/coil/radar?${qs.toString()}`);
    renderCoilRadar(data);
  }

  function renderSmartMoneyRadar(data) {
    if (!data || !data.ok) return;
    state.smLastData = data;

    const dateSel = document.getElementById('sm-date-select');
    if (dateSel && Array.isArray(data.available_dates) && data.available_dates.length) {
      const cur = data.target_date || data.available_dates[0];
      dateSel.innerHTML = data.available_dates.map((d) => `<option value="${escapeHtml(d)}"${d === cur ? ' selected' : ''}>${escapeHtml(d)}</option>`).join('');
    }

    const modeFilter = document.getElementById('sm-mode-filter')?.value || 'COIL_ALIGNED';
    const secOnly = document.getElementById('sm-sec-only')?.checked ?? true;

    let rows = data.signals || [];
    if (secOnly) rows = rows.filter((r) => r.sec_aligned);
    if (modeFilter === 'COIL_ALIGNED') {
      rows = rows.filter((r) => r.is_coil_aligned && (r.mode === 'ACCUMULATION' || r.mode === 'DISTRIBUTION'));
    } else if (modeFilter !== 'ALL') {
      rows = rows.filter((r) => r.mode === modeFilter);
    }

    const smTabCnt = document.getElementById('tab-sm-count');
    if (smTabCnt) smTabCnt.textContent = String(rows.length);

    const sum = data.summary || {};
    const setEl = (id, txt) => {
      const el = document.getElementById(id);
      if (el) el.textContent = txt;
    };
    setEl('sm-kpi-total', String(rows.length));
    setEl('sm-kpi-acc', String(rows.filter((r) => r.mode === 'ACCUMULATION').length));
    setEl('sm-kpi-dist', String(rows.filter((r) => r.mode === 'DISTRIBUTION').length));
    const resRows = rows.filter((r) => r.outcome === 'TARGET_HIT' || r.outcome === 'STOPPED_OUT');
    const tHits = resRows.filter((r) => r.outcome === 'TARGET_HIT').length;
    const sHits = resRows.filter((r) => r.outcome === 'STOPPED_OUT').length;
    const wrPct = resRows.length ? ((tHits / resRows.length) * 100).toFixed(1) : '0.0';
    setEl('sm-kpi-wr', resRows.length ? `${wrPct}% (${tHits}W / ${sHits}L)` : (sum.resolved ? `${sum.win_rate}% (${sum.target_hits}W / ${sum.sl_hits}L)` : '—'));

    const tbody = document.getElementById('sm-tbody');
    if (!tbody) return;
    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="11" class="muted">No Smart Money footprints match the active filter for this session.</td></tr>';
      return;
    }

    tbody.innerHTML = rows.map((r) => {
      const modeBadge = r.mode === 'ACCUMULATION'
        ? `<span class="badge tag-long">🟢 ACCUM · ${escapeHtml(r.signal)}</span>`
        : (r.mode === 'DISTRIBUTION'
          ? `<span class="badge tag-short">🔴 DIST · ${escapeHtml(r.signal)}</span>`
          : `<span class="badge">👀 STEALTH · ${escapeHtml(r.signal)}</span>`);
      const coilBadge = r.coil_days >= 3
        ? `<span class="badge tag-long">💎 3D</span>`
        : (r.coil_days === 2 ? `<span class="badge">🔥 2D</span>` : (r.coil_days === 1 ? `<span class="badge">1D</span>` : `<span class="muted">—</span>`));
      const secTag = r.sec_aligned
        ? `<span class="pos" style="font-size:0.72rem;font-weight:700;">✓ ${escapeHtml(r.sector)} (${r.sec_avg_pct >= 0 ? '+' : ''}${r.sec_avg_pct}%)</span>`
        : `<span class="muted" style="font-size:0.72rem;">${escapeHtml(r.sector)} (${r.sec_avg_pct >= 0 ? '+' : ''}${r.sec_avg_pct}%)</span>`;
      const clvColor = r.d1_clv >= 0.65 ? 'pos' : (r.d1_clv <= 0.35 ? 'neg' : 'muted');
      const oiTxt = r.fut_buildup && r.fut_buildup !== 'N/A' ? escapeHtml(r.fut_buildup) : '<span class="muted">—</span>';
      const spurtPct = Number(r.oi_spurt_pct || 0);
      const spurtTxt = spurtPct >= 3 ? `<br><span class="badge tag-long" style="font-size:0.64rem;">⚡ OI +${spurtPct}%</span>` : (spurtPct > 0 ? `<br><span class="muted" style="font-size:0.68rem;">OI +${spurtPct}%</span>` : '');
      const optBiasTxt = r.opt_oi_bias === 'BULLISH_OI'
        ? '<br><span class="badge tag-long" style="font-size:0.62rem;">🟢 OI Bull</span>'
        : (r.opt_oi_bias === 'BEARISH_OI' ? '<br><span class="badge tag-short" style="font-size:0.62rem;">🔴 OI Bear</span>' : '');
      const outCls = r.outcome === 'TARGET_HIT' ? 'pos' : (r.outcome === 'STOPPED_OUT' ? 'neg' : '');

      return `
        <tr>
          <td class="mono">${escapeHtml(r.trigger_time)}</td>
          <td><strong>${escapeHtml(r.symbol)}</strong><br>${secTag}</td>
          <td>${modeBadge}</td>
          <td>${coilBadge}</td>
          <td class="mono"><strong>${r.rvol_day}x</strong><br><span class="muted">₹${r.turnover_cr} Cr</span></td>
          <td class="mono ${clvColor}">${r.d1_clv}</td>
          <td style="font-size:0.75rem;">${oiTxt}${spurtTxt}${optBiasTxt}</td>
          <td class="mono"><strong>${r.sm_score}</strong>/100</td>
          <td class="mono" style="font-size:0.78rem;">E: ₹${Number(r.entry_price || 0).toFixed(2)}<br><span class="muted">SL: ${Number(r.stop_loss || 0).toFixed(2)} · T1: ${Number(r.target_1 || 0).toFixed(2)}</span></td>
          <td class="${outCls}"><strong>${escapeHtml(r.outcome_label)}</strong></td>
          <td>
            <div class="row-actions" style="gap:0.25rem;">
              <button type="button" class="btn btn-sm sm-btn-ch" data-sym="${escapeHtml(r.symbol)}" data-dir="${escapeHtml(r.direction)}" data-ep="${r.entry_price}" data-sl="${r.stop_loss}" data-t1="${r.target_1}" title="Chart">📊</button>
              <button type="button" class="btn btn-sm sm-btn-oc" data-sym="${escapeHtml(r.symbol)}" title="Option Chain">⛓</button>
            </div>
          </td>
        </tr>
      `;
    }).join('');

    tbody.querySelectorAll('.sm-btn-ch').forEach((btn) => {
      btn.addEventListener('click', () => {
        openChartModal(btn.dataset.sym, '5m', {
          symbol: btn.dataset.sym,
          direction: btn.dataset.dir,
          entry_price: Number(btn.dataset.ep || 0),
          stop_loss: Number(btn.dataset.sl || 0),
          target_1: Number(btn.dataset.t1 || 0),
          target_2: 0,
          playbook: 'SMART_MONEY',
        });
      });
    });
    tbody.querySelectorAll('.sm-btn-oc').forEach((btn) => {
      btn.addEventListener('click', () => {
        openOptionChainModal(btn.dataset.sym);
      });
    });
  }

  function renderHtfPbMonitor(data) {
    if (!data || !data.ok) return;
    state.htfPbLastData = data;
    const sum = data.summary || {};
    const statsEl = document.getElementById('htf-pb-stats');
    if (statsEl) {
      statsEl.textContent = `${sum.confirmed || 0} Confirmed (${sum.h10 || 0} 1R · ${sum.hsl || 0} SL)`;
    }
    const rows = (data.items || []).filter((r) => r.stage === 'PULLBACK_CONFIRMED');

    const tbody = document.getElementById('htf-pb-tbody');
    if (!tbody) return;
    if (!rows.length) {
      tbody.innerHTML = '<tr><td colspan="9" class="muted">No stocks in this HTF stage for the selected date.</td></tr>';
      return;
    }
    tbody.innerHTML = rows.map((r) => {
      const stageBadge = r.stage === 'PULLBACK_CONFIRMED'
        ? '<span class="badge tag-long">✅ CONFIRMED</span>'
        : (r.stage === 'ARMED' ? '<span class="badge">⏳ ARMED</span>' : '<span class="badge">👀 MONITORING</span>');
      const sigBadge = r.direction === 'LONG'
        ? `<span class="badge tag-long">${escapeHtml(r.mode)} · ${escapeHtml(r.signal)}</span>`
        : (r.direction === 'SHORT'
          ? `<span class="badge tag-short">${escapeHtml(r.mode)} · ${escapeHtml(r.signal)}</span>`
          : `<span class="muted">${escapeHtml(r.signal)}</span>`);
      const lvlTxt = r.target_1r > 0
        ? `E: ₹${Number(r.entry_price || 0).toFixed(2)} · SL: ${Number(r.stop_loss || 0).toFixed(2)}<br><span class="muted">1R: ${Number(r.target_1r).toFixed(2)} · 1.5R: ${Number(r.target_15r).toFixed(2)}</span>`
        : `LTP: ₹${Number(r.entry_price || 0).toFixed(2)}`;
      const charBadge = Number(r.char_ai_prob || 0) >= 55
        ? `<span class="badge tag-long" style="font-size:0.66rem;">🧠 AI ${r.char_ai_prob}%</span>`
        : (Number(r.char_ai_prob || 0) > 0 ? `<span class="badge" style="font-size:0.66rem;">AI ${r.char_ai_prob}%</span>` : '');
      const charTypeTxt = r.char_type ? `<br><span class="muted" style="font-size:0.68rem;">${escapeHtml(r.char_type)}</span>` : '';
      const oiBiasBadge = r.opt_oi_bias === 'BULLISH_OI'
        ? ' <span class="badge tag-long" style="font-size:0.64rem;">🟢 OI Bull</span>'
        : (r.opt_oi_bias === 'BEARISH_OI' ? ' <span class="badge tag-short" style="font-size:0.64rem;">🔴 OI Bear</span>' : '');
      return `
        <tr>
          <td class="mono">${escapeHtml(r.trigger_time)}</td>
          <td><strong>${escapeHtml(r.symbol)}</strong> <span class="sector-pill">${escapeHtml(r.sector)}</span>${charTypeTxt}</td>
          <td>${stageBadge} ${charBadge}${oiBiasBadge}</td>
          <td>${sigBadge}</td>
          <td class="mono">${escapeHtml(r.level_name)} (₹${Number(r.level_price || 0).toFixed(2)})</td>
          <td class="mono">${r.rvol}x</td>
          <td class="mono" style="font-size:0.78rem;">${lvlTxt}</td>
          <td><strong>${escapeHtml(r.outcome_label)}</strong></td>
          <td>
            <div class="row-actions" style="gap:0.25rem;">
              <button type="button" class="btn btn-sm htf-pb-ch" data-sym="${escapeHtml(r.symbol)}" data-dir="${escapeHtml(r.direction)}" data-ep="${r.entry_price}" data-sl="${r.stop_loss}" data-t1="${r.target_1r}" data-t2="${r.target_15r}" title="Chart">📊</button>
              <button type="button" class="btn btn-sm htf-pb-oc" data-sym="${escapeHtml(r.symbol)}" title="Option Chain">⛓</button>
            </div>
          </td>
        </tr>
      `;
    }).join('');

    tbody.querySelectorAll('.htf-pb-ch').forEach((btn) => {
      btn.addEventListener('click', () => {
        openChartModal(btn.dataset.sym, '5m', {
          symbol: btn.dataset.sym,
          direction: btn.dataset.dir,
          entry_price: Number(btn.dataset.ep || 0),
          stop_loss: Number(btn.dataset.sl || 0),
          target_1: Number(btn.dataset.t1 || 0),
          target_2: Number(btn.dataset.t2 || 0),
          playbook: 'HTF_PULLBACK_CONFIRM',
        });
      });
    });
    tbody.querySelectorAll('.htf-pb-oc').forEach((btn) => {
      btn.addEventListener('click', () => openOptionChainModal(btn.dataset.sym));
    });
  }

  async function loadHtfPbMonitor(explicitDate = null) {
    const qs = new URLSearchParams();
    if (explicitDate) qs.set('trade_date', explicitDate);
    const data = await api(`/api/liquidity/htf-monitor?${qs.toString()}`);
    renderHtfPbMonitor(data);
  }

  async function loadSmartMoneyRadar(explicitDate = null) {
    const qs = new URLSearchParams();
    if (explicitDate) qs.set('trade_date', explicitDate);
    const data = await api(`/api/smart-money/radar?${qs.toString()}`);
    renderSmartMoneyRadar(data);
  }

  async function loadSectorPulseRadar(explicitDate = null) {
    const qs = new URLSearchParams();
    if (explicitDate) qs.set('trade_date', explicitDate);
    const data = await api(`/api/sector-pulse/radar?${qs.toString()}`);
    renderSectorPulse(data);
  }

  function wireEvents() {
    document.getElementById('htf-pb-stage-filter')?.addEventListener('change', () => {
      if (state.htfPbLastData) renderHtfPbMonitor(state.htfPbLastData);
    });
    document.getElementById('btn-scan').addEventListener('click', async () => {
      const btn = document.getElementById('btn-scan');
      btn.disabled = true;
      btn.textContent = 'Scanning...';
      try {
        const res = await api('/api/scan', { method: 'POST', body: JSON.stringify({}) });
        toast(`Scanned ${res.scanned_count} F&O stocks → ${res.setups_count} ranked setups`);
        await Promise.all([loadWatchlist(), loadLiveMomentum(), loadPortfolio()]);
      } catch (err) {
        toast(err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = 'Run Scan';
      }
    });

    ['filter-playbook', 'filter-style', 'filter-dir', 'filter-grade'].forEach((id) => {
      document.getElementById(id)?.addEventListener('change', loadSetups);
    });

    document.getElementById('btn-jump-rank1')?.addEventListener('click', () => {
      if (state.setups.length > 0) {
        const top = state.setups[0];
        openChartModal(top.symbol, top.style === 'SWING' ? '1h' : '15m', top);
        toast(`Inspecting #${top.rank || 1} Pick: ${top.symbol} (${top.direction})`);
      }
    });

    document.getElementById('watchlist-date-select')?.addEventListener('change', (e) => {
      loadWatchlist(e.target.value);
    });
    document.getElementById('watchlist-bias-filter')?.addEventListener('change', () => {
      loadWatchlist();
    });
    document.getElementById('btn-build-watchlist')?.addEventListener('click', async () => {
      const btn = document.getElementById('btn-build-watchlist');
      btn.disabled = true;
      try {
        const res = await api('/api/watchlist/build', { method: 'POST' });
        toast(`Built ${res.target_date} watchlist (${res.total} ranked picks)`);
        await loadWatchlist(res.target_date || '');
      } catch (err) {
        toast(err.message);
      } finally {
        btn.disabled = false;
      }
    });
    document.getElementById('btn-copy-watchlist')?.addEventListener('click', (e) => {
      copyWatchlistSymbols(e.currentTarget);
    });
    document.getElementById('live-mom-bias-filter')?.addEventListener('change', () => {
      loadLiveMomentum(false);
    });
    document.getElementById('btn-refresh-live-momentum')?.addEventListener('click', async () => {
      const btn = document.getElementById('btn-refresh-live-momentum');
      btn.disabled = true;
      btn.textContent = 'Refreshing...';
      try {
        await loadLiveMomentum(true);
        toast(`Live Momentum Board updated (${state.liveMomentum.length} confirmed)`);
      } catch (err) {
        toast(err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = 'Refresh Live Momentum';
      }
    });

    document.querySelectorAll('.tf-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        if (state.selectedSymbol) {
          loadChart(state.selectedSymbol, btn.dataset.tf, state.selectedSetup);
        }
      });
    });

    const chartDlg = document.getElementById('chart-dialog');
    document.getElementById('close-chart-btn')?.addEventListener('click', () => {
      chartDlg?.close();
    });

    const chartToolbar = document.querySelector('.chart-toolbar');
    const layerBtns = Array.from(document.querySelectorAll('.layer-btn[data-layer]'));
    layerBtns.forEach((btn) => {
      btn.setAttribute('aria-pressed', String(Boolean(state.chartLayers[btn.dataset.layer])));
      btn.addEventListener('click', () => {
        const key = btn.dataset.layer;
        if (!key) return;
        state.chartLayers[key] = !state.chartLayers[key];
        btn.setAttribute('aria-pressed', String(state.chartLayers[key]));
        renderChartOverlays();
      });
    });

    document.getElementById('btn-chart-fit')?.addEventListener('click', () => {
      resizeChart();
      state.chart?.timeScale().fitContent();
    });

    if (chartToolbar && !('focusGroup' in HTMLElement.prototype)) {
      const tbItems = Array.from(chartToolbar.querySelectorAll('button'));
      tbItems.forEach((b, i) => (b.tabIndex = i ? -1 : 0));
      chartToolbar.addEventListener('focusin', ({ target }) => {
        if (tbItems.includes(target)) {
          tbItems.forEach((b) => (b.tabIndex = b === target ? 0 : -1));
        }
      });
      chartToolbar.addEventListener('keydown', (e) => {
        const idx = tbItems.indexOf(document.activeElement);
        if (idx === -1) return;
        const rtl = getComputedStyle(chartToolbar).direction === 'rtl';
        const steps = { ArrowRight: rtl ? -1 : 1, ArrowLeft: rtl ? 1 : -1 };
        let nextIdx = null;
        if (e.key in steps) {
          nextIdx = (idx + steps[e.key] + tbItems.length) % tbItems.length;
        } else if (e.key === 'Home') {
          nextIdx = 0;
        } else if (e.key === 'End') {
          nextIdx = tbItems.length - 1;
        }
        if (nextIdx !== null) {
          e.preventDefault();
          tbItems[nextIdx].focus();
        }
      });
    }

    // Settings dialog
    const settingsDlg = document.getElementById('settings-dialog');
    document.getElementById('btn-open-settings').addEventListener('click', () => settingsDlg.showModal());
    document.getElementById('close-settings-btn').addEventListener('click', () => settingsDlg.close());

    // Quick Token Popup Dialog & Banner
    const quickTokenDlg = document.getElementById('quick-token-dialog');
    document.getElementById('btn-quick-token-popup')?.addEventListener('click', () => quickTokenDlg?.showModal());
    document.getElementById('dhan-status-pill')?.addEventListener('click', () => quickTokenDlg?.showModal());
    document.getElementById('close-quick-token-btn')?.addEventListener('click', () => quickTokenDlg?.close());
    document.getElementById('cancel-quick-token-btn')?.addEventListener('click', () => quickTokenDlg?.close());

    document.getElementById('btn-save-quick-token')?.addEventListener('click', async () => {
      const btn = document.getElementById('btn-save-quick-token');
      const client_id = document.getElementById('quick-client-id').value.trim();
      const access_token = document.getElementById('quick-access-token').value.trim();
      if (!access_token) {
        toast('Please paste your fresh Dhan 24h access token');
        return;
      }
      btn.disabled = true;
      btn.textContent = 'Activating...';
      try {
        const res = await api('/api/dhan/auth/update-token', {
          method: 'POST',
          body: JSON.stringify({ client_id, access_token }),
        });
        await refreshHealth();
        if (res.auth?.connected) {
          toast('Connected to Live Dhan! Ticks are streaming.');
          quickTokenDlg?.close();
          const b = document.getElementById('token-expired-banner');
          if (b) b.hidden = true;
          document.getElementById('quick-access-token').value = '';
        } else {
          toast(`Token saved! Auth check: ${res.auth?.error || 'Updated'}`);
          quickTokenDlg?.close();
        }
      } catch (err) {
        toast(err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = 'Save & Activate Immediately';
      }
    });

    document.getElementById('btn-save-dhan-token').addEventListener('click', async () => {
      try {
        const client_id = document.getElementById('cfg-client-id').value.trim();
        const access_token = document.getElementById('cfg-access-token').value.trim();
        const res = await api('/api/dhan/auth/update-token', {
          method: 'POST',
          body: JSON.stringify({ client_id, access_token }),
        });
        await refreshHealth();
        if (res.auth?.connected) {
          toast('Connected to DhanHQ v2 Live Data!');
          settingsDlg.close();
        } else {
          toast(`Auth error: ${res.auth?.error || 'Invalid token'}`);
        }
      } catch (err) {
        toast(err.message);
      }
    });

    document.getElementById('btn-gen-consent').addEventListener('click', async () => {
      try {
        const client_id = document.getElementById('cfg-client-id').value.trim();
        const app_id = document.getElementById('cfg-app-id').value.trim();
        const app_secret = document.getElementById('cfg-app-secret').value.trim();
        const res = await api('/api/dhan/auth/generate-consent', {
          method: 'POST',
          body: JSON.stringify({ client_id, app_id, app_secret }),
        });
        const box = document.getElementById('consent-link-box');
        box.hidden = false;
        box.innerHTML = `Open Dhan Login: <a href="${res.loginUrl}" target="_blank" rel="noopener">${res.loginUrl}</a> (if redirect URL is http://127.0.0.1:8000/dhan/callback, it activates automatically; otherwise paste tokenId below)`;
      } catch (err) {
        toast(err.message);
      }
    });

    document.getElementById('btn-consume-consent').addEventListener('click', async () => {
      try {
        const token_id = document.getElementById('cfg-token-id').value.trim();
        const app_id = document.getElementById('cfg-app-id').value.trim();
        const app_secret = document.getElementById('cfg-app-secret').value.trim();
        const res = await api('/api/dhan/auth/consume-consent', {
          method: 'POST',
          body: JSON.stringify({ token_id, app_id, app_secret }),
        });
        await refreshHealth();
        toast(res.auth?.connected ? 'Dhan token activated!' : 'Check Dhan credentials');
      } catch (err) {
        toast(err.message);
      }
    });

    document.getElementById('btn-save-risk').addEventListener('click', async () => {
      try {
        await api('/api/settings/risk', {
          method: 'POST',
          body: JSON.stringify({
            risk_per_trade_inr: Number(document.getElementById('cfg-risk-inr').value),
            min_rr_ratio: Number(document.getElementById('cfg-min-rr').value),
            max_sl_pct_intraday: Number(document.getElementById('cfg-max-sl-intra').value),
            max_sl_pct_swing: Number(document.getElementById('cfg-max-sl-swing').value),
            auto_paper_trade: document.getElementById('cfg-auto-paper').checked,
          }),
        });
        toast('Risk rules updated. Run Scan to apply to setups.');
        await loadPortfolio();
      } catch (err) {
        toast(err.message);
      }
    });

    // Order dialog
    const orderDlg = document.getElementById('order-dialog');
    document.getElementById('close-order-btn').addEventListener('click', () => orderDlg.close());
    document.getElementById('cancel-order-btn').addEventListener('click', () => orderDlg.close());
    document.getElementById('btn-custom-paper').addEventListener('click', () => {
      document.getElementById('ord-setup-id').value = '';
      document.getElementById('ord-symbol').value = state.selectedSymbol || 'RELIANCE';
      document.getElementById('ord-qty').value = 10;
      orderDlg.showModal();
    });
    ['ord-entry', 'ord-sl', 'ord-tp2', 'ord-qty'].forEach((id) => {
      document.getElementById(id).addEventListener('input', updateOrderPreview);
    });

    document.getElementById('order-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      try {
        await api('/api/paper/open', {
          method: 'POST',
          body: JSON.stringify({
            setup_id: document.getElementById('ord-setup-id').value || null,
            symbol: document.getElementById('ord-symbol').value.trim(),
            style: document.getElementById('ord-style').value,
            direction: document.getElementById('ord-direction').value,
            qty: Number(document.getElementById('ord-qty').value),
            entry_price: Number(document.getElementById('ord-entry').value),
            stop_loss: Number(document.getElementById('ord-sl').value),
            tp1: Number(document.getElementById('ord-tp1').value),
            tp2: Number(document.getElementById('ord-tp2').value),
          }),
        });
        orderDlg.close();
        toast('Paper trade opened!');
        await loadPortfolio();
      } catch (err) {
        toast(err.message);
      }
    });

    document.getElementById('btn-refresh-mtm').addEventListener('click', async () => {
      const res = await api('/api/paper/refresh-mtm', { method: 'POST' });
      renderPortfolioData(res.portfolio, res.positions, null);
      if (res.events?.length) {
        toast(`Triggered: ${res.events.map((ev) => `${ev.symbol} ${ev.event}`).join(', ')}`);
        await loadPortfolio();
      } else {
        toast('MTM refreshed');
      }
    });

    document.getElementById('btn-reset-paper').addEventListener('click', async () => {
      await api('/api/paper/reset', { method: 'POST' });
      toast('Paper account reset to initial capital');
      await loadPortfolio();
    });

    document.getElementById('universe-search').addEventListener('input', (e) => {
      loadUniverse(e.target.value);
    });

    document.getElementById('btn-sync-universe').addEventListener('click', async () => {
      const res = await api('/api/universe/sync', { method: 'POST' });
      toast(`Synced ${res.total} NSE F&O stocks`);
      loadUniverse();
    });

    // Live Alerts & Option Chain Controls
    document.getElementById('close-oc-btn')?.addEventListener('click', () => {
      document.getElementById('option-chain-dialog')?.close();
    });

    document.getElementById('btn-toggle-sound')?.addEventListener('click', () => {
      state.soundEnabled = !state.soundEnabled;
      const stateEl = document.getElementById('sound-state');
      const iconEl = document.getElementById('sound-icon');
      if (stateEl) stateEl.textContent = state.soundEnabled ? 'ON' : 'OFF';
      if (iconEl) iconEl.textContent = state.soundEnabled ? '🔔' : '🔕';
      toast(`Audio Alert Chime: ${state.soundEnabled ? 'Enabled' : 'Muted'}`);
      if (state.soundEnabled) playAlertChime();
    });

    document.getElementById('alerts-event-filter')?.addEventListener('change', () => {
      loadLiveAlerts();
    });

    document.getElementById('alerts-symbol-search')?.addEventListener('input', () => {
      loadLiveAlerts();
    });

    document.getElementById('btn-refresh-alerts')?.addEventListener('click', async () => {
      const btn = document.getElementById('btn-refresh-alerts');
      btn.disabled = true;
      btn.textContent = 'Refreshing...';
      try {
        await loadLiveAlerts();
        toast(`Live Alerts updated (${state.liveAlerts.length} logged)`);
      } catch (err) {
        toast(err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = 'Refresh Alerts';
      }
    });

    document.getElementById('alerts-date-select')?.addEventListener('change', (e) => {
      state.userSelectedAlertsDate = e.target.value;
      loadLiveAlerts(e.target.value).catch((err) => toast(err.message));
    });

    // HTF Liquidity Radar Controls
    document.getElementById('liquidity-date-select')?.addEventListener('change', (e) => {
      state.userSelectedLiquidityDate = e.target.value;
      loadLiquidityRadar(e.target.value).catch((err) => toast(err.message));
    });

    document.getElementById('liquidity-status-filter')?.addEventListener('change', () => {
      loadLiquidityRadar(state.userSelectedLiquidityDate).catch((err) => toast(err.message));
    });

    document.getElementById('liquidity-ai-filter')?.addEventListener('change', () => {
      loadLiquidityRadar(state.userSelectedLiquidityDate).catch((err) => toast(err.message));
    });

    document.getElementById('btn-refresh-liquidity')?.addEventListener('click', async () => {
      const btn = document.getElementById('btn-refresh-liquidity');
      btn.disabled = true;
      btn.textContent = 'Scanning...';
      try {
        state.liqCache = {};
        await loadLiquidityRadar(state.userSelectedLiquidityDate);
        toast('Liquidity Radar updated');
      } catch (err) {
        toast(err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = 'Refresh Radar';
      }
    });

    // 360 AI Confluence Radar Controls
    document.getElementById('ai-grade-filter')?.addEventListener('change', () => {
      loadAiConfluenceRadar(state.userSelectedAiDate).catch((err) => toast(err.message));
    });

    document.getElementById('ai-date-select')?.addEventListener('change', (e) => {
      state.userSelectedAiDate = e.target.value;
      loadAiConfluenceRadar(e.target.value).catch((err) => toast(err.message));
    });

    document.getElementById('btn-refresh-ai')?.addEventListener('click', async () => {
      const btn = document.getElementById('btn-refresh-ai');
      btn.disabled = true;
      btn.textContent = 'Analyzing...';
      try {
        await loadAiConfluenceRadar(state.userSelectedAiDate, true);
        toast('360° AI Confluence Radar updated');
      } catch (err) {
        toast(err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = 'Refresh AI';
      }
    });

    // TradeFinder R-Factor Controls
    document.getElementById('tf-dir-filter')?.addEventListener('change', () => {
      loadTradeFinderRadar(state.userSelectedTfDate).catch((err) => toast(err.message));
    });
    document.getElementById('tf-date-select')?.addEventListener('change', (e) => {
      state.userSelectedTfDate = e.target.value;
      loadTradeFinderRadar(e.target.value).catch((err) => toast(err.message));
      loadSectorPulseRadar(e.target.value).catch((err) => toast(err.message));
    });
    document.querySelectorAll('#tf-filter-bar .tf-filter-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        document.querySelectorAll('#tf-filter-bar .tf-filter-btn').forEach((b) => b.classList.remove('active'));
        btn.classList.add('active');
        state.tfCardFilter = btn.getAttribute('data-tf-filter') || 'ALL';
        if (state.tfLastData) _renderTfFusionScanner(state.tfLastData);
      });
    });
    document.getElementById('btn-refresh-tf')?.addEventListener('click', async () => {
      const btn = document.getElementById('btn-refresh-tf');
      btn.disabled = true;
      btn.textContent = 'Scanning...';
      try {
        await Promise.all([
          loadTradeFinderRadar(state.userSelectedTfDate),
          loadSectorPulseRadar(state.userSelectedTfDate),
        ]);
        toast('TradeFinder & Sector Pulse updated');
      } catch (err) {
        toast(err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = 'Refresh TF';
      }
    });

    // OrderBlock.com 5m OB Controls
    document.getElementById('ob-dir-filter')?.addEventListener('change', () => {
      loadOrderBlockRadar(state.userSelectedObDate).catch((err) => toast(err.message));
    });
    document.getElementById('ob-date-select')?.addEventListener('change', (e) => {
      state.userSelectedObDate = e.target.value;
      loadOrderBlockRadar(e.target.value).catch((err) => toast(err.message));
    });
    document.getElementById('btn-refresh-ob')?.addEventListener('click', async () => {
      const btn = document.getElementById('btn-refresh-ob');
      btn.disabled = true;
      btn.textContent = 'Scanning...';
      try {
        await loadOrderBlockRadar(state.userSelectedObDate);
        toast('OrderBlock 5m Top 10 updated');
      } catch (err) {
        toast(err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = 'Refresh OB';
      }
    });

    // 3D Coil Radar Controls
    document.getElementById('coil-date-select')?.addEventListener('change', (e) => {
      state.userSelectedCoilDate = e.target.value;
      loadCoilRadar(e.target.value).catch((err) => toast(err.message));
    });
    document.getElementById('coil-streak-filter')?.addEventListener('change', () => {
      if (state.coilLastData) renderCoilRadar(state.coilLastData);
    });
    document.getElementById('coil-clean-only')?.addEventListener('change', () => {
      if (state.coilLastData) renderCoilRadar(state.coilLastData);
    });
    document.getElementById('btn-refresh-coil')?.addEventListener('click', async () => {
      const btn = document.getElementById('btn-refresh-coil');
      btn.disabled = true;
      btn.textContent = 'Scanning...';
      try {
        await loadCoilRadar(state.userSelectedCoilDate);
        toast('3D Coil Radar updated');
      } catch (err) {
        toast(err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = '↻ Refresh Coil';
      }
    });

    // Smart Money Radar Controls
    document.getElementById('sm-date-select')?.addEventListener('change', (e) => {
      state.userSelectedSmDate = e.target.value;
      loadSmartMoneyRadar(e.target.value).catch((err) => toast(err.message));
    });
    document.getElementById('sm-mode-filter')?.addEventListener('change', () => {
      if (state.smLastData) renderSmartMoneyRadar(state.smLastData);
    });
    document.getElementById('sm-sec-only')?.addEventListener('change', () => {
      if (state.smLastData) renderSmartMoneyRadar(state.smLastData);
    });
    document.getElementById('btn-refresh-sm')?.addEventListener('click', async () => {
      const btn = document.getElementById('btn-refresh-sm');
      btn.disabled = true;
      btn.textContent = 'Scanning...';
      try {
        await loadSmartMoneyRadar(state.userSelectedSmDate);
        toast('Smart Money Radar updated');
      } catch (err) {
        toast(err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = '↻ Refresh';
      }
    });
  }

  async function boot() {
    // Theme selector (wired immediately before async API calls)
    const themeSel = document.getElementById('theme-select');
    const savedTheme = localStorage.getItem('smc_theme') || 'light-grey-blue';
    document.documentElement.setAttribute('data-theme', savedTheme);
    if (themeSel) {
      themeSel.value = savedTheme;
      themeSel.addEventListener('change', () => {
        const nextTheme = themeSel.value || 'light-grey-blue';
        document.documentElement.setAttribute('data-theme', nextTheme);
        localStorage.setItem('smc_theme', nextTheme);
      });
    }

    initTabs();
    initDialogs();
    initSortableTable('ideas-table', 'ideas-sort-status');
    initSortableTable('watchlist-table', 'watchlist-sort-status');
    initSortableTable('live-momentum-table', 'live-momentum-sort-status');
    initSortableTable('live-alerts-table', 'live-alerts-sort-status');
    initSortableTable('trades-table', 'trades-sort-status');
    initSortableTable('liquidity-table', 'liquidity-sort-status');
    initSortableTable('ai-table', 'ai-sort-status');
    initSortableTable('tf-table', 'tf-sort-status');
    wireEvents();

    await Promise.allSettled([
      refreshHealth(),
      loadWatchlist(),
      loadLiveMomentum(),
      loadLiquidityRadar(),
      loadAiConfluenceRadar(),
      loadTradeFinderRadar(),
      loadSectorPulseRadar(),
      loadCoilRadar(),
      loadSmartMoneyRadar(),
      loadPortfolio(),
      loadUniverse(),
    ]);

    // Periodic Live All-Tab Auto-Refresher (every 15 seconds during active viewing)
    setInterval(async () => {
      if (document.visibilityState === 'hidden') return;
      try {
        const tasks = [refreshHealth()];
        const liqSel = document.getElementById('liquidity-date-select');
        const liqDef = liqSel?.options[0]?.value;
        if (!liqSel || !liqSel.value || liqSel.value === liqDef || !state.userSelectedLiquidityDate) {
          tasks.push(loadLiquidityRadar(), loadAiConfluenceRadar());
        }
        if (!state.userSelectedTfDate) {
          tasks.push(loadTradeFinderRadar(), loadSectorPulseRadar());
        }
        if (!state.userSelectedCoilDate) {
          tasks.push(loadCoilRadar());
        }
        if (!state.userSelectedSmDate) {
          tasks.push(loadSmartMoneyRadar());
        }
        await Promise.allSettled(tasks);
      } catch {
        // silent background check
      }
    }, 15000);

    // Auto refresh MTM when positions exist
    setInterval(async () => {
      if (state.positions.length > 0) {
        try {
          const res = await api('/api/paper/refresh-mtm', { method: 'POST' });
          renderPortfolioData(res.portfolio, res.positions, res.events?.length ? undefined : null);
          if (res.events?.length) {
            toast(`Execution: ${res.events.map((e) => `${e.symbol} ${e.event}`).join(', ')}`);
            await loadPortfolio();
          }
        } catch {
          // silent background tick
        }
      }
    }, 8000);
  }

  document.addEventListener('DOMContentLoaded', boot);
})();
