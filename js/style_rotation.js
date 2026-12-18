// 双风格比值轮动策略前端控制逻辑（创红四档梯队 + 国证成价100滚动分位 + 权益仓位配置器）
let srData = null;
let fullHistoryS1 = null;
let fullHistoryCni = null;
let fullCniPresetMeta = {};
let activeCniPreset = 'rolling_5y_15';
let activeBudgetPct = 40;

let s1ChartCtrl = null;
let cniChartCtrl = null;

document.addEventListener('DOMContentLoaded', () => {
  initDatePicker();
  initBudgetPills();
  initCniPresets();

  s1ChartCtrl = createRatioChartController({
    canvasId: 'ratioChart',
    tooltipId: 'chartTooltip',
    rangeContainerId: 'chartRangeFilters',
    getSeries: () => getS1Series(),
    getThresholds: () => {
      const th = srData?.thresholds || {};
      return {
        mode: 'tiered',
        low2: th.low_2 ?? 0.18,
        low1: th.low_1 ?? 0.21,
        high1: th.high_1 ?? 0.32,
        high2: th.high_2 ?? 0.36,
        low: th.low_2 ?? th.low ?? 0.18,
        high: th.high_2 ?? th.high ?? 0.36,
        lowCode: '159915',
        mixCode: 'MIX_50',
        highCode: '512890',
      };
    },
    getSwitches: () => srData?.switches || [],
    getHoldingLabel: (code) => {
      if (code === '159915') return '100% 创业板 ETF (159915)';
      if (code === 'MIX_50') return '50% 创业板 + 50% 红利';
      if (code === '512890') return '100% 红利低波 ETF (512890)';
      return '观望期';
    },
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
        mode: p?.mode === 'rolling' ? 'rolling' : 'fixed',
        low: p?.thresholds?.low ?? 1.50,
        high: p?.thresholds?.high ?? 1.85,
        qLow: p?.q_low ?? 15,
        qHigh: p?.q_high ?? 85,
        lowCode: '159259',
        highCode: '159263',
      };
    },
    getSwitches: () => getActiveCniPresetObj()?.switches || [],
    getHoldingLabel: (code) =>
      code === '159259' ? '成长 ETF 易方达 (159259)' : code === '159263' ? '价值 ETF 易方达 (159263)' : '窗口预热期',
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

function initBudgetPills() {
  const container = document.getElementById('budgetPills');
  if (!container) return;
  container.querySelectorAll('.budget-pill').forEach(btn => {
    btn.addEventListener('click', () => {
      activeBudgetPct = Number(btn.dataset.budget || 40);
      container.querySelectorAll('.budget-pill').forEach(b => {
        b.classList.toggle('active', Number(b.dataset.budget) === activeBudgetPct);
      });
      renderSleeveAllocator();
    });
  });
}

function initCniPresets() {
  const container = document.getElementById('cniPresetPills');
  if (!container) return;
  container.querySelectorAll('.preset-pill').forEach(btn => {
    btn.addEventListener('click', () => {
      selectCniPreset(btn.dataset.preset || 'rolling_5y_15');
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

function normalizeSeries(rawSeries, meta = null) {
  if (!Array.isArray(rawSeries)) return [];
  const holdings = meta?.holding_series || null;
  const bandLows = meta?.band_low_series || null;
  const bandHighs = meta?.band_high_series || null;
  const rollPcts = meta?.rolling_pct_series || null;

  return rawSeries.map((item, idx) => {
    if (Array.isArray(item)) {
      return {
        date: item[0],
        ratio: Number(item[1]),
        num: Number(item[2]),
        den: Number(item[3]),
        holding: item[4] ?? (holdings ? holdings[idx] : null),
        bandLow: bandLows ? bandLows[idx] : null,
        bandHigh: bandHighs ? bandHighs[idx] : null,
        rollPct: rollPcts ? rollPcts[idx] : null,
      };
    }
    return {
      date: item.date,
      ratio: Number(item.ratio),
      num: Number(item.num ?? item.cyb),
      den: Number(item.den ?? item.hl),
      holding: item.holding ?? (holdings ? holdings[idx] : null),
      bandLow: bandLows ? bandLows[idx] : null,
      bandHigh: bandHighs ? bandHighs[idx] : null,
      rollPct: rollPcts ? rollPcts[idx] : null,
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
    fullCniPresetMeta = {};
    Object.entries(cni.presets || {}).forEach(([k, v]) => {
      fullCniPresetMeta[k] = {
        holding_series: v.holding_series || null,
        band_low_series: v.band_low_series || null,
        band_high_series: v.band_high_series || null,
        rolling_pct_series: v.rolling_pct_series || null,
      };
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
        if (mainResp.ok) cacheFullHistories(await mainResp.json());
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
  renderSleeveAllocator();
  renderCniSection();
}

// ════════════════════════════════════════════════════════════════════════════
// 1️⃣  策略一：创红四档梯队轮动 & 权益仓位配置器
// ════════════════════════════════════════════════════════════════════════════

function getS1Series() {
  if (!srData) return [];
  if (fullHistoryS1 && fullHistoryS1.length > 0) {
    const maxDate = srData.data_date || '9999-12-31';
    return fullHistoryS1.filter(pt => pt.date <= maxDate);
  }
  return normalizeSeries(srData.history_series || []);
}

function getS1Weights() {
  const curr = srData?.current || {};
  if (curr.cyb_weight != null && curr.hl_weight != null) {
    return { cyb: Number(curr.cyb_weight), hl: Number(curr.hl_weight) };
  }
  if (curr.holding_code === '159915') return { cyb: 1, hl: 0 };
  if (curr.holding_code === '512890') return { cyb: 0, hl: 1 };
  return { cyb: 0.5, hl: 0.5 };
}

function renderSleeveAllocator() {
  const { cyb, hl } = getS1Weights();
  const totalB = activeBudgetPct;
  const cybTotal = Number((totalB * cyb).toFixed(1));
  const hlTotal = Number((totalB * hl).toFixed(1));
  const safeTotal = Number((100 - totalB).toFixed(1));

  const setW = (id, pct) => {
    const el = document.getElementById(id);
    if (el) el.style.width = `${Math.max(0, pct)}%`;
  };
  setW('allocBarCyb', cybTotal);
  setW('allocBarHl', hlTotal);
  setW('allocBarSafe', safeTotal);

  const setTxt = (id, txt) => {
    const el = document.getElementById(id);
    if (el) el.textContent = txt;
  };
  setTxt('allocValCyb', `${cybTotal}%`);
  setTxt('allocValHl', `${hlTotal}%`);
  setTxt('allocValSafe', `${safeTotal}%`);
  setTxt('allocSubCyb', `轮动内占比 ${Math.round(cyb * 100)}%`);
  setTxt('allocSubHl', `轮动内占比 ${Math.round(hl * 100)}%`);
}

function renderStrategy1Section() {
  const curr = srData.current || {};
  const th = srData.thresholds || {};
  const assets = srData.assets || [];
  const { cyb: wCyb, hl: wHl } = getS1Weights();

  // Decision Card (supports 100% CYB / 50-50 MIX / 100% HL)
  const card = document.getElementById('decisionCard');
  if (card) {
    card.classList.remove('card-cyb', 'card-mix', 'card-hl');
    if (wCyb >= 0.99) card.classList.add('card-cyb');
    else if (wHl >= 0.99) card.classList.add('card-hl');
    else card.classList.add('card-mix');

    let badgeClass = 'signal-hold';
    let badgeText = '⚖️ 50/50 梯队均衡';
    if (curr.is_switch) {
      badgeClass = wCyb >= 0.99 ? 'signal-buy' : (wHl >= 0.99 ? 'signal-hl' : 'signal-hold');
      badgeText = '🚨 今日触发分档调仓';
    } else if (wCyb >= 0.99) {
      badgeClass = 'signal-buy';
      badgeText = '🟢 100% 满仓创业板';
    } else if (wHl >= 0.99) {
      badgeClass = 'signal-hl';
      badgeText = '🛡️ 100% 满仓红利低波';
    }

    const cybAsset = assets.find(a => a.code === '159915');
    const hlAsset = assets.find(a => a.code === '512890');
    const cybP = curr.cyb_etf_price ?? cybAsset?.price;
    const hlP = curr.hl_etf_price ?? hlAsset?.price;
    const cybChg = formatPct(curr.cyb_etf_chg ?? cybAsset?.pct_1);
    const hlChg = formatPct(curr.hl_etf_chg ?? hlAsset?.pct_1);

    let lastTrigHtml = '暂未触发历史调仓信号';
    if (curr.last_trigger) {
      const lt = curr.last_trigger;
      const daysText = lt.holding_days === 0 ? '今日触发' : `已维持 ${lt.holding_days} 天`;
      lastTrigHtml = `上次调仓：${lt.date}（x = ${Number(lt.ratio).toFixed(4)}）· ${daysText}`;
    }

    card.innerHTML = `
      <div class="signal-status-box">
        <span class="signal-badge ${badgeClass}">${badgeText}</span>
        <span class="signal-title-text">${curr.action || curr.holding_name || '策略待机'}</span>
      </div>
      <p class="signal-desc-text">${curr.signal_desc || ''}</p>
      <div class="dual-alloc-grid">
        <div class="alloc-mini-card ${wCyb > 0 ? 'active-cyb' : ''}">
          <div class="alloc-mini-top">
            <span class="alloc-mini-name"><a href="${getQuoteUrl('159915')}" target="_blank" rel="noopener noreferrer" class="stock-link">创业板 ETF</a></span>
            <span class="alloc-weight-pill">${Math.round(wCyb * 100)}%</span>
          </div>
          <div class="alloc-mini-sub">
            <span>159915 · ${cybP != null ? Number(cybP).toFixed(3) + '元' : '--'}</span>
            <span style="color:${cybChg.color};font-weight:700;">${cybChg.text}</span>
          </div>
        </div>
        <div class="alloc-mini-card ${wHl > 0 ? 'active-hl' : ''}">
          <div class="alloc-mini-top">
            <span class="alloc-mini-name"><a href="${getQuoteUrl('512890')}" target="_blank" rel="noopener noreferrer" class="stock-link">红利低波 ETF</a></span>
            <span class="alloc-weight-pill">${Math.round(wHl * 100)}%</span>
          </div>
          <div class="alloc-mini-sub">
            <span>512890 · ${hlP != null ? Number(hlP).toFixed(3) + '元' : '--'}</span>
            <span style="color:${hlChg.color};font-weight:700;">${hlChg.text}</span>
          </div>
        </div>
      </div>
      <div class="target-asset-sub">${lastTrigHtml}</div>
    `;
  }

  // Ratio Card & 4-Tick Tiered Gauge
  const ratioValEl = document.getElementById('ratioValue');
  const l2 = th.low_2 ?? 0.18;
  const h2 = th.high_2 ?? 0.36;
  if (ratioValEl && curr.ratio != null) {
    ratioValEl.textContent = Number(curr.ratio).toFixed(4);
    ratioValEl.style.color = curr.ratio < l2 ? '#07c160' : (curr.ratio > h2 ? '#e03c3c' : 'var(--text-primary)');
  }
  const ratioFormulaEl = document.getElementById('ratioFormula');
  if (ratioFormulaEl && curr.cyb_price != null) {
    ratioFormulaEl.textContent = `${Number(curr.cyb_price).toFixed(2)} ÷ ${Number(curr.hl_price).toFixed(2)}`;
  }
  const rankChipEl = document.getElementById('ratioPercentile');
  if (rankChipEl && curr.percentile_rank != null) {
    rankChipEl.textContent = `历史 ${curr.percentile_rank}% 分位 · [${curr.history_min_ratio} ~ ${curr.history_max_ratio}]`;
  }

  const scaleMin = 0.13;
  const scaleMax = 0.45;
  const clamped = Math.max(scaleMin, Math.min(scaleMax, Number(curr.ratio || 0.25)));
  const pointerEl = document.getElementById('gaugePointer');
  if (pointerEl) pointerEl.style.left = `${(((clamped - scaleMin) / (scaleMax - scaleMin)) * 100).toFixed(2)}%`;

  // Actionable Next-Tier Distances
  const nd = th.next_down;
  const nu = th.next_up;
  const dLowTitle = document.getElementById('distLowTitle');
  const dLowPct = document.getElementById('distLowPct');
  const dLowDesc = document.getElementById('distLowDesc');
  const dHighTitle = document.getElementById('distHighTitle');
  const dHighPct = document.getElementById('distHighPct');
  const dHighDesc = document.getElementById('distHighDesc');

  if (nd && nd.threshold != null) {
    dLowTitle.textContent = curr.next_down_action || `下次向下加仓 (x < ${nd.threshold})`;
    dLowPct.textContent = `${Number(nd.pct).toFixed(2)}%`;
    dLowDesc.textContent = `若红利不变，创业板需跌破 ${Number(nd.cyb_trigger).toFixed(2)} 点`;
  } else {
    dLowTitle.textContent = '向下加仓档位';
    dLowPct.textContent = '已满仓 159915';
    dLowDesc.textContent = curr.next_down_action || '当前已是创业板最高档位';
  }

  if (nu && nu.threshold != null) {
    dHighTitle.textContent = curr.next_up_action || `下次向上止盈 (x > ${nu.threshold})`;
    dHighPct.textContent = `+${Number(nu.pct).toFixed(2)}%`;
    dHighDesc.textContent = `若红利不变，创业板需涨破 ${Number(nu.cyb_trigger).toFixed(2)} 点`;
  } else {
    dHighTitle.textContent = '向上防守档位';
    dHighPct.textContent = '已满仓 512890';
    dHighDesc.textContent = curr.next_up_action || '当前已是红利低波最高档位';
  }

  // Backtest Strip (transparent full-cycle MDD + classic comparison)
  const bt = srData.backtest || {};
  const fmtSign = v => `${v > 0 ? '+' : ''}${Number(v).toFixed(2)}%`;
  const setTxt = (id, txt, col) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.textContent = txt;
    if (col) el.style.color = col;
  };
  if (bt.strategy_total_return_pct != null) {
    setTxt('btTotalReturn', fmtSign(bt.strategy_total_return_pct), '#07c160');
    const cagrSub = bt.strategy_cagr_pct != null ? `年化 ${fmtSign(bt.strategy_cagr_pct)}` : '';
    setTxt('btDateRange', `${bt.start_date} ~ ${bt.end_date} · ${cagrSub} · 调仓 ${bt.switch_count} 次`);
  }
  if (bt.full_index_cagr_pct != null) {
    setTxt('btFullCagr', fmtSign(bt.full_index_cagr_pct));
    const clsTxt = bt.classic_index_cagr_pct != null
      ? `原版 [0.19,0.34] ${fmtSign(bt.classic_index_cagr_pct)} · 夏普 ${bt.full_index_sharpe}`
      : `2014~今全周期指数年化`;
    setTxt('btClassicCompare', clsTxt);
  }
  if (bt.full_index_max_drawdown_pct != null) {
    setTxt('btMaxDd', `${Number(bt.full_index_max_drawdown_pct).toFixed(2)}%`);
    setTxt('btSwitchCount', `2019~今 ETF 回撤 ${Number(bt.strategy_max_drawdown_pct).toFixed(2)}% · 全期 ${bt.full_index_switch_count} 次调仓`);
  } else if (bt.strategy_max_drawdown_pct != null) {
    setTxt('btMaxDd', `${Number(bt.strategy_max_drawdown_pct).toFixed(2)}%`);
    setTxt('btSwitchCount', `区间调仓 ${bt.switch_count} 次`);
  }
  if (bt.etf_159915_return_pct != null) setTxt('btCybBench', fmtSign(bt.etf_159915_return_pct));
  if (bt.etf_512890_return_pct != null) setTxt('btHlBench', fmtSign(bt.etf_512890_return_pct));

  s1ChartCtrl?.draw();
  renderAssetsRowsUI('assetsTableBody', assets, null, '159915', null);
  renderS1SwitchesTable('switchesTableBody', srData.switches || []);
}

function renderS1SwitchesTable(tbodyId, switches) {
  const tbody = document.getElementById(tbodyId);
  if (!tbody) return;
  if (!switches || switches.length === 0) {
    tbody.innerHTML = `<tr><td colspan="8" style="text-align:center;padding:30px;color:var(--text-muted)">截至当前日期暂无触发记录</td></tr>`;
    return;
  }

  tbody.innerHTML = switches.map(sw => {
    const isCyb = sw.to_code === '159915';
    const isMix = sw.to_code === 'MIX_50';
    const badgeCls = isCyb ? 'status-buy' : (isMix ? 'status-mix' : 'status-sell');
    const ratioCol = isCyb ? '#07c160' : (isMix ? '#d98a0c' : '#e03c3c');
    const legRet = formatPct(sw.leg_return_pct);
    const basisTag = sw.leg_return_basis ? ` <span style="font-size:0.72rem;color:var(--text-muted);font-weight:400;">(${sw.leg_return_basis})</span>` : '';

    let priceText = '--';
    if (isMix && sw.etf_cyb_price != null && sw.etf_hl_price != null) {
      priceText = `${Number(sw.etf_cyb_price).toFixed(3)} / ${Number(sw.etf_hl_price).toFixed(3)}`;
    } else if (sw.etf_price != null) {
      priceText = Number(sw.etf_price).toFixed(3);
    }

    const numP = sw.num_price ?? sw.cyb_price;
    const denP = sw.den_price ?? sw.hl_price;
    const actionTxt = sw.to_label || sw.to_name || sw.to_code;

    return `
      <tr>
        <td style="font-family:monospace;font-weight:600;">${sw.date}</td>
        <td style="text-align:right;font-family:monospace;font-weight:700;color:${ratioCol};">${Number(sw.ratio).toFixed(4)}</td>
        <td style="text-align:right;font-family:monospace;">${Number(numP).toFixed(2)}</td>
        <td style="text-align:right;font-family:monospace;">${Number(denP).toFixed(2)}</td>
        <td><span class="status-badge ${badgeCls}">${actionTxt}</span></td>
        <td style="text-align:right;font-family:monospace;">${priceText}</td>
        <td style="text-align:right;color:var(--text-secondary);">${sw.holding_days} 天 (${sw.end_date})</td>
        <td style="text-align:right;font-family:monospace;font-weight:700;color:${legRet.color};">${legRet.text}${basisTag}</td>
      </tr>
    `;
  }).join('');
}

// ════════════════════════════════════════════════════════════════════════════
// 2️⃣  策略二：国证成长100 vs 国证价值100（滚动分位数动态通道）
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
    const meta = fullCniPresetMeta[activeCniPreset] || {};
    const norm = fullHistoryCni.map((pt, idx) => ({
      ...pt,
      holding: meta.holding_series ? meta.holding_series[idx] : pt.holding,
      bandLow: meta.band_low_series ? meta.band_low_series[idx] : null,
      bandHigh: meta.band_high_series ? meta.band_high_series[idx] : null,
      rollPct: meta.rolling_pct_series ? meta.rolling_pct_series[idx] : null,
    }));
    return norm.filter(pt => pt.date <= maxDate);
  }
  const preset = getActiveCniPresetObj();
  return normalizeSeries(cni.history_series || [], preset || null);
}

function renderCniSection() {
  const cni = srData?.cni_strategy;
  const preset = getActiveCniPresetObj();
  if (!cni || !preset) return;

  // Sync active pill visual
  const pillsWrap = document.getElementById('cniPresetPills');
  if (pillsWrap) {
    pillsWrap.querySelectorAll('.preset-pill').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.preset === activeCniPreset);
    });
  }

  const descEl = document.getElementById('cniPresetDesc');
  if (descEl) descEl.textContent = `${preset.badge} · ${preset.desc}`;

  const assets = cni.assets || [];
  const targetAsset = assets.find(a => a.code === preset.holding_code);
  const isRolling = preset.mode === 'rolling';
  const th = preset.thresholds || {};

  // Decision Card
  const card = document.getElementById('cniDecisionCard');
  if (card) {
    const isLow = preset.holding_code === '159259';
    card.classList.remove('card-cyb', 'card-mix', 'card-hl');
    card.classList.add(isLow ? 'card-cyb' : 'card-hl');

    let badgeClass = 'signal-hold';
    let badgeText = '★ 动态缓冲持有区';
    if (preset.is_switch) {
      badgeClass = isLow ? 'signal-buy' : 'signal-hl';
      badgeText = '🚨 今日触发全仓切换';
    } else if (preset.zone === 'BUY_LOW') {
      badgeClass = 'signal-buy';
      badgeText = '🟢 低估区 · 买成长 ETF';
    } else if (preset.zone === 'BUY_HIGH') {
      badgeClass = 'signal-hl';
      badgeText = '🛡️ 过热区 · 买价值 ETF';
    }

    const url = getQuoteUrl(preset.holding_code);
    const displayPrice = targetAsset?.price;
    const chg = formatPct(targetAsset?.pct_1);
    let lastTrigHtml = '暂未触发历史切换信号';
    if (preset.last_trigger) {
      const lt = preset.last_trigger;
      const pctInfo = lt.rolling_pct != null ? ` / 分位 ${lt.rolling_pct}%` : '';
      lastTrigHtml = `上次切换：${lt.date}（x₂ = ${Number(lt.ratio).toFixed(4)}${pctInfo}）· 已持有 ${lt.holding_days} 天`;
    }

    card.innerHTML = `
      <div class="signal-status-box">
        <span class="signal-badge ${badgeClass}">${badgeText}</span>
        <span class="signal-title-text">${preset.action || '策略待机'}</span>
      </div>
      <p class="signal-desc-text">${preset.signal_desc || ''}</p>
      <div class="target-asset-card">
        <div>
          <span class="target-asset-label">当前方案推荐标的</span>
          <div class="target-asset-name"><a href="${url}" target="_blank" rel="noopener noreferrer" class="stock-link">${preset.holding_name}</a><span class="target-asset-code">${preset.holding_code}</span></div>
          <div class="target-asset-sub">${lastTrigHtml}</div>
        </div>
        <div>
          <div class="target-asset-price">${displayPrice != null ? Number(displayPrice).toFixed(3) + ' 元' : '--'}</div>
          <div class="target-asset-chg" style="color:${chg.color}">今日 ${chg.text}</div>
        </div>
      </div>
    `;
  }

  // Ratio Card & Dynamic Gauge
  const ratioValEl = document.getElementById('cniRatioValue');
  if (ratioValEl) {
    ratioValEl.textContent = Number(preset.ratio).toFixed(4);
    ratioValEl.style.color = preset.ratio < th.low ? '#07c160' : (preset.ratio > th.high ? '#e03c3c' : 'var(--text-primary)');
  }
  const formulaEl = document.getElementById('cniRatioFormula');
  if (formulaEl) formulaEl.textContent = `${Number(preset.num_price).toFixed(2)} ÷ ${Number(preset.den_price).toFixed(2)}`;

  const recipEl = document.getElementById('cniReciprocalChip');
  if (recipEl) {
    recipEl.textContent = isRolling
      ? `今日动态通道 [${Number(th.low).toFixed(2)}, ${Number(th.high).toFixed(2)}] · 等价价值/成长 = ${Number(preset.reciprocal_ratio).toFixed(4)}`
      : `固定阈值 [${Number(th.low).toFixed(2)}, ${Number(th.high).toFixed(2)}] · 等价价值/成长 = ${Number(preset.reciprocal_ratio).toFixed(4)}`;
  }

  const pctChip = document.getElementById('cniRatioPercentile');
  if (pctChip) {
    pctChip.textContent = isRolling && preset.rolling_pct != null
      ? `近${Math.round((preset.window || 1250) / 250)}年滚动分位 ${preset.rolling_pct}%`
      : `全历史 ${preset.full_percentile_rank ?? preset.percentile_rank}% 分位`;
  }

  // Gauge rendering: Rolling uses 0~100% percentile scale; Fixed uses [0.85, 3.25] ratio scale
  if (isRolling) {
    const qL = Number(preset.q_low ?? 15);
    const qH = Number(preset.q_high ?? 85);
    const curP = Math.max(0, Math.min(100, Number(preset.rolling_pct ?? 50)));
    document.getElementById('cniSegCyb').style.width = `${qL}%`;
    document.getElementById('cniSegMid').style.width = `${qH - qL}%`;
    document.getElementById('cniSegHl').style.width = `${100 - qH}%`;
    document.getElementById('cniTickLow').style.left = `${qL}%`;
    document.getElementById('cniTickHigh').style.left = `${qH}%`;
    document.getElementById('cniTickLowLabel').textContent = `${qL}% (${Number(th.low).toFixed(2)})`;
    document.getElementById('cniTickHighLabel').textContent = `${qH}% (${Number(th.high).toFixed(2)})`;
    document.getElementById('cniGaugePointer').style.left = `${curP.toFixed(1)}%`;
  } else {
    const sMin = 0.85, sMax = 3.25, span = sMax - sMin;
    const lowPct = Math.max(5, Math.min(85, ((th.low - sMin) / span) * 100));
    const highPct = Math.max(lowPct + 5, Math.min(95, ((th.high - sMin) / span) * 100));
    const ptrPct = ((Math.max(sMin, Math.min(sMax, Number(preset.ratio))) - sMin) / span) * 100;
    document.getElementById('cniSegCyb').style.width = `${lowPct.toFixed(2)}%`;
    document.getElementById('cniSegMid').style.width = `${(highPct - lowPct).toFixed(2)}%`;
    document.getElementById('cniSegHl').style.width = `${(100 - highPct).toFixed(2)}%`;
    document.getElementById('cniTickLow').style.left = `${lowPct.toFixed(2)}%`;
    document.getElementById('cniTickHigh').style.left = `${highPct.toFixed(2)}%`;
    document.getElementById('cniTickLowLabel').textContent = Number(th.low).toFixed(2);
    document.getElementById('cniTickHighLabel').textContent = Number(th.high).toFixed(2);
    document.getElementById('cniGaugePointer').style.left = `${ptrPct.toFixed(2)}%`;
  }

  document.getElementById('cniDistLowTitle').textContent = `距买成长下轨 (x₂ < ${Number(th.low).toFixed(2)})`;
  document.getElementById('cniDistHighTitle').textContent = `距买价值上轨 (x₂ > ${Number(th.high).toFixed(2)})`;
  const dLowPct = document.getElementById('cniDistLowPct');
  const dLowDesc = document.getElementById('cniDistLowDesc');
  const dHighPct = document.getElementById('cniDistHighPct');
  const dHighDesc = document.getElementById('cniDistHighDesc');
  if (preset.ratio < th.low) {
    dLowPct.textContent = `已触发 (< ${Number(th.low).toFixed(2)})`;
    dLowDesc.textContent = `当前低于下轨 ${Math.abs(th.diff_to_low).toFixed(4)}，满足买 159259 条件`;
  } else {
    dLowPct.textContent = `${Number(th.pct_to_low).toFixed(2)}%`;
    dLowDesc.textContent = `若价值100不变，成长100需跌破 ${Number(th.num_trigger_low).toFixed(2)} 点`;
  }
  if (preset.ratio > th.high) {
    dHighPct.textContent = `已触发 (> ${Number(th.high).toFixed(2)})`;
    dHighDesc.textContent = `当前高于上轨 ${Math.abs(th.diff_to_high).toFixed(4)}，满足买 159263 条件`;
  } else {
    dHighPct.textContent = `+${Number(th.pct_to_high).toFixed(2)}%`;
    dHighDesc.textContent = `若价值100不变，成长100需涨破 ${Number(th.num_trigger_high).toFixed(2)} 点`;
  }

  // Backtest Strip
  const ib = preset.index_backtest || {};
  const rb = preset.recent_backtest || {};
  const fmtSign = v => `${v > 0 ? '+' : ''}${Number(v).toFixed(2)}%`;
  const setTxt = (id, txt, col) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.textContent = txt;
    if (col) el.style.color = col;
  };
  if (ib.total_return_pct != null) {
    setTxt('cniBtTotalReturn', fmtSign(ib.total_return_pct), '#07c160');
    setTxt('cniBtDateRange', `${ib.start_date} ~ ${ib.end_date}`);
    setTxt('cniBtCagr', fmtSign(ib.cagr_pct));
    setTxt('cniBtSharpe', `夏普 ${ib.sharpe_ratio} · Calmar ${ib.calmar_ratio}`);
    setTxt('cniBtMaxDd', `${Number(ib.max_drawdown_pct).toFixed(2)}%`);
    setTxt('cniBtSwitchCount', `全期共触发调仓 ${ib.switch_count} 次`);
    setTxt('cniBtGroBench', `成长 ${fmtSign(ib.benchmark_num_return_pct)}`, 'var(--text-primary)');
    setTxt('cniBtValBench', `纯持价值100 ${fmtSign(ib.benchmark_den_return_pct)}（不含分红）`);
  }
  if (rb.cagr_pct != null) {
    setTxt('cniBtRecentCagr', fmtSign(rb.cagr_pct), '#07c160');
    setTxt('cniBtRecentDd', `2020~今回撤 ${Number(rb.max_drawdown_pct).toFixed(2)}% · 调仓 ${rb.switch_count} 次`);
  }

  // Real ETF Overlap Note
  const eb = preset.etf_backtest || {};
  const noteEl = document.getElementById('cniEtfLiveNote');
  if (noteEl && eb.start_date) {
    noteEl.innerHTML = `
      <span>📌 <strong>ETF 实盘上市重叠期 (${eb.start_date} ~ ${eb.end_date})：</strong>本方案累计 <strong style="color:${eb.strategy_total_return_pct >= 0 ? '#07c160' : '#e03c3c'}">${eb.strategy_total_return_pct > 0 ? '+' : ''}${eb.strategy_total_return_pct}%</strong>（调仓 ${eb.switch_count} 次）</span>
      <span>同期纯持有 <strong>159263 价值ETF</strong>：<strong style="color:${eb.etf_high_return_pct >= 0 ? '#e03c3c' : '#07c160'}">${eb.etf_high_return_pct > 0 ? '+' : ''}${eb.etf_high_return_pct}%</strong> · 纯持有 <strong>159259 成长ETF</strong>：<strong style="color:${eb.etf_low_return_pct >= 0 ? '#e03c3c' : '#07c160'}">${eb.etf_low_return_pct > 0 ? '+' : ''}${eb.etf_low_return_pct}%</strong></span>
    `;
  }

  renderCniOptTable(cni.optimization_grid || [], ib);

  const chartSub = document.getElementById('cniChartSubtitle');
  if (chartSub) {
    chartSub.textContent = isRolling
      ? `当前方案「${preset.label}」：绿/红虚线为严格后视动态滚动通道，今日实时区间 [${Number(th.low).toFixed(2)}, ${Number(th.high).toFixed(2)}]`
      : `当前方案「${preset.label}」：水平写死阈值 [${Number(th.low).toFixed(2)}, ${Number(th.high).toFixed(2)}]（对比可见中枢漂移）`;
  }
  cniChartCtrl?.draw();

  renderAssetsRowsUI('cniAssetsTableBody', assets, preset.holding_code, '159259', th);
  const swSub = document.getElementById('cniSwitchesSubtitle');
  if (swSub) swSub.textContent = `按「${preset.label}」统计（${ib.start_date || '2014-01-16'} 至今，共 ${(preset.switches || []).length} 次触发）`;
  renderCniSwitchesTable('cniSwitchesTableBody', preset.switches || []);
}

function renderCniOptTable(rows, ib) {
  const tbody = document.getElementById('cniOptTableBody');
  if (!tbody) return;
  if (!rows || rows.length === 0) {
    tbody.innerHTML = `<tr><td colspan="10" style="text-align:center;padding:30px;color:var(--text-muted)">暂无对比数据</td></tr>`;
    return;
  }

  const htmlRows = rows.map(r => {
    const isActive = r.preset_key && r.preset_key === activeCniPreset;
    const isRec = r.preset_key === 'rolling_5y_15';
    const isFixed = r.mode === 'fixed';
    const isVal = r.current_holding === '159263';
    const badge = isRec
      ? `<span class="opt-badge-rec">默认推荐</span>`
      : (isFixed ? `<span class="opt-badge-warn">有漂移风险</span>` : '');
    const switchBtn = r.preset_key
      ? ` <button class="filter-btn" style="padding:2px 8px;font-size:0.72rem;margin-left:6px;" onclick="selectCniPreset('${r.preset_key}')">${isActive ? '当前' : '切换'}</button>`
      : '';
    const recentStr = r.recent_cagr_pct != null
      ? `+${Number(r.recent_cagr_pct).toFixed(2)}% <span style="font-size:0.72rem;color:var(--text-muted);">(${Number(r.recent_mdd_pct).toFixed(1)}%)</span>`
      : '--';

    return `
      <tr class="${isActive ? 'row-target' : ''}">
        <td><strong>${r.label}</strong>${badge}${switchBtn}</td>
        <td style="text-align:center;font-family:monospace;font-weight:700;">${r.rule_str}</td>
        <td style="text-align:center;font-family:monospace;color:var(--text-secondary);">${r.cur_band_str}</td>
        <td style="text-align:right;font-family:monospace;font-weight:800;color:#07c160;">+${Number(r.total_return_pct).toFixed(1)}%</td>
        <td style="text-align:right;font-family:monospace;font-weight:700;">+${Number(r.cagr_pct).toFixed(2)}%</td>
        <td style="text-align:right;font-family:monospace;color:#e03c3c;">${Number(r.max_drawdown_pct).toFixed(2)}%</td>
        <td style="text-align:right;font-family:monospace;font-weight:700;">${recentStr}</td>
        <td style="text-align:right;font-family:monospace;">${Number(r.sharpe_ratio).toFixed(2)} / <strong style="color:var(--accent);">${Number(r.calmar_ratio).toFixed(2)}</strong></td>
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
        <td><em>基准对照：纯持成长100 (980080) / 价值100 (980081)</em></td>
        <td colspan="2" style="text-align:center;color:var(--text-muted);">买入并持有（未轮动）</td>
        <td style="text-align:right;font-family:monospace;font-weight:700;">+${Number(ib.benchmark_num_return_pct).toFixed(1)}%</td>
        <td colspan="6" style="color:var(--text-muted);font-size:0.8rem;">同期纯持价值100价格指数 +${Number(ib.benchmark_den_return_pct).toFixed(1)}%（不含每年约 4%~5% 高股息再投资）</td>
      </tr>
    `);
  }
  tbody.innerHTML = htmlRows.join('');
}

function renderCniSwitchesTable(tbodyId, switches) {
  const tbody = document.getElementById(tbodyId);
  if (!tbody) return;
  if (!switches || switches.length === 0) {
    tbody.innerHTML = `<tr><td colspan="8" style="text-align:center;padding:30px;color:var(--text-muted)">截至当前日期暂无触发记录</td></tr>`;
    return;
  }

  tbody.innerHTML = switches.map(sw => {
    const isLow = sw.to_code === '159259';
    const badgeCls = isLow ? 'status-buy' : 'status-sell';
    const legRet = formatPct(sw.leg_return_pct);
    const basisTag = sw.leg_return_basis ? ` <span style="font-size:0.72rem;color:var(--text-muted);font-weight:400;">(${sw.leg_return_basis})</span>` : '';
    const priceText = sw.etf_price != null ? Number(sw.etf_price).toFixed(3) : '--';
    const pctTag = sw.rolling_pct != null ? ` <span style="font-size:0.74rem;color:var(--text-muted);">(${sw.rolling_pct}%)</span>` : '';

    return `
      <tr>
        <td style="font-family:monospace;font-weight:600;">${sw.date}</td>
        <td style="text-align:right;font-family:monospace;font-weight:700;color:${isLow ? '#07c160' : '#e03c3c'};">${Number(sw.ratio).toFixed(4)}${pctTag}</td>
        <td style="text-align:right;font-family:monospace;">${Number(sw.num_price).toFixed(2)}</td>
        <td style="text-align:right;font-family:monospace;">${Number(sw.den_price).toFixed(2)}</td>
        <td><span class="status-badge ${badgeCls}">全仓买入 ${sw.to_name} (${sw.to_code})</span></td>
        <td style="text-align:right;font-family:monospace;">${priceText}</td>
        <td style="text-align:right;color:var(--text-secondary);">${sw.holding_days} 天 (${sw.end_date})</td>
        <td style="text-align:right;font-family:monospace;font-weight:700;color:${legRet.color};">${legRet.text}${basisTag}</td>
      </tr>
    `;
  }).join('');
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

    const w = item.target_weight != null ? Number(item.target_weight) : (activeHoldingCode && item.code === activeHoldingCode ? 1 : (item.is_target ? 1 : 0));
    const isTarget = activeHoldingCode ? item.code === activeHoldingCode : w > 0;
    let statusText = item.status || (item.kind === 'index' ? '比值基准' : (isTarget ? '★ 当前持仓' : '空仓待机'));
    if (activeHoldingCode && item.kind === 'etf') {
      statusText = item.code === activeHoldingCode ? '★ 当前 100% 满仓' : '空仓待机';
    }

    let hintText = item.trigger_hint || '';
    if (thresholds && item.kind === 'etf') {
      hintText = item.code === lowEtfCode
        ? `今日下轨 x₂ < ${Number(thresholds.low).toFixed(2)}`
        : `今日上轨 x₂ > ${Number(thresholds.high).toFixed(2)}`;
    }

    let statusBadge = `<span class="status-badge status-normal">${statusText}</span>`;
    if (isTarget) {
      let cls = item.code === lowEtfCode ? 'status-buy' : 'status-sell';
      if (!activeHoldingCode && w > 0.01 && w < 0.99) cls = 'status-mix';
      statusBadge = `<span class="status-badge ${cls}">${statusText}</span>`;
    }

    return `
      <tr class="${isTarget ? 'row-target' : ''}">
        <td style="font-family:monospace;color:var(--text-muted);">${item.code}</td>
        <td><a href="${url}" target="_blank" rel="noopener noreferrer" class="stock-link">${item.name}</a></td>
        <td style="color:var(--text-secondary);font-size:0.83rem;">${item.role}</td>
        <td style="text-align:right;font-family:monospace;font-weight:700;">${Number(item.price).toFixed(decimals)}</td>
        <td style="text-align:right;font-weight:600;color:${c1.color};">${c1.text}</td>
        <td style="text-align:right;color:${c5.color};">${c5.text}</td>
        <td style="text-align:right;color:${c20.color};">${c20.text}</td>
        <td style="text-align:right;color:${c60.color};">${c60.text}</td>
        <td style="text-align:right;font-family:monospace;font-size:0.81rem;color:var(--text-muted);">${rangeStr}</td>
        <td style="text-align:center;">
          <div>${statusBadge}</div>
          <div style="font-size:0.73rem;color:var(--text-muted);margin-top:3px;">${hintText}</div>
        </td>
      </tr>
    `;
  }).join('');
}

// ════════════════════════════════════════════════════════════════════════════
// 📊  增强版交互式 Canvas 比值图表控制器（支持四档水平线 & 动态滚动通道）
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
    const pad = { top: 20, right: 58, bottom: 32, left: 16 };
    const plotW = width - pad.left - pad.right;
    const plotH = height - pad.top - pad.bottom;

    const allVals = series.map(d => d.ratio);
    if (th.mode === 'rolling') {
      series.forEach(d => {
        if (d.bandLow != null) allVals.push(d.bandLow);
        if (d.bandHigh != null) allVals.push(d.bandHigh);
      });
    } else {
      allVals.push(th.low * 0.96, th.high * 1.04);
    }

    let minY = Math.min(...allVals);
    let maxY = Math.max(...allVals);
    const ySpan = Math.max(0.05, maxY - minY);
    minY -= ySpan * 0.06;
    maxY += ySpan * 0.06;

    const xOf = idx => pad.left + (idx / (series.length - 1)) * plotW;
    const yOf = val => pad.top + ((maxY - val) / (maxY - minY)) * plotH;

    // Background grid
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

    const drawHLine = (val, color, label, dash = [6, 5], alpha = 1) => {
      const y = yOf(val);
      if (y < pad.top || y > pad.top + plotH) return;
      ctx.save();
      ctx.globalAlpha = alpha;
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.5;
      ctx.setLineDash(dash);
      ctx.beginPath();
      ctx.moveTo(pad.left, y);
      ctx.lineTo(pad.left + plotW, y);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = color;
      ctx.font = 'bold 11px monospace';
      ctx.fillText(label, pad.left + 6, Math.max(pad.top + 8, y - 8));
      ctx.restore();
    };

    if (th.mode === 'tiered') {
      const yL2 = yOf(th.low2);
      const yH2 = yOf(th.high2);
      if (yH2 > pad.top) {
        ctx.fillStyle = 'rgba(224, 60, 60, 0.07)';
        ctx.fillRect(pad.left, pad.top, plotW, Math.min(plotH, yH2 - pad.top));
      }
      if (yL2 < pad.top + plotH) {
        const sY = Math.max(pad.top, yL2);
        ctx.fillStyle = 'rgba(7, 193, 96, 0.08)';
        ctx.fillRect(pad.left, sY, plotW, pad.top + plotH - sY);
      }
      drawHLine(th.low2, '#07c160', `${th.low2.toFixed(2)} (满仓159915)`, [6, 4], 1);
      drawHLine(th.low1, '#07c160', `${th.low1.toFixed(2)} (建50%)`, [3, 4], 0.65);
      drawHLine(th.high1, '#e03c3c', `${th.high1.toFixed(2)} (止盈50%)`, [3, 4], 0.65);
      drawHLine(th.high2, '#e03c3c', `${th.high2.toFixed(2)} (满仓512890)`, [6, 4], 1);
    } else if (th.mode === 'rolling') {
      // Dynamic curving rolling quantile bands
      const drawBandCurve = (field, color, labelTxt) => {
        ctx.save();
        ctx.strokeStyle = color;
        ctx.lineWidth = 1.6;
        ctx.setLineDash([6, 4]);
        ctx.beginPath();
        let started = false;
        let lastX = 0, lastY = 0;
        series.forEach((d, idx) => {
          const v = d[field];
          if (v == null) return;
          const x = xOf(idx), y = yOf(v);
          if (!started) { ctx.moveTo(x, y); started = true; }
          else ctx.lineTo(x, y);
          lastX = x; lastY = y;
        });
        ctx.stroke();
        ctx.setLineDash([]);
        if (started) {
          ctx.fillStyle = color;
          ctx.font = 'bold 11px monospace';
          ctx.textAlign = 'right';
          ctx.fillText(labelTxt, Math.min(pad.left + plotW - 4, lastX - 4), Math.max(pad.top + 10, lastY - 8));
        }
        ctx.restore();
      };
      // Subtle translucent channel fill between dynamic bandLow and bandHigh
      ctx.save();
      ctx.fillStyle = 'rgba(136, 136, 160, 0.07)';
      ctx.beginPath();
      const validPts = series.map((d, idx) => ({ d, idx })).filter(o => o.d.bandLow != null && o.d.bandHigh != null);
      if (validPts.length > 1) {
        validPts.forEach((o, k) => {
          const x = xOf(o.idx), y = yOf(o.d.bandHigh);
          if (k === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        });
        for (let k = validPts.length - 1; k >= 0; k--) {
          const o = validPts[k];
          ctx.lineTo(xOf(o.idx), yOf(o.d.bandLow));
        }
        ctx.closePath();
        ctx.fill();
      }
      ctx.restore();

      drawBandCurve('bandLow', '#07c160', `动态${th.qLow}%轨 (${Number(th.low).toFixed(2)})`);
      drawBandCurve('bandHigh', '#e03c3c', `动态${th.qHigh}%轨 (${Number(th.high).toFixed(2)})`);
    } else {
      const yLow = yOf(th.low);
      const yHigh = yOf(th.high);
      if (yHigh > pad.top) {
        ctx.fillStyle = 'rgba(224, 60, 60, 0.07)';
        ctx.fillRect(pad.left, pad.top, plotW, Math.min(plotH, yHigh - pad.top));
      }
      if (yLow < pad.top + plotH) {
        const sY = Math.max(pad.top, yLow);
        ctx.fillStyle = 'rgba(7, 193, 96, 0.08)';
        ctx.fillRect(pad.left, sY, plotW, pad.top + plotH - sY);
      }
      drawHLine(th.low, '#07c160', `${th.low.toFixed(2)} (买${th.lowCode})`);
      drawHLine(th.high, '#e03c3c', `${th.high.toFixed(2)} (买${th.highCode})`);
    }

    // Ratio curve
    ctx.strokeStyle = accentCol;
    ctx.lineWidth = 2;
    ctx.lineJoin = 'round';
    ctx.beginPath();
    points = series.map((d, idx) => {
      const x = xOf(idx);
      const y = yOf(d.ratio);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
      return { x, y, ...d };
    });
    ctx.stroke();

    // Switch markers
    const switchMap = new Map();
    getSwitches().forEach(sw => switchMap.set(sw.date, sw));
    points.forEach(pt => {
      const sw = switchMap.get(pt.date);
      if (!sw) return;
      let fill = '#e03c3c';
      if (sw.to_code === th.lowCode) fill = '#07c160';
      else if (th.mixCode && sw.to_code === th.mixCode) fill = '#f5a623';
      ctx.fillStyle = fill;
      ctx.beginPath();
      ctx.arc(pt.x, pt.y, 4.8, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = '#ffffff';
      ctx.lineWidth = 1.5;
      ctx.stroke();
    });

    // X-axis date ticks
    ctx.fillStyle = textMuted;
    ctx.font = '11px monospace';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    const tickCount = Math.min(6, series.length);
    for (let i = 0; i < tickCount; i++) {
      const idx = Math.round((i / Math.max(1, tickCount - 1)) * (series.length - 1));
      ctx.fillText(series[idx].date.slice(0, 7), xOf(idx), pad.top + plotH + 10);
    }
  }

  const canvas = document.getElementById(canvasId);
  const tooltip = document.getElementById(tooltipId);
  if (canvas && tooltip) {
    canvas.addEventListener('mousemove', e => {
      if (!points.length) return;
      const rect = canvas.getBoundingClientRect();
      const mx = e.clientX - rect.left;
      let best = points[0];
      let bestDist = Math.abs(mx - best.x);
      for (let i = 1; i < points.length; i++) {
        const d = Math.abs(mx - points[i].x);
        if (d < bestDist) { bestDist = d; best = points[i]; }
      }
      const labels = getNumDenLabels();
      const bandHtml = (best.bandLow != null && best.bandHigh != null)
        ? `<div>动态通道：<strong>[${Number(best.bandLow).toFixed(2)}, ${Number(best.bandHigh).toFixed(2)}]</strong>${best.rollPct != null ? ` (${best.rollPct}%)` : ''}</div>`
        : '';

      tooltip.style.display = 'block';
      tooltip.innerHTML = `
        <div style="font-weight:800;margin-bottom:4px;font-family:monospace;">${best.date}</div>
        <div>${labels.ratioName}：<strong>${best.ratio.toFixed(4)}</strong></div>
        ${bandHtml}
        <div>${labels.num}：${best.num.toFixed(2)}</div>
        <div>${labels.den}：${best.den.toFixed(2)}</div>
        <div style="margin-top:4px;color:var(--text-secondary);">策略持仓：<strong>${getHoldingLabel(best.holding)}</strong></div>
      `;
      const tw = tooltip.offsetWidth || 195;
      const left = best.x + tw + 18 > rect.width ? Math.max(8, best.x - tw - 12) : best.x + 12;
      const top = Math.max(8, Math.min(rect.height - 125, best.y - 45));
      tooltip.style.left = `${left}px`;
      tooltip.style.top = `${top}px`;
    });

    canvas.addEventListener('mouseleave', () => {
      tooltip.style.display = 'none';
    });
  }

  return { draw };
}

function showErrorState(msg) {
  ['decisionCard', 'cniDecisionCard'].forEach(id => {
    const el = document.getElementById(id);
    if (el) {
      el.innerHTML = `
        <div class="signal-status-box"><span class="signal-badge signal-empty">数据未就绪</span></div>
        <p class="signal-desc-text">${msg}</p>
      `;
    }
  });
}
