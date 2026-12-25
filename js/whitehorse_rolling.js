document.addEventListener('DOMContentLoaded', () => {
  const tableBody = document.getElementById('table-rolling');
  const updateTimeEl = document.getElementById('updateTime');
  const historyDateInput = document.getElementById('historyDateInput');
  const btnResetDate = document.getElementById('btnResetDate');
  const searchInput = document.getElementById('stockSearchInput');
  const tierPills = document.getElementById('tierPills');
  const tableCountMeta = document.getElementById('tableCountMeta');
  const excludedList = document.getElementById('excludedList');

  let cachedAll = [];
  let activeFilter = 'all';

  function showLoading() {
    tableBody.innerHTML = `<tr><td colspan="13" style="text-align:center;padding:40px;color:var(--text-muted);">正在加载滚动分位数据...</td></tr>`;
  }

  function getStatusClass(status) {
    if (status.includes('买入') || status.includes('加仓')) return 'status-buy';
    if (status.includes('卖出')) return 'status-sell';
    if (status.includes('到位') || status.includes('待稳')) return 'status-near';
    return 'status-normal';
  }

  function getTierTagClass(tier) {
    if (tier === '高价/低波') return 'tag-high';
    if (tier === '中价/中波') return 'tag-mid';
    return 'tag-low';
  }

  function getEastMoneyUrl(code) {
    if (!code) return '#';
    const clean = String(code).trim().toLowerCase().replace(/^(sh|sz|bj)/, '');
    let prefix = 'sz';
    if (clean.startsWith('6') || clean.startsWith('5') || clean.startsWith('9')) {
      prefix = 'sh';
    } else if (clean.startsWith('8') || clean.startsWith('4')) {
      prefix = 'bj';
    }
    return `https://quote.eastmoney.com/${prefix}${clean}.html`;
  }

  function renderSignalList(containerId, countId, list, mode) {
    const container = document.getElementById(containerId);
    const countEl = document.getElementById(countId);
    if (!container || !countEl) return;
    countEl.textContent = list.length;
    if (list.length === 0) {
      container.innerHTML = `<li class="wh-signal-item empty-signal">暂无信号</li>`;
      return;
    }
    container.innerHTML = list.map(item => {
      const chg = item.change_pct != null ? Number(item.change_pct) : null;
      const chgHtml = chg != null
        ? `<span style="font-size:0.78rem;font-weight:600;color:${chg > 0 ? '#e03c3c' : (chg < 0 ? '#07c160' : 'inherit')}">${chg > 0 ? '+' : ''}${chg.toFixed(2)}%</span>`
        : '';
      const url = getEastMoneyUrl(item.code);
      let subLine = '';
      if (mode === 'sell') {
        subLine = `<div class="wh-stock-gap" style="color:#e03c3c">价/MA120 ${Number(item.ratio).toFixed(3)} ≥ 卖线 ${Number(item.sell_ratio).toFixed(3)} (${Number(item.sell).toFixed(2)})</div>`;
      } else if (item.status === '破位待稳') {
        subLine = `<div class="wh-stock-gap" style="color:#d97706">破位待稳 · 待站上MA5 ${Number(item.ma5).toFixed(2)}</div>`;
      } else if (mode === 'buy') {
        const tgt = item.status === '二批加仓' ? `买2 ${Number(item.buy2).toFixed(2)} (${Number(item.buy2_ratio).toFixed(3)}×)` : `买1 ${Number(item.buy1).toFixed(2)} (${Number(item.buy1_ratio).toFixed(3)}×)`;
        subLine = `<div class="wh-stock-gap" style="color:#07c160">已站上MA5 · ${tgt}</div>`;
      } else {
        subLine = `<div class="wh-stock-gap" style="color:#d97706">距买1 (${Number(item.buy1).toFixed(2)}) 仅 +${Number(item.to_buy1_pct).toFixed(2)}%</div>`;
      }
      const watchBadge = item.watch_note ? `<span class="mini-tag tag-watch">${item.watch_note}</span>` : '';
      return `
        <li class="wh-signal-item">
          <div class="wh-stock-info">
            <a href="${url}" target="_blank" rel="noopener noreferrer" class="stock-link">
              <span class="wh-stock-name">${item.emoji || ''} ${item.name || item.code}${watchBadge}</span>
            </a>
            <span class="wh-stock-code">${item.code} · ${item.sector || ''} · ${item.vol_tier || ''}</span>
          </div>
          <div>
            <div class="wh-stock-target">${Number(item.price).toFixed(2)} ${chgHtml}</div>
            ${subLine}
          </div>
        </li>
      `;
    }).join('');
  }

  function renderRow(item) {
    const chg = item.change_pct != null ? Number(item.change_pct) : null;
    const chgColor = chg != null ? (chg > 0 ? '#e03c3c' : (chg < 0 ? '#07c160' : 'inherit')) : 'inherit';
    const chgText = chg != null ? `${chg > 0 ? '+' : ''}${chg.toFixed(2)}%` : '--';

    const divYield = item.dividend_yield != null ? Number(item.dividend_yield) : 0;
    let divCol = '<td style="text-align:right;color:var(--text-muted)">--</td>';
    if (divYield > 0) {
      const tip = item.dividend_desc ? `近1年每股派${Number(item.dividend_per_share || 0).toFixed(3)}元 (${item.dividend_desc})` : `股息率 ${divYield.toFixed(2)}%`;
      if (divYield >= 4.5) {
        divCol = `<td style="text-align:right;font-weight:700;color:#07c160;" title="${tip}"><span style="background:rgba(7,193,96,0.12);padding:2px 6px;border-radius:4px;">${divYield.toFixed(2)}% 🔥</span></td>`;
      } else {
        divCol = `<td style="text-align:right;font-weight:600;" title="${tip}">${divYield.toFixed(2)}%</td>`;
      }
    }

    const valid = item.status !== '数据失效' && Number(item.price) > 0;
    const url = getEastMoneyUrl(item.code);
    const tierBadge = item.vol_tier ? `<span class="mini-tag ${getTierTagClass(item.vol_tier)}">${item.vol_tier}</span>` : '';
    const watchBadge = item.watch_note ? `<span class="mini-tag tag-watch">${item.watch_note}</span>` : '';
    const devSign = Number(item.ma120_dev_pct) > 0 ? '+' : '';
    const toB1Val = Number(item.to_buy1_pct);
    const toB1Color = toB1Val <= 0 ? '#07c160' : (toB1Val <= 3 ? '#d97706' : 'var(--text-primary)');
    const ma5Color = item.ma5_turned ? '#07c160' : 'var(--text-muted)';

    return `
      <tr>
        <td><span style="color:var(--text-muted);font-size:0.8rem">${item.code}</span></td>
        <td style="font-weight:600">
          <a href="${url}" target="_blank" rel="noopener noreferrer" class="stock-link" title="东方财富实时行情">
            ${item.emoji || ''} ${item.name || item.code}
          </a>
          ${tierBadge}${watchBadge}
          <span class="sub-ratio">${item.sector || ''} · 窗口 ${item.roll_days || 0}日</span>
        </td>
        <td style="text-align:right;font-weight:700">${valid ? Number(item.price).toFixed(2) : '--'}</td>
        <td style="text-align:right;color:${chgColor};font-weight:600">${valid ? chgText : '--'}</td>
        ${divCol}
        <td style="text-align:right;font-weight:600">
          ${valid ? Number(item.ratio).toFixed(3) : '--'}
          <span class="sub-ratio">MA120 ${valid ? `${devSign}${Number(item.ma120_dev_pct).toFixed(2)}%` : '--'}</span>
        </td>
        <td style="text-align:right;font-weight:700;color:${toB1Color}">${valid ? `${toB1Val > 0 ? '+' : ''}${toB1Val.toFixed(2)}%` : '--'}</td>
        <td style="text-align:right;color:#07c160;font-weight:600">
          ${valid ? Number(item.buy1).toFixed(2) : '--'}
          <span class="sub-ratio">${valid ? `${Number(item.buy1_ratio).toFixed(3)}×` : ''}</span>
        </td>
        <td style="text-align:right;color:#07c160">
          ${valid ? Number(item.buy2).toFixed(2) : '--'}
          <span class="sub-ratio">${valid ? `${Number(item.buy2_ratio).toFixed(3)}×` : ''}</span>
        </td>
        <td style="text-align:right">${valid ? Number(item.ma120).toFixed(2) : '--'}</td>
        <td style="text-align:right;color:${ma5Color}" title="${item.ma5_turned ? '现价已站上 MA5' : '现价仍在 MA5 下方'}">
          ${valid ? Number(item.ma5).toFixed(2) : '--'}
          <span class="sub-ratio">${valid ? (item.ma5_turned ? '已站上' : '下方') : ''}</span>
        </td>
        <td style="text-align:right;color:#e03c3c;font-weight:600">
          ${valid ? Number(item.sell).toFixed(2) : '--'}
          <span class="sub-ratio">${valid ? `${Number(item.sell_ratio).toFixed(3)}×` : ''}</span>
        </td>
        <td style="text-align:center"><span class="status-badge ${getStatusClass(item.status || '正常')}">${item.status || '正常'}</span></td>
      </tr>
    `;
  }

  function applyFilters() {
    const q = (searchInput.value || '').trim().toLowerCase();
    const filtered = cachedAll.filter(item => {
      if (activeFilter === 'signal' && item.status === '正常') return false;
      if (activeFilter === 'watch' && !item.watch_note) return false;
      if (['高价/低波', '中价/中波', '低价/高波'].includes(activeFilter) && item.vol_tier !== activeFilter) return false;
      if (q) {
        const hay = `${item.code} ${item.name} ${item.sector || ''} ${item.vol_tier || ''} ${item.status || ''}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    tableCountMeta.textContent = `(显示 ${filtered.length} / ${cachedAll.length} 只 · 按距买点1空间升序)`;
    if (filtered.length === 0) {
      tableBody.innerHTML = `<tr><td colspan="13" style="text-align:center;padding:32px;color:var(--text-muted);">当前筛选条件下暂无标的</td></tr>`;
      return;
    }
    tableBody.innerHTML = filtered.map(renderRow).join('');
  }

  async function loadData(targetDate) {
    showLoading();
    const baseUrl = targetDate
      ? `data/history/whitehorse_rolling_data_${targetDate}.json`
      : 'data/whitehorse_rolling_data.json';

    try {
      const res = await fetch(`${baseUrl}?_t=${Date.now()}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();

      updateTimeEl.innerHTML = `✅ 数据基准日期: <strong style="color:var(--text-primary)">${data.target_date || '--'}</strong> (更新时间: ${data.update_time || '--'})`;

      const sigs = data.signals || {};
      const allBuys = [...(sigs.buy2 || []), ...(sigs.buy || [])];
      renderSignalList('list-buy', 'count-buy', allBuys, 'buy');
      renderSignalList('list-near', 'count-near', sigs.near || [], 'near');
      renderSignalList('list-sell', 'count-sell', sigs.sell || [], 'sell');

      cachedAll = Array.isArray(data.all_status) ? data.all_status : [];
      applyFilters();

      const excl = Array.isArray(data.excluded_stocks) ? data.excluded_stocks : [];
      excludedList.innerHTML = excl.length
        ? excl.map(e => `<div>• <strong>${e.code} ${e.name}</strong>：${e.reason}</div>`).join('')
        : '<div>无剔除标的</div>';
    } catch (e) {
      console.error(e);
      updateTimeEl.innerHTML = `❌ 加载滚动分位数据失败（该日期可能暂无历史快照）`;
      tableBody.innerHTML = `<tr><td colspan="13" style="text-align:center;padding:40px;color:#e03c3c;">加载失败：${e.message}</td></tr>`;
    }
  }

  tierPills.addEventListener('click', (e) => {
    const btn = e.target.closest('.tier-pill');
    if (!btn) return;
    tierPills.querySelectorAll('.tier-pill').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    activeFilter = btn.dataset.filter || 'all';
    applyFilters();
  });

  searchInput.addEventListener('input', applyFilters);

  historyDateInput.addEventListener('change', (e) => {
    const selected = e.target.value;
    if (selected) {
      btnResetDate.style.display = 'inline-block';
      loadData(selected);
    }
  });

  btnResetDate.addEventListener('click', () => {
    historyDateInput.value = '';
    btnResetDate.style.display = 'none';
    loadData(null);
  });

  loadData(null);
});
