// 创业板 / 红利低波 比值轮动策略前端控制逻辑
let srData = null;
let fullHistorySeries = null;
let currentRange = 'all';
let chartPoints = [];

document.addEventListener('DOMContentLoaded', () => {
  initDatePicker();
  initRangeButtons();
  initChartInteractions();
  observeThemeChanges();
  loadStrategyData(null);
});

function initDatePicker() {
  const dateInput = document.getElementById('historyDateInput');
  const resetBtn = document.getElementById('btnResetDate');
  if (!dateInput) return;

  const today = new Date();
  const yyyy = today.getFullYear();
  const mm = String(today.getMonth() + 1).padStart(2, '0');
  const dd = String(today.getDate()).padStart(2, '0');
  dateInput.max = `${yyyy}-${mm}-${dd}`;

  dateInput.addEventListener('change', (e) => {
    const selected = e.target.value;
    if (!selected) {
      if (resetBtn) resetBtn.style.display = 'none';
      loadStrategyData(null);
    } else {
      if (resetBtn) resetBtn.style.display = 'inline-block';
      loadStrategyData(selected);
    }
  });

  if (resetBtn) {
    resetBtn.addEventListener('click', () => {
      dateInput.value = '';
      resetBtn.style.display = 'none';
      loadStrategyData(null);
    });
  }
}

function initRangeButtons() {
  const container = document.getElementById('chartRangeFilters');
  if (!container) return;
  const buttons = container.querySelectorAll('.filter-btn');
  buttons.forEach(btn => {
    btn.addEventListener('click', () => {
      buttons.forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      currentRange = btn.dataset.range || 'all';
      renderChart();
    });
  });
}

function observeThemeChanges() {
  const observer = new MutationObserver(() => {
    if (srData) renderChart();
  });
  observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  window.addEventListener('resize', () => {
    if (srData) renderChart();
  });
}

function normalizeSeries(rawSeries) {
  if (!Array.isArray(rawSeries)) return [];
  return rawSeries.map(item => {
    if (Array.isArray(item)) {
      return {
        date: item[0],
        ratio: Number(item[1]),
        cyb: Number(item[2]),
        hl: Number(item[3]),
        holding: item[4] || null,
      };
    }
    return {
      date: item.date,
      ratio: Number(item.ratio),
      cyb: Number(item.cyb),
      hl: Number(item.hl),
      holding: item.holding || null,
    };
  });
}

async function loadStrategyData(targetDate) {
  const updateTimeEl = document.getElementById('updateTime');
  const url = targetDate
    ? `data/history/style_rotation_data_${targetDate}.json?_t=${Date.now()}`
    : `data/style_rotation_data.json?_t=${Date.now()}`;

  try {
    const resp = await fetch(url);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    srData = data;

    if (!targetDate && Array.isArray(data.history_series) && data.history_series.length > 0) {
      fullHistorySeries = normalizeSeries(data.history_series);
    } else if (!fullHistorySeries) {
      try {
        const mainResp = await fetch(`data/style_rotation_data.json?_t=${Date.now()}`);
        if (mainResp.ok) {
          const mainData = await mainResp.json();
          if (Array.isArray(mainData.history_series)) {
            fullHistorySeries = normalizeSeries(mainData.history_series);
          }
        }
      } catch (_) {}
    }

    if (updateTimeEl) {
      updateTimeEl.innerHTML = `✅ 数据基准日: <strong style="color:var(--text-primary)">${data.data_date || targetDate || '最新'}</strong> · 更新时间：${data.update_time || '--'}`;
    }

    renderPage();
  } catch (err) {
    console.error('加载创红轮动数据失败:', err);
    if (updateTimeEl) {
      updateTimeEl.innerHTML = `❌ 加载失败：未找到 ${targetDate || '最新'} 数据归档`;
    }
    showErrorState(targetDate ? `未找到 ${targetDate} 的历史归档数据（可能为非交易日或尚未生成）。` : '暂无策略数据，请等待自动更新或手动运行策略脚本。');
  }
}

function getEastMoneyUrl(code) {
  if (!code) return '#';
  const c = String(code).trim().toUpperCase();
  if (c === 'H30269') {
    return 'https://quote.eastmoney.com/zz/2.H30269.html';
  }
  const clean = c.toLowerCase().replace(/^(sh|sz|bj)/, '');
  const prefix = (clean.startsWith('6') || clean.startsWith('5') || clean.startsWith('9')) ? 'sh' : 'sz';
  return `https://quote.eastmoney.com/${prefix}${clean}.html`;
}

