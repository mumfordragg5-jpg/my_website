// 双风格比值轮动策略前端控制逻辑（创红轮动 + 国证成价100轮动）
let srData = null;
let fullHistoryS1 = null;
let fullHistoryCni = null;
let fullCniPresetHoldings = {};
let activeCniPreset = 'balanced';

let s1ChartCtrl = null;
let cniChartCtrl = null;

document.addEventListener('DOMContentLoaded', () => {
  initDatePicker();
  initCniPresets();

  s1ChartCtrl = createRatioChartController({
    canvasId: 'ratioChart',
    tooltipId: 'chartTooltip',
    rangeContainerId: 'chartRangeFilters',
    getSeries: () => getS1Series(),
    getThresholds: () => ({
      low: srData?.thresholds?.low ?? 0.19,
      high: srData?.thresholds?.high ?? 0.34,
      lowCode: '159915',
      highCode: '512890',
    }),
    getSwitches: () => srData?.switches || [],
    getHoldingLabel: (code) =>
      code === '159915' ? '创业板 ETF (159915)' : code === '512890' ? '红利低波 ETF (512890)' : '观望期',
    getNumDenLabels: () => ({ num: '创业板指', den: '红利低波', ratioName: '比值 x' }),
  });

  cniChartCtrl = createRatioChartController({
    canvasId: 'cniRatioChart',
    tooltipId: 'cniChartTooltip',
    rangeContainerId: 'cniChartRangeFilters',
    getSeries: () => getCniSeries(),
    getThresholds: () => {
      const p = getActiveCniPresetObj();
      return {
        low: p?.thresholds?.low ?? 1.50,
        high: p?.thresholds?.high ?? 1.85,
        lowCode: '159259',
        highCode: '159263',
      };
    },
    getSwitches: () => getActiveCniPresetObj()?.switches || [],
    getHoldingLabel: (code) =>
      code === '159259' ? '成长 ETF 易方达 (159259)' : code === '159263' ? '价值 ETF 易方达 (159263)' : '待初始化',
    getNumDenLabels: () => ({ num: '国证成长100', den: '国证价值100', ratioName: '比值 x₂ (成长/价值)' }),
  });

  observeThemeAndResize();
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

function initCniPresets() {
  const container = document.getElementById('cniPresetPills');
  if (!container) return;
  container.querySelectorAll('.preset-pill').forEach(btn => {
    btn.addEventListener('click', () => {
      selectCniPreset(btn.dataset.preset || 'balanced');
    });
  });
}

function selectCniPreset(presetKey) {
  if (!srData?.cni_strategy?.presets?.[presetKey]) return;
  activeCniPreset = presetKey;
  const container = document.getElementById('cniPresetPills');
  if (container) {
    container.querySelectorAll('.preset-pill').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.preset === presetKey);
    });
  }
  renderCniSection();
}

function observeThemeAndResize() {
  const redrawAll = () => {
    if (!srData) return;
    s1ChartCtrl?.draw();
    cniChartCtrl?.draw();
  };
  const observer = new MutationObserver(redrawAll);
  observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  window.addEventListener('resize', redrawAll);
}

function normalizeSeries(rawSeries, defaultHoldings = null) {
  if (!Array.isArray(rawSeries)) return [];
  return rawSeries.map((item, idx) => {
    if (Array.isArray(item)) {
      return {
        date: item[0],
        ratio: Number(item[1]),
        num: Number(item[2]),
        den: Number(item[3]),
        holding: item[4] ?? (defaultHoldings ? defaultHoldings[idx] : null),
      };
    }
    return {
      date: item.date,
      ratio: Number(item.ratio),
      num: Number(item.num ?? item.cyb),
      den: Number(item.den ?? item.hl),
      holding: item.holding ?? (defaultHoldings ? defaultHoldings[idx] : null),
    };
  });
}

function cacheFullHistories(data) {
  if (Array.isArray(data.history_series) && data.history_series.length > 0) {
    fullHistoryS1 = normalizeSeries(data.history_series);
  }
  const cni = data.cni_strategy;
  if (cni && Array.isArray(cni.history_series) && cni.history_series.length > 0) {
    fullHistoryCni = normalizeSeries(cni.history_series);
    fullCniPresetHoldings = {};
    Object.entries(cni.presets || {}).forEach(([k, v]) => {
      if (Array.isArray(v.holding_series)) {
        fullCniPresetHoldings[k] = v.holding_series;
      }
    });
  }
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

    if (!targetDate) {
      cacheFullHistories(data);
    } else if (!fullHistoryS1 || !fullHistoryCni) {
      try {
        const mainResp = await fetch(`data/style_rotation_data.json?_t=${Date.now()}`);
        if (mainResp.ok) {
          cacheFullHistories(await mainResp.json());
        }
      } catch (_) {}
    }

    if (updateTimeEl) {
      updateTimeEl.innerHTML = `✅ 数据基准日: <strong style="color:var(--text-primary)">${data.data_date || targetDate || '最新'}</strong> · 更新时间：${data.update_time || '--'}`;
    }

    renderAll();
  } catch (err) {
    console.error('加载轮动策略数据失败:', err);
    if (updateTimeEl) {
      updateTimeEl.innerHTML = `❌ 加载失败：未找到 ${targetDate || '最新'} 数据归档`;
    }
    showErrorState(targetDate ? `未找到 ${targetDate} 的历史归档数据（可能为非交易日或尚未生成）。` : '暂无策略数据，请等待自动更新或手动运行策略脚本。');
  }
}