function formatPct(val) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return { text: '--', color: 'inherit' };
  const n = Number(val);
  const sign = n > 0 ? '+' : '';
  const color = n > 0 ? '#e03c3c' : (n < 0 ? '#07c160' : 'inherit');
  return { text: `${sign}${n.toFixed(2)}%`, color };
}

function renderPage() {
  if (!srData) return;
  renderDecisionCard();
  renderRatioCard();
  renderBacktestCards();
  renderChart();
  renderAssetsTable();
  renderSwitchesTable();
}

function renderDecisionCard() {
  const card = document.getElementById('decisionCard');
  if (!card || !srData.current) return;

  const curr = srData.current;
  const isCyb = curr.holding_code === '159915';
  const isHl = curr.holding_code === '512890';

  card.classList.remove('card-cyb', 'card-hl');
  if (isCyb) card.classList.add('card-cyb');
  else if (isHl) card.classList.add('card-hl');

  let badgeClass = 'signal-empty';
  let badgeText = '⚪ 观望等待';
  if (curr.is_switch) {
    badgeClass = isCyb ? 'signal-buy' : 'signal-hl';
    badgeText = '🚨 触发全仓切换';
  } else if (curr.zone === 'BUY_159915') {
    badgeClass = 'signal-buy';
    badgeText = '🟢 低估区 · 全仓创业板';
  } else if (curr.zone === 'BUY_512890') {
    badgeClass = 'signal-hl';
    badgeText = '🛡️ 过热区 · 全仓红利低波';
  } else if (curr.holding_code) {
    badgeClass = 'signal-hold';
    badgeText = '★ 缓冲持有区';
  }

  let targetNameHtml = '现金观望 <span class="target-asset-code">等待首次触发</span>';
  let targetPriceHtml = '--';
  let targetChgHtml = '';
  let lastTrigHtml = '暂未触发历史切换信号';

  if (curr.holding_code) {
    const url = getEastMoneyUrl(curr.holding_code);
    targetNameHtml = `<a href="${url}" target="_blank" rel="noopener noreferrer" class="stock-link">${curr.holding_name}</a><span class="target-asset-code">${curr.holding_code}</span>`;
    targetPriceHtml = curr.holding_price != null ? `${Number(curr.holding_price).toFixed(3)} 元` : '--';
    const chg = formatPct(curr.holding_change_pct);
    targetChgHtml = `<div class="target-asset-chg" style="color:${chg.color}">今日 ${chg.text}</div>`;
  }

  if (curr.last_trigger) {
    const lt = curr.last_trigger;
    const daysText = lt.holding_days === 0 ? '今日触发' : `已持有 ${lt.holding_days} 天`;
    lastTrigHtml = `上次触发：${lt.date}（x = ${Number(lt.ratio).toFixed(4)}）· ${daysText}`;
  }

  card.innerHTML = `
    <div class="signal-status-box">
      <span class="signal-badge ${badgeClass}">${badgeText}</span>
      <span class="signal-title-text">${curr.action || '策略待机'}</span>
    </div>
    <p class="signal-desc-text">${curr.signal_desc || ''}</p>
    <div class="target-asset-card">
      <div>
        <span class="target-asset-label">当前策略推荐全仓标的</span>
        <div class="target-asset-name">${targetNameHtml}</div>
        <div class="target-asset-sub">${lastTrigHtml}</div>
      </div>
      <div>
        <div class="target-asset-price">${targetPriceHtml}</div>
        ${targetChgHtml}
      </div>
    </div>
  `;
}