function getQuoteUrl(code) {
  if (!code) return '#';
  const c = String(code).trim().toUpperCase();
  if (c === 'H30269') return 'https://quote.eastmoney.com/zz/2.H30269.html';
  if (c === '980080' || c === '980081') {
    return `https://www.cnindex.com.cn/module/index-detail.html?act_menu=1&indexCode=${c}`;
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

function renderAll() {
  if (!srData) return;
  renderStrategy1Section();
  renderCniSection();
}

// ════════════════════════════════════════════════════════════════════════════
// 🔁  通用卡片、标的表与切换日志渲染（两套策略共用）
// ════════════════════════════════════════════════════════════════════════════

function renderDecisionCardUI({ cardId, curr, lowCode, highCode, lowZoneLabel, highZoneLabel, targetAsset }) {
  const card = document.getElementById(cardId);
  if (!card || !curr) return;

  const isLow = curr.holding_code === lowCode;
  const isHigh = curr.holding_code === highCode;

  card.classList.remove('card-cyb', 'card-hl');
  if (isLow) card.classList.add('card-cyb');
  else if (isHigh) card.classList.add('card-hl');

  let badgeClass = 'signal-empty';
  let badgeText = '⚪ 观望等待';
  if (curr.is_switch) {
    badgeClass = isLow ? 'signal-buy' : 'signal-hl';
    badgeText = '🚨 触发全仓切换';
  } else if (curr.zone === 'BUY_159915' || curr.zone === 'BUY_LOW') {
    badgeClass = 'signal-buy';
    badgeText = lowZoneLabel;
  } else if (curr.zone === 'BUY_512890' || curr.zone === 'BUY_HIGH') {
    badgeClass = 'signal-hl';
    badgeText = highZoneLabel;
  } else if (curr.holding_code) {
    badgeClass = 'signal-hold';
    badgeText = '★ 缓冲持有区';
  }

  let targetNameHtml = '现金观望 <span class="target-asset-code">等待首次触发</span>';
  let targetPriceHtml = '--';
  let targetChgHtml = '';
  let lastTrigHtml = '暂未触发历史切换信号';

  if (curr.holding_code) {
    const url = getQuoteUrl(curr.holding_code);
    const displayPrice = curr.holding_price ?? targetAsset?.price;
    const displayChg = curr.holding_change_pct ?? targetAsset?.pct_1;
    targetNameHtml = `<a href="${url}" target="_blank" rel="noopener noreferrer" class="stock-link">${curr.holding_name}</a><span class="target-asset-code">${curr.holding_code}</span>`;
    targetPriceHtml = displayPrice != null ? `${Number(displayPrice).toFixed(3)} 元` : '--';
    const chg = formatPct(displayChg);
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

function renderAssetsRowsUI(tbodyId, assets, activeHoldingCode, lowEtfCode, thresholds) {
  const tbody = document.getElementById(tbodyId);
  if (!tbody) return;
  if (!assets || assets.length === 0) {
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
    const url = getQuoteUrl(item.code);

    const isTarget = activeHoldingCode ? item.code === activeHoldingCode : Boolean(item.is_target);
    let statusText = item.kind === 'index' ? '比值基准' : (isTarget ? '★ 当前全仓持仓' : '空仓待机');
    let hintText = item.trigger_hint || '';

    if (thresholds && item.kind === 'etf') {
      hintText = item.code === lowEtfCode
        ? `比值 < ${Number(thresholds.low).toFixed(2)} 全仓买入`
        : `比值 > ${Number(thresholds.high).toFixed(2)} 全仓买入`;
    }

    let statusBadge = `<span class="status-badge status-normal">${statusText}</span>`;
    if (isTarget) {
      const cls = item.code === lowEtfCode ? 'status-buy' : 'status-sell';
      statusBadge = `<span class="status-badge ${cls}">${statusText}</span>`;
    }

    return `
      <tr class="${isTarget ? 'row-target' : ''}">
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
          <div style="font-size:0.74rem;color:var(--text-muted);margin-top:3px;">${hintText}</div>
        </td>
      </tr>
    `;
  }).join('');
}

function renderSwitchesRowsUI(tbodyId, switches, lowEtfCode) {
  const tbody = document.getElementById(tbodyId);
  if (!tbody) return;
  if (!switches || switches.length === 0) {
    tbody.innerHTML = `<tr><td colspan="8" style="text-align:center;padding:30px;color:var(--text-muted)">截至当前日期暂无触发记录</td></tr>`;
    return;
  }

  tbody.innerHTML = switches.map(sw => {
    const isLow = sw.to_code === lowEtfCode;
    const badgeCls = isLow ? 'status-buy' : 'status-sell';
    const legRet = formatPct(sw.leg_return_pct);
    const basisTag = sw.leg_return_basis ? ` <span style="font-size:0.72rem;color:var(--text-muted);font-weight:400;">(${sw.leg_return_basis})</span>` : '';
    const priceText = sw.etf_price != null ? Number(sw.etf_price).toFixed(3) : '--';
    const numP = sw.num_price ?? sw.cyb_price;
    const denP = sw.den_price ?? sw.hl_price;

    return `
      <tr>
        <td style="font-family:monospace;font-weight:600;">${sw.date}</td>
        <td style="text-align:right;font-family:monospace;font-weight:700;color:${isLow ? '#07c160' : '#e03c3c'};">${Number(sw.ratio).toFixed(4)}</td>
        <td style="text-align:right;font-family:monospace;">${Number(numP).toFixed(2)}</td>
        <td style="text-align:right;font-family:monospace;">${Number(denP).toFixed(2)}</td>
        <td><span class="status-badge ${badgeCls}">全仓买入 ${sw.to_name} (${sw.to_code})</span></td>
        <td style="text-align:right;font-family:monospace;">${priceText}</td>
        <td style="text-align:right;color:var(--text-secondary);">${sw.holding_days} 天 (${sw.end_date})</td>
        <td style="text-align:right;font-family:monospace;font-weight:700;color:${legRet.color};">${legRet.text}${basisTag}</td>
      </tr>
    `;
  }).join('');
}

// ════════════════════════════════════════════════════════════════════════════
// 1️⃣  策略一：创业板 vs 红利低波
// ════════════════════════════════════════════════════════════════════════════

function getS1Series() {
  if (!srData) return [];
  if (fullHistoryS1 && fullHistoryS1.length > 0) {
    const maxDate = srData.data_date || '9999-12-31';
    return fullHistoryS1.filter(pt => pt.date <= maxDate);
  }
  return normalizeSeries(srData.history_series || []);
}

function renderStrategy1Section() {
  renderDecisionCardUI({
    cardId: 'decisionCard',
    curr: srData.current,
    lowCode: '159915',
    highCode: '512890',
    lowZoneLabel: '🟢 低估区 · 全仓创业板',
    highZoneLabel: '🛡️ 过热区 · 全仓红利低波',
    targetAsset: (srData.assets || []).find(a => a.code === srData.current?.holding_code),
  });

  // Ratio Card
  const curr = srData.current;
  const th = srData.thresholds;
  if (curr && th) {
    const ratioValEl = document.getElementById('ratioValue');
    if (ratioValEl) {
      ratioValEl.textContent = Number(curr.ratio).toFixed(4);
      ratioValEl.style.color = curr.ratio < th.low ? '#07c160' : (curr.ratio > th.high ? '#e03c3c' : 'var(--text-primary)');
    }
    const ratioFormulaEl = document.getElementById('ratioFormula');
    if (ratioFormulaEl) ratioFormulaEl.textContent = `${Number(curr.cyb_price).toFixed(2)} ÷ ${Number(curr.hl_price).toFixed(2)}`;
    const rankChipEl = document.getElementById('ratioPercentile');
    if (rankChipEl) rankChipEl.textContent = `历史 ${curr.percentile_rank}% 分位 · [${curr.history_min_ratio} ~ ${curr.history_max_ratio}]`;

    const scaleMin = 0.13;
    const scaleMax = 0.45;
    const clamped = Math.max(scaleMin, Math.min(scaleMax, Number(curr.ratio)));
    const pointerEl = document.getElementById('gaugePointer');
    if (pointerEl) pointerEl.style.left = `${(((clamped - scaleMin) / (scaleMax - scaleMin)) * 100).toFixed(2)}%`;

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

  // Backtest Strip
  const bt = srData.backtest || {};
  if (bt.strategy_total_return_pct != null) {
    const fmtSign = v => `${v > 0 ? '+' : ''}${Number(v).toFixed(2)}%`;
    const setTxt = (id, txt, col) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.textContent = txt;
      if (col) el.style.color = col;
    };
    setTxt('btTotalReturn', fmtSign(bt.strategy_total_return_pct), bt.strategy_total_return_pct >= 0 ? '#07c160' : '#e03c3c');
    setTxt('btDateRange', `${bt.start_date} ~ ${bt.end_date}`);
    setTxt('btCagr', fmtSign(bt.strategy_cagr_pct));
    setTxt('btMaxDd', `${Number(bt.strategy_max_drawdown_pct).toFixed(2)}%`);
    setTxt('btSwitchCount', `区间共触发调仓 ${bt.switch_count} 次`);
    setTxt('btCybBench', fmtSign(bt.etf_159915_return_pct), bt.etf_159915_return_pct >= 0 ? 'var(--text-primary)' : '#07c160');
    setTxt('btHlBench', fmtSign(bt.etf_512890_return_pct), bt.etf_512890_return_pct >= 0 ? 'var(--text-primary)' : '#07c160');
  }

  s1ChartCtrl?.draw();
  renderAssetsRowsUI('assetsTableBody', srData.assets || [], srData.current?.holding_code, '159915', th);
  renderSwitchesRowsUI('switchesTableBody', srData.switches || [], '159915');
}

// ════════════════════════════════════════════════════════════════════════════
// 2️⃣  策略二：国证成长100 vs 国证价值100
// ════════════════════════════════════════════════════════════════════════════

function getActiveCniPresetObj() {
  const cni = srData?.cni_strategy;
  if (!cni || !cni.presets) return null;
  if (cni.presets[activeCniPreset]) return cni.presets[activeCniPreset];
  const fallbackKey = cni.default_preset || Object.keys(cni.presets)[0];
  activeCniPreset = fallbackKey;
  return cni.presets[fallbackKey] || null;
}

function getCniSeries() {
  const cni = srData?.cni_strategy;
  if (!cni) return [];
  const maxDate = cni.data_date || srData.data_date || '9999-12-31';
  if (fullHistoryCni && fullHistoryCni.length > 0) {
    const holdings = fullCniPresetHoldings[activeCniPreset] || null;
    const norm = fullHistoryCni.map((pt, idx) => ({
      ...pt,
      holding: holdings ? holdings[idx] : pt.holding,
    }));
    return norm.filter(pt => pt.date <= maxDate);
  }
  const preset = getActiveCniPresetObj();
  return normalizeSeries(cni.history_series || [], preset?.holding_series || null);
}

function renderCniSection() {
  const cni = srData?.cni_strategy;
  const preset = getActiveCniPresetObj();
  if (!cni || !preset) return;

  const descEl = document.getElementById('cniPresetDesc');
  if (descEl) descEl.textContent = `${preset.badge} · ${preset.desc}`;

  const assets = cni.assets || [];
  const targetAsset = assets.find(a => a.code === preset.holding_code);

  renderDecisionCardUI({
    cardId: 'cniDecisionCard',
    curr: preset,
    lowCode: '159259',
    highCode: '159263',
    lowZoneLabel: '🟢 低估区 · 全仓成长 ETF',
    highZoneLabel: '🛡️ 过热区 · 全仓价值 ETF',
    targetAsset,
  });

  // Ratio Card & Dynamic Gauge
  const th = preset.thresholds;
  const ratioValEl = document.getElementById('cniRatioValue');
  if (ratioValEl) {
    ratioValEl.textContent = Number(preset.ratio).toFixed(4);
    ratioValEl.style.color = preset.ratio < th.low ? '#07c160' : (preset.ratio > th.high ? '#e03c3c' : 'var(--text-primary)');
  }
  const formulaEl = document.getElementById('cniRatioFormula');
  if (formulaEl) formulaEl.textContent = `${Number(preset.num_price).toFixed(2)} ÷ ${Number(preset.den_price).toFixed(2)}`;
  const recipEl = document.getElementById('cniReciprocalChip');
  if (recipEl) {
    recipEl.textContent = `等价 价值100 ÷ 成长100 = ${Number(preset.reciprocal_ratio).toFixed(4)}（阈值 [${Number(th.reciprocal_low).toFixed(4)}, ${Number(th.reciprocal_high).toFixed(4)}]）`;
  }
  const pctChip = document.getElementById('cniRatioPercentile');
  if (pctChip) pctChip.textContent = `历史 ${preset.percentile_rank}% 分位 · [${preset.history_min_ratio} ~ ${preset.history_max_ratio}]`;

  // 动态调整三段区间标尺（范围 [0.85, 3.25]）
  const sMin = 0.85;
  const sMax = 3.25;
  const span = sMax - sMin;
  const lowPct = Math.max(5, Math.min(85, ((th.low - sMin) / span) * 100));
  const highPct = Math.max(lowPct + 5, Math.min(95, ((th.high - sMin) / span) * 100));
  const clamped = Math.max(sMin, Math.min(sMax, Number(preset.ratio)));
  const ptrPct = ((clamped - sMin) / span) * 100;

  document.getElementById('cniSegCyb').style.width = `${lowPct.toFixed(2)}%`;
  document.getElementById('cniSegMid').style.width = `${(highPct - lowPct).toFixed(2)}%`;
  document.getElementById('cniSegHl').style.width = `${(100 - highPct).toFixed(2)}%`;
  document.getElementById('cniTickLow').style.left = `${lowPct.toFixed(2)}%`;
  document.getElementById('cniTickHigh').style.left = `${highPct.toFixed(2)}%`;
  document.getElementById('cniTickLowLabel').textContent = Number(th.low).toFixed(2);
  document.getElementById('cniTickHighLabel').textContent = Number(th.high).toFixed(2);
  document.getElementById('cniGaugePointer').style.left = `${ptrPct.toFixed(2)}%`;

  document.getElementById('cniDistLowTitle').textContent = `距全仓买 159259 (x₂ < ${Number(th.low).toFixed(2)})`;
  document.getElementById('cniDistHighTitle').textContent = `距全仓买 159263 (x₂ > ${Number(th.high).toFixed(2)})`;

  const dLowPct = document.getElementById('cniDistLowPct');
  const dLowDesc = document.getElementById('cniDistLowDesc');
  const dHighPct = document.getElementById('cniDistHighPct');
  const dHighDesc = document.getElementById('cniDistHighDesc');
  if (preset.ratio < th.low) {
    dLowPct.textContent = `已触发 (< ${Number(th.low).toFixed(2)})`;
    dLowDesc.textContent = `当前低于阈值 ${Math.abs(th.diff_to_low).toFixed(4)}，已满足全仓 159259 条件`;
  } else {
    dLowPct.textContent = `${Number(th.pct_to_low).toFixed(2)}%`;
    dLowDesc.textContent = `若价值100不变，成长100需跌破 ${Number(th.num_trigger_low).toFixed(2)} 点`;
  }
  if (preset.ratio > th.high) {
    dHighPct.textContent = `已触发 (> ${Number(th.high).toFixed(2)})`;
    dHighDesc.textContent = `当前高于阈值 ${Math.abs(th.diff_to_high).toFixed(4)}，已满足全仓 159263 条件`;
  } else {
    dHighPct.textContent = `+${Number(th.pct_to_high).toFixed(2)}%`;
    dHighDesc.textContent = `若价值100不变，成长100需涨破 ${Number(th.num_trigger_high).toFixed(2)} 点`;
  }

  // Backtest Strip (14年指数轮动)
  const ib = preset.index_backtest || {};
  if (ib.total_return_pct != null) {
    const fmtSign = v => `${v > 0 ? '+' : ''}${Number(v).toFixed(2)}%`;
    const setTxt = (id, txt, col) => {
      const el = document.getElementById(id);
      if (!el) return;
      el.textContent = txt;
      if (col) el.style.color = col;
    };
    setTxt('cniBtTotalReturn', fmtSign(ib.total_return_pct), '#07c160');
    setTxt('cniBtDateRange', `${ib.start_date} ~ ${ib.end_date}`);
    setTxt('cniBtCagr', fmtSign(ib.cagr_pct));
    setTxt('cniBtSharpe', `夏普 ${ib.sharpe_ratio} · Calmar ${ib.calmar_ratio}`);
    setTxt('cniBtMaxDd', `${Number(ib.max_drawdown_pct).toFixed(2)}%`);
    setTxt('cniBtSwitchCount', `14年共触发调仓 ${ib.switch_count} 次`);
    setTxt('cniBtGroBench', fmtSign(ib.benchmark_num_return_pct), 'var(--text-primary)');
    setTxt('cniBtValBench', fmtSign(ib.benchmark_den_return_pct), 'var(--text-primary)');
  }

  // Real ETF Overlap Note
  const eb = preset.etf_backtest || {};
  const noteEl = document.getElementById('cniEtfLiveNote');
  if (noteEl && eb.start_date) {
    noteEl.innerHTML = `
      <span>📌 <strong>ETF 实盘上市重叠期 (${eb.start_date} ~ ${eb.end_date})：</strong>本方案累计 <strong style="color:${eb.strategy_total_return_pct >= 0 ? '#07c160' : '#e03c3c'}">${eb.strategy_total_return_pct > 0 ? '+' : ''}${eb.strategy_total_return_pct}%</strong></span>
      <span>同期纯持有 <strong>159263 价值ETF</strong>：<strong style="color:${eb.etf_high_return_pct >= 0 ? '#e03c3c' : '#07c160'}">${eb.etf_high_return_pct > 0 ? '+' : ''}${eb.etf_high_return_pct}%</strong> · 纯持有 <strong>159259 成长ETF</strong>：<strong style="color:${eb.etf_low_return_pct >= 0 ? '#e03c3c' : '#07c160'}">${eb.etf_low_return_pct > 0 ? '+' : ''}${eb.etf_low_return_pct}%</strong></span>
    `;
  }

  // Optimization Grid Table
  renderCniOptTable(cni.optimization_grid || [], ib);

  // Chart subtitle & draw
  const chartSub = document.getElementById('cniChartSubtitle');
  if (chartSub) {
    chartSub.textContent = `当前方案 [${Number(th.low).toFixed(2)}, ${Number(th.high).toFixed(2)}]：x₂ < ${Number(th.low).toFixed(2)} 全仓 159259，x₂ > ${Number(th.high).toFixed(2)} 全仓 159263`;
  }
  cniChartCtrl?.draw();

  // Assets & Switches
  renderAssetsRowsUI('cniAssetsTableBody', assets, preset.holding_code, '159259', th);
  const swSub = document.getElementById('cniSwitchesSubtitle');
  if (swSub) swSub.textContent = `按「${preset.label}」统计（${ib.start_date || '2012-12-31'} 至今，共 ${(preset.switches || []).length} 次触发）`;
  renderSwitchesRowsUI('cniSwitchesTableBody', preset.switches || [], '159259');
}

function renderCniOptTable(rows, ib) {
  const tbody = document.getElementById('cniOptTableBody');
  if (!tbody) return;
  if (!rows || rows.length === 0) {
    tbody.innerHTML = `<tr><td colspan="10" style="text-align:center;padding:30px;color:var(--text-muted)">暂无寻优数据</td></tr>`;
    return;
  }

  const preset = getActiveCniPresetObj();
  const activeLow = preset?.thresholds?.low;
  const activeHigh = preset?.thresholds?.high;

  const htmlRows = rows.map(r => {
    const isActive = activeLow != null && Math.abs(r.low - activeLow) < 0.001 && Math.abs(r.high - activeHigh) < 0.001;
    const isRec = r.preset_key === 'balanced';
    const isVal = r.current_holding === '159263';
    const recBadge = isRec ? `<span class="opt-badge-rec">推荐</span>` : '';
    const switchBtn = r.preset_key
      ? ` <button class="filter-btn" style="padding:2px 8px;font-size:0.72rem;margin-left:6px;" onclick="selectCniPreset('${r.preset_key}')">${isActive ? '当前方案' : '切换查看'}</button>`
      : '';

    return `
      <tr class="${isActive ? 'row-target' : ''}">
        <td><strong>${r.label}</strong>${recBadge}${switchBtn}</td>
        <td style="text-align:center;font-family:monospace;font-weight:700;">[${Number(r.low).toFixed(2)}, ${Number(r.high).toFixed(2)}]</td>
        <td style="text-align:center;font-family:monospace;color:var(--text-secondary);">[${Number(r.vg_low).toFixed(4)}, ${Number(r.vg_high).toFixed(4)}]</td>
        <td style="text-align:right;font-family:monospace;font-weight:800;color:#07c160;">+${Number(r.total_return_pct).toFixed(2)}%</td>
        <td style="text-align:right;font-family:monospace;font-weight:700;">+${Number(r.cagr_pct).toFixed(2)}%</td>
        <td style="text-align:right;font-family:monospace;color:#e03c3c;">${Number(r.max_drawdown_pct).toFixed(2)}%</td>
        <td style="text-align:right;font-family:monospace;">${Number(r.sharpe_ratio).toFixed(3)}</td>
        <td style="text-align:right;font-family:monospace;font-weight:700;color:var(--accent);">${Number(r.calmar_ratio).toFixed(3)}</td>
        <td style="text-align:center;">${r.switch_count} 次</td>
        <td style="text-align:center;">
          <span class="status-badge ${isVal ? 'status-sell' : 'status-buy'}">${r.current_holding_name || '--'} (${r.current_holding || '--'})</span>
        </td>
      </tr>
    `;
  });

  if (ib && ib.benchmark_num_return_pct != null) {
    htmlRows.push(`
      <tr style="background:var(--bg-primary);opacity:0.85;">
        <td><em>基准对照：一直持有成长100 (980080)</em></td>
        <td style="text-align:center;color:var(--text-muted);">--</td>
        <td style="text-align:center;color:var(--text-muted);">--</td>
        <td style="text-align:right;font-family:monospace;font-weight:700;">+${Number(ib.benchmark_num_return_pct).toFixed(2)}%</td>
        <td colspan="6" style="color:var(--text-muted);font-size:0.82rem;">同期全仓买入并持有基准（未做轮动）</td>
      </tr>
      <tr style="background:var(--bg-primary);opacity:0.85;">
        <td><em>基准对照：一直持有价值100 (980081)</em></td>
        <td style="text-align:center;color:var(--text-muted);">--</td>
        <td style="text-align:center;color:var(--text-muted);">--</td>
        <td style="text-align:right;font-family:monospace;font-weight:700;">+${Number(ib.benchmark_den_return_pct).toFixed(2)}%</td>
        <td colspan="6" style="color:var(--text-muted);font-size:0.82rem;">同期全仓买入并持有基准（价格指数不含红利再投资）</td>
      </tr>
    `);
  }

  tbody.innerHTML = htmlRows.join('');
}

// ════════════════════════════════════════════════════════════════════════════
// 📊  可复用交互式 Canvas 比值图表控制器
// ════════════════════════════════════════════════════════════════════════════

function createRatioChartController({
  canvasId,
  tooltipId,
  rangeContainerId,
  getSeries,
  getThresholds,
  getSwitches,
  getHoldingLabel,
  getNumDenLabels,
}) {
  let range = 'all';
  let points = [];

  const rangeContainer = document.getElementById(rangeContainerId);
  if (rangeContainer) {
    const buttons = rangeContainer.querySelectorAll('.filter-btn');
    buttons.forEach(btn => {
      btn.addEventListener('click', () => {
        buttons.forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        range = btn.dataset.range || 'all';
        draw();
      });
    });
  }

  function sliceByRange(series) {
    if (!series.length || range === 'all') return series;
    const lastDate = new Date(`${series[series.length - 1].date}T00:00:00`);
    const cutoff = new Date(lastDate);
    if (range === '3m') cutoff.setMonth(cutoff.getMonth() - 3);
    else if (range === '1y') cutoff.setFullYear(cutoff.getFullYear() - 1);
    else if (range === '3y') cutoff.setFullYear(cutoff.getFullYear() - 3);
    const cutoffStr = cutoff.toISOString().slice(0, 10);
    const sliced = series.filter(pt => pt.date >= cutoffStr);
    return sliced.length >= 2 ? sliced : series;
  }

  function draw() {
    const canvas = document.getElementById(canvasId);
    if (!canvas) return;
    const series = sliceByRange(getSeries());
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

    const cs = getComputedStyle(document.documentElement);
    const textMuted = cs.getPropertyValue('--text-muted').trim() || '#8888a0';
    const borderCol = cs.getPropertyValue('--border').trim() || '#e8e6e1';
    const accentCol = cs.getPropertyValue('--accent').trim() || '#e85d3a';

    if (series.length < 2) {
      points = [];
      ctx.fillStyle = textMuted;
      ctx.font = '14px sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText('暂无足够历史走势数据', width / 2, height / 2);
      return;
    }

    const th = getThresholds();
    const pad = { top: 20, right: 56, bottom: 32, left: 16 };
    const plotW = width - pad.left - pad.right;
    const plotH = height - pad.top - pad.bottom;

    let minY = Math.min(th.low * 0.96, ...series.map(d => d.ratio));
    let maxY = Math.max(th.high * 1.04, ...series.map(d => d.ratio));
    const ySpan = Math.max(0.05, maxY - minY);
    minY -= ySpan * 0.06;
    maxY += ySpan * 0.06;

    const xOf = idx => pad.left + (idx / (series.length - 1)) * plotW;
    const yOf = val => pad.top + ((maxY - val) / (maxY - minY)) * plotH;

    const yLow = yOf(th.low);
    const yHigh = yOf(th.high);
    if (yHigh > pad.top) {
      ctx.fillStyle = 'rgba(224, 60, 60, 0.07)';
      ctx.fillRect(pad.left, pad.top, plotW, Math.min(plotH, yHigh - pad.top));
    }
    if (yLow < pad.top + plotH) {
      const startY = Math.max(pad.top, yLow);
      ctx.fillStyle = 'rgba(7, 193, 96, 0.08)';
      ctx.fillRect(pad.left, startY, plotW, pad.top + plotH - startY);
    }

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

    const drawTh = (val, color, label) => {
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
    drawTh(th.high, '#e03c3c', `${Number(th.high).toFixed(2)} (买${th.highCode})`);
    drawTh(th.low, '#07c160', `${Number(th.low).toFixed(2)} (买${th.lowCode})`);

    ctx.save();
    ctx.strokeStyle = accentCol;
    ctx.lineWidth = 2;
    ctx.lineJoin = 'round';
    ctx.beginPath();
    points = [];
    series.forEach((pt, idx) => {
      const x = xOf(idx);
      const y = yOf(pt.ratio);
      points.push({ x, y, data: pt });
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();
    ctx.restore();

    const switchMap = new Map();
    (getSwitches() || []).forEach(sw => switchMap.set(sw.date, sw));
    points.forEach(pt => {
      const sw = switchMap.get(pt.data.date);
      if (sw) {
        ctx.beginPath();
        ctx.arc(pt.x, pt.y, 5, 0, Math.PI * 2);
        ctx.fillStyle = sw.to_code === th.lowCode ? '#07c160' : '#e03c3c';
        ctx.fill();
        ctx.lineWidth = 2;
        ctx.strokeStyle = '#ffffff';
        ctx.stroke();
      }
    });

    ctx.fillStyle = textMuted;
    ctx.font = '11px monospace';
    ctx.textBaseline = 'top';
    const tickIndices = [
      0,
      Math.floor((series.length - 1) * 0.25),
      Math.floor((series.length - 1) * 0.5),
      Math.floor((series.length - 1) * 0.75),
      series.length - 1,
    ];
    const used = new Set();
    tickIndices.forEach((idx, pos) => {
      if (used.has(idx)) return;
      used.add(idx);
      const x = xOf(idx);
      ctx.textAlign = pos === 0 ? 'left' : (pos === tickIndices.length - 1 ? 'right' : 'center');
      ctx.fillText(series[idx].date, x, pad.top + plotH + 8);
    });
  }

  const canvas = document.getElementById(canvasId);
  const tooltip = document.getElementById(tooltipId);
  if (canvas && tooltip) {
    const labels = getNumDenLabels();
    const showAt = (clientX) => {
      if (!points.length) return;
      const rect = canvas.getBoundingClientRect();
      const mouseX = clientX - rect.left;
      let nearest = points[0];
      let minDist = Math.abs(mouseX - nearest.x);
      for (let i = 1; i < points.length; i++) {
        const dist = Math.abs(mouseX - points[i].x);
        if (dist < minDist) {
          minDist = dist;
          nearest = points[i];
        }
      }
      const d = nearest.data;
      const recip = d.ratio > 0 ? (1 / d.ratio).toFixed(4) : '--';
      tooltip.innerHTML = `
        <div style="font-weight:800;margin-bottom:4px;color:var(--text-primary)">${d.date}</div>
        <div>${labels.ratioName}：<strong style="font-family:monospace;color:var(--accent)">${d.ratio.toFixed(4)}</strong></div>
        <div style="font-size:0.73rem;color:var(--text-muted)">倒数比值：${recip}</div>
        <div>${labels.num}：<strong>${d.num.toFixed(2)}</strong></div>
        <div>${labels.den}：<strong>${d.den.toFixed(2)}</strong></div>
        <div style="margin-top:4px;font-size:0.74rem;color:var(--text-secondary)">状态：${getHoldingLabel(d.holding)}</div>
      `;
      tooltip.style.display = 'block';
      const leftPos = nearest.x + 14 + 190 > rect.width ? nearest.x - 198 : nearest.x + 14;
      const topPos = Math.max(8, Math.min(rect.height - 130, nearest.y - 40));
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

  return { draw };
}

function showErrorState(message) {
  ['decisionCard', 'cniDecisionCard'].forEach(id => {
    const card = document.getElementById(id);
    if (card) {
      card.innerHTML = `
        <div class="signal-status-box">
          <span class="signal-badge signal-empty">⚠️ 提示</span>
          <span class="signal-title-text">数据暂不可用</span>
        </div>
        <p class="signal-desc-text" style="color:var(--text-muted);">${message}</p>
      `;
    }
  });
  ['assetsTableBody', 'cniAssetsTableBody'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.innerHTML = `<tr><td colspan="10" style="text-align:center;padding:36px;color:var(--text-muted);">${message}</td></tr>`;
  });
  ['switchesTableBody', 'cniSwitchesTableBody'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.innerHTML = `<tr><td colspan="8" style="text-align:center;padding:36px;color:var(--text-muted);">${message}</td></tr>`;
  });
}