function renderRatioCard() {
  const curr = srData.current;
  const th = srData.thresholds;
  if (!curr || !th) return;

  const ratioValEl = document.getElementById('ratioValue');
  const ratioFormulaEl = document.getElementById('ratioFormula');
  const rankChipEl = document.getElementById('ratioPercentile');

  if (ratioValEl) {
    ratioValEl.textContent = Number(curr.ratio).toFixed(4);
    if (curr.ratio < th.low) ratioValEl.style.color = '#07c160';
    else if (curr.ratio > th.high) ratioValEl.style.color = '#e03c3c';
    else ratioValEl.style.color = 'var(--text-primary)';
  }
  if (ratioFormulaEl) {
    ratioFormulaEl.textContent = `${Number(curr.cyb_price).toFixed(2)} ÷ ${Number(curr.hl_price).toFixed(2)}`;
  }
  if (rankChipEl) {
    rankChipEl.textContent = `历史 ${curr.percentile_rank}% 分位 · [${curr.history_min_ratio} ~ ${curr.history_max_ratio}]`;
  }

  // 标尺范围固定为 [0.13, 0.45]，0.19 在 18.75%，0.34 在 65.625%
  const scaleMin = 0.13;
  const scaleMax = 0.45;
  const clamped = Math.max(scaleMin, Math.min(scaleMax, Number(curr.ratio)));
  const pointerPct = ((clamped - scaleMin) / (scaleMax - scaleMin)) * 100;
  const pointerEl = document.getElementById('gaugePointer');
  if (pointerEl) {
    pointerEl.style.left = `${pointerPct.toFixed(2)}%`;
  }

  const distLowPctEl = document.getElementById('distLowPct');
  const distLowDescEl = document.getElementById('distLowDesc');
  const distHighPctEl = document.getElementById('distHighPct');
  const distHighDescEl = document.getElementById('distHighDesc');

  if (curr.ratio < th.low) {
    distLowPctEl.textContent = '已触发 (< 0.19)';
    distLowDescEl.textContent = `当前低于阈值 ${Math.abs(th.diff_to_low).toFixed(4)}，已满足全仓 159915 条件`;
  } else {
    distLowPctEl.textContent = `${Number(th.pct_to_low).toFixed(2)}%`;
    distLowDescEl.textContent = `若红利低波不变，创业板需跌破 ${Number(th.cyb_trigger_low).toFixed(2)} 点`;
  }

  if (curr.ratio > th.high) {
    distHighPctEl.textContent = '已触发 (> 0.34)';
    distHighDescEl.textContent = `当前高于阈值 ${Math.abs(th.diff_to_high).toFixed(4)}，已满足全仓 512890 条件`;
  } else {
    distHighPctEl.textContent = `+${Number(th.pct_to_high).toFixed(2)}%`;
    distHighDescEl.textContent = `若红利低波不变，创业板需涨破 ${Number(th.cyb_trigger_high).toFixed(2)} 点`;
  }
}

function renderBacktestCards() {
  const bt = srData.backtest || {};
  const setTxt = (id, txt, color) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.textContent = txt;
    if (color) el.style.color = color;
  };

  if (bt.strategy_total_return_pct == null) return;

  const fmtSign = v => `${v > 0 ? '+' : ''}${Number(v).toFixed(2)}%`;
  setTxt('btTotalReturn', fmtSign(bt.strategy_total_return_pct), bt.strategy_total_return_pct >= 0 ? '#07c160' : '#e03c3c');
  setTxt('btDateRange', `${bt.start_date} ~ ${bt.end_date}`);
  setTxt('btCagr', fmtSign(bt.strategy_cagr_pct));
  setTxt('btMaxDd', `${Number(bt.strategy_max_drawdown_pct).toFixed(2)}%`);
  setTxt('btSwitchCount', `区间共触发调仓 ${bt.switch_count} 次`);
  setTxt('btCybBench', fmtSign(bt.etf_159915_return_pct), bt.etf_159915_return_pct >= 0 ? 'var(--text-primary)' : '#07c160');
  setTxt('btHlBench', fmtSign(bt.etf_512890_return_pct), bt.etf_512890_return_pct >= 0 ? 'var(--text-primary)' : '#07c160');
}

function getFilteredSeries() {
  let base = [];
  if (fullHistorySeries && fullHistorySeries.length > 0) {
    const maxDate = srData.data_date || '9999-12-31';
    base = fullHistorySeries.filter(pt => pt.date <= maxDate);
  } else if (Array.isArray(srData.history_series)) {
    base = normalizeSeries(srData.history_series);
  }

  if (base.length === 0 || currentRange === 'all') return base;

  const lastDate = new Date(base[base.length - 1].date + 'T00:00:00');
  const cutoff = new Date(lastDate);
  if (currentRange === '3m') cutoff.setMonth(cutoff.getMonth() - 3);
  else if (currentRange === '1y') cutoff.setFullYear(cutoff.getFullYear() - 1);
  else if (currentRange === '3y') cutoff.setFullYear(cutoff.getFullYear() - 3);

  const cutoffStr = cutoff.toISOString().slice(0, 10);
  const sliced = base.filter(pt => pt.date >= cutoffStr);
  return sliced.length >= 2 ? sliced : base;
}

function renderChart() {
  const canvas = document.getElementById('ratioChart');
  if (!canvas || !srData) return;

  const series = getFilteredSeries();
  const rect = canvas.parentElement.getBoundingClientRect();
  const width = Math.max(300, Math.floor(rect.width));
  const height = Math.max(240, Math.floor(rect.height));
  const dpr = window.devicePixelRatio || 1;

  canvas.width = width * dpr;
  canvas.height = height * dpr;
  canvas.style.width = `${width}px`;
  canvas.style.height = `${height}px`;

  const ctx = canvas.getContext('2d');
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, width, height);

  if (series.length < 2) {
    chartPoints = [];
    ctx.fillStyle = getComputedStyle(document.documentElement).getPropertyValue('--text-muted').trim() || '#888';
    ctx.font = '14px sans-serif';
    ctx.textAlign = 'center';
    ctx.fillText('暂无足够历史走势数据', width / 2, height / 2);
    return;
  }

  const cs = getComputedStyle(document.documentElement);
  const textMuted = cs.getPropertyValue('--text-muted').trim() || '#8888a0';
  const borderCol = cs.getPropertyValue('--border').trim() || '#e8e6e1';
  const accentCol = cs.getPropertyValue('--accent').trim() || '#e85d3a';

  const pad = { top: 20, right: 54, bottom: 32, left: 16 };
  const plotW = width - pad.left - pad.right;
  const plotH = height - pad.top - pad.bottom;

  const lowTh = (srData.thresholds && srData.thresholds.low) || 0.19;
  const highTh = (srData.thresholds && srData.thresholds.high) || 0.34;

  let minY = Math.min(lowTh - 0.02, ...series.map(d => d.ratio));
  let maxY = Math.max(highTh + 0.02, ...series.map(d => d.ratio));
  const ySpan = Math.max(0.05, maxY - minY);
  minY -= ySpan * 0.06;
  maxY += ySpan * 0.06;

  const xOf = idx => pad.left + (idx / (series.length - 1)) * plotW;
  const yOf = val => pad.top + ((maxY - val) / (maxY - minY)) * plotH;

  // 背景极端区域着淡色
  const yLow = yOf(lowTh);
  const yHigh = yOf(highTh);
  if (yHigh > pad.top) {
    ctx.fillStyle = 'rgba(224, 60, 60, 0.07)';
    ctx.fillRect(pad.left, pad.top, plotW, Math.min(plotH, yHigh - pad.top));
  }
  if (yLow < pad.top + plotH) {
    const startY = Math.max(pad.top, yLow);
    ctx.fillStyle = 'rgba(7, 193, 96, 0.08)';
    ctx.fillRect(pad.left, startY, plotW, pad.top + plotH - startY);
  }

  // 水平网格与右侧 Y 轴刻度
  ctx.font = '11px monospace';
  ctx.textAlign = 'left';
  ctx.textBaseline = 'middle';
  const gridSteps = 5;
  for (let i = 0; i <= gridSteps; i++) {
    const val = minY + ((maxY - minY) * i) / gridSteps;
    const y = yOf(val);
    ctx.strokeStyle = borderCol;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(pad.left, y);
    ctx.lineTo(pad.left + plotW, y);
    ctx.stroke();

    ctx.fillStyle = textMuted;
    ctx.fillText(val.toFixed(2), pad.left + plotW + 6, y);
  }

  // 阈值虚线：0.19 & 0.34
  const drawThresholdLine = (val, color, label) => {
    const y = yOf(val);
    ctx.save();
    ctx.setLineDash([6, 4]);
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    ctx.moveTo(pad.left, y);
    ctx.lineTo(pad.left + plotW, y);
    ctx.stroke();
    ctx.restore();

    ctx.fillStyle = color;
    ctx.font = 'bold 11px monospace';
    ctx.textAlign = 'left';
    ctx.fillText(label, pad.left + 6, y - 9);
  };
  drawThresholdLine(highTh, '#e03c3c', `0.34 (买512890)`);
  drawThresholdLine(lowTh, '#07c160', `0.19 (买159915)`);

  // 比值主曲线
  ctx.save();
  ctx.strokeStyle = accentCol;
  ctx.lineWidth = 2;
  ctx.lineJoin = 'round';
  ctx.beginPath();
  chartPoints = [];
  series.forEach((pt, idx) => {
    const x = xOf(idx);
    const y = yOf(pt.ratio);
    chartPoints.push({ x, y, data: pt });
    if (idx === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.stroke();
  ctx.restore();

  // 标记区间内的历史切换点
  const switchMap = new Map();
  (srData.switches || []).forEach(sw => switchMap.set(sw.date, sw));
  chartPoints.forEach(pt => {
    const sw = switchMap.get(pt.data.date);
    if (sw) {
      ctx.beginPath();
      ctx.arc(pt.x, pt.y, 5, 0, Math.PI * 2);
      ctx.fillStyle = sw.to_code === '159915' ? '#07c160' : '#e03c3c';
      ctx.fill();
      ctx.lineWidth = 2;
      ctx.strokeStyle = '#ffffff';
      ctx.stroke();
    }
  });

  // 底部 X 轴日期刻度
  ctx.fillStyle = textMuted;
  ctx.font = '11px monospace';
  ctx.textBaseline = 'top';
  const tickIndices = [0, Math.floor((series.length - 1) * 0.25), Math.floor((series.length - 1) * 0.5), Math.floor((series.length - 1) * 0.75), series.length - 1];
  const used = new Set();
  tickIndices.forEach((idx, pos) => {
    if (used.has(idx)) return;
    used.add(idx);
    const x = xOf(idx);
    ctx.textAlign = pos === 0 ? 'left' : (pos === tickIndices.length - 1 ? 'right' : 'center');
    ctx.fillText(series[idx].date, x, pad.top + plotH + 8);
  });
}

function initChartInteractions() {
  const canvas = document.getElementById('ratioChart');
  const tooltip = document.getElementById('chartTooltip');
  if (!canvas || !tooltip) return;

  const showAt = (clientX) => {
    if (!chartPoints.length) return;
    const rect = canvas.getBoundingClientRect();
    const mouseX = clientX - rect.left;

    let nearest = chartPoints[0];
    let minDist = Math.abs(mouseX - nearest.x);
    for (let i = 1; i < chartPoints.length; i++) {
      const dist = Math.abs(mouseX - chartPoints[i].x);
      if (dist < minDist) {
        minDist = dist;
        nearest = chartPoints[i];
      }
    }

    const d = nearest.data;
    const holdLabel = d.holding === '159915' ? '创业板 ETF (159915)' : (d.holding === '512890' ? '红利低波 ETF (512890)' : '观望期');
    tooltip.innerHTML = `
      <div style="font-weight:800;margin-bottom:4px;color:var(--text-primary)">${d.date}</div>
      <div>比值 x：<strong style="font-family:monospace;color:var(--accent)">${d.ratio.toFixed(4)}</strong></div>
      <div>创业板指：<strong>${d.cyb.toFixed(2)}</strong></div>
      <div>红利低波：<strong>${d.hl.toFixed(2)}</strong></div>
      <div style="margin-top:4px;font-size:0.74rem;color:var(--text-secondary)">状态：${holdLabel}</div>
    `;
    tooltip.style.display = 'block';

    const leftPos = nearest.x + 14 + 180 > rect.width ? nearest.x - 188 : nearest.x + 14;
    const topPos = Math.max(8, Math.min(rect.height - 115, nearest.y - 40));
    tooltip.style.left = `${leftPos}px`;
    tooltip.style.top = `${topPos}px`;
  };

  canvas.addEventListener('mousemove', e => showAt(e.clientX));
  canvas.addEventListener('touchmove', e => {
    if (e.touches && e.touches[0]) showAt(e.touches[0].clientX);
  }, { passive: true });
  canvas.addEventListener('mouseleave', () => { tooltip.style.display = 'none'; });
  canvas.addEventListener('touchend', () => { tooltip.style.display = 'none'; });
}

function renderAssetsTable() {
  const tbody = document.getElementById('assetsTableBody');
  if (!tbody) return;
  const assets = srData.assets || [];
  if (assets.length === 0) {
    tbody.innerHTML = `<tr><td colspan="10" style="text-align:center;padding:30px;color:var(--text-muted)">暂无标的数据</td></tr>`;
    return;
  }

  tbody.innerHTML = assets.map(item => {
    const decimals = item.kind === 'etf' ? 3 : 2;
    const c1 = formatPct(item.pct_1);
    const c5 = formatPct(item.pct_5);
    const c20 = formatPct(item.pct_20);
    const c60 = formatPct(item.pct_60);
    const rangeStr = `${Number(item.low_52w).toFixed(decimals)} ~ ${Number(item.high_52w).toFixed(decimals)}`;
    const url = getEastMoneyUrl(item.code);

    let statusBadge = `<span class="status-badge status-normal">${item.status}</span>`;
    if (item.is_target) {
      const cls = item.code === '159915' ? 'status-buy' : 'status-sell';
      statusBadge = `<span class="status-badge ${cls}">${item.status}</span>`;
    }

    return `
      <tr class="${item.is_target ? 'row-target' : ''}">
        <td style="font-family:monospace;color:var(--text-muted);">${item.code}</td>
        <td>
          <a href="${url}" target="_blank" rel="noopener noreferrer" class="stock-link">${item.name}</a>
        </td>
        <td style="color:var(--text-secondary);font-size:0.84rem;">${item.role}</td>
        <td style="text-align:right;font-family:monospace;font-weight:700;">${Number(item.price).toFixed(decimals)}</td>
        <td style="text-align:right;font-weight:600;color:${c1.color};">${c1.text}</td>
        <td style="text-align:right;color:${c5.color};">${c5.text}</td>
        <td style="text-align:right;color:${c20.color};">${c20.text}</td>
        <td style="text-align:right;color:${c60.color};">${c60.text}</td>
        <td style="text-align:right;font-family:monospace;font-size:0.82rem;color:var(--text-muted);">${rangeStr}</td>
        <td style="text-align:center;">
          <div>${statusBadge}</div>
          <div style="font-size:0.74rem;color:var(--text-muted);margin-top:3px;">${item.trigger_hint || ''}</div>
        </td>
      </tr>
    `;
  }).join('');
}

function renderSwitchesTable() {
  const tbody = document.getElementById('switchesTableBody');
  if (!tbody) return;
  const switches = srData.switches || [];
  if (switches.length === 0) {
    tbody.innerHTML = `<tr><td colspan="8" style="text-align:center;padding:30px;color:var(--text-muted)">截至当前日期暂无触发记录</td></tr>`;
    return;
  }

  tbody.innerHTML = switches.map(sw => {
    const isCyb = sw.to_code === '159915';
    const badgeCls = isCyb ? 'status-buy' : 'status-sell';
    const legRet = formatPct(sw.leg_return_pct);
    const priceText = sw.etf_price != null ? Number(sw.etf_price).toFixed(3) : '--';
    return `
      <tr>
        <td style="font-family:monospace;font-weight:600;">${sw.date}</td>
        <td style="text-align:right;font-family:monospace;font-weight:700;color:${isCyb ? '#07c160' : '#e03c3c'};">${Number(sw.ratio).toFixed(4)}</td>
        <td style="text-align:right;font-family:monospace;">${Number(sw.cyb_price).toFixed(2)}</td>
        <td style="text-align:right;font-family:monospace;">${Number(sw.hl_price).toFixed(2)}</td>
        <td>
          <span class="status-badge ${badgeCls}">全仓买入 ${sw.to_name} (${sw.to_code})</span>
        </td>
        <td style="text-align:right;font-family:monospace;">${priceText}</td>
        <td style="text-align:right;color:var(--text-secondary);">${sw.holding_days} 天 (${sw.end_date})</td>
        <td style="text-align:right;font-family:monospace;font-weight:700;color:${legRet.color};">${legRet.text}</td>
      </tr>
    `;
  }).join('');
}

function showErrorState(message) {
  const card = document.getElementById('decisionCard');
  if (card) {
    card.innerHTML = `
      <div class="signal-status-box">
        <span class="signal-badge signal-empty">⚠️ 提示</span>
        <span class="signal-title-text">数据暂不可用</span>
      </div>
      <p class="signal-desc-text" style="color:var(--text-muted);">${message}</p>
    `;
  }
  const assetsBody = document.getElementById('assetsTableBody');
  if (assetsBody) {
    assetsBody.innerHTML = `<tr><td colspan="10" style="text-align:center;padding:36px;color:var(--text-muted);">${message}</td></tr>`;
  }
  const swBody = document.getElementById('switchesTableBody');
  if (swBody) {
    swBody.innerHTML = `<tr><td colspan="8" style="text-align:center;padding:36px;color:var(--text-muted);">${message}</td></tr>`;
  }
}
