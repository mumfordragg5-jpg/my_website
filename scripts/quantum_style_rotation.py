#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
创业板 / 红利低波 比值轮动量化策略脚本
==========================================
策略规则：
  - 创业板指数参考：399006（创业板指）
  - 红利低波指数参考：H30269（中证红利低波动指数）
  - 核心比值指标：x = 创业板指数(399006) / 红利低波指数(H30269)
  - 触发信号：
      * x < 0.19：全仓买入创业板指数 ETF（推荐 159915）
      * x > 0.34：全仓买入红利低波指数 ETF（推荐 512890）
      * 0.19 <= x <= 0.34：处于缓冲持有区，维持最近一次触发的持仓不变

运行示例：
  python scripts/quantum_style_rotation.py --once --no-publish
  python scripts/quantum_style_rotation.py --once --date 2026-05-07 --no-publish --no-notify
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import math
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import requests

# ════════════════════════════════════════════════════════════════════════════
# ⚙️  策略核心参数配置
# ════════════════════════════════════════════════════════════════════════════

LOW_THRESHOLD = 0.19   # x < 0.19 -> 全仓创业板 ETF (159915)
HIGH_THRESHOLD = 0.34  # x > 0.34 -> 全仓红利低波 ETF (512890)
NEAR_PCT = 5.0         # 距离切换阈值 <= 5% 时标记为临近预警

INDEX_CYB_CODE = "399006"
INDEX_HL_CODE = "H30269"
ETF_CYB_CODE = "159915"
ETF_HL_CODE = "512890"

ASSET_META: Dict[str, Dict[str, str]] = {
    INDEX_CYB_CODE: {
        "name": "创业板指",
        "secid": "0.399006",
        "tx_symbol": "sz399006",
        "role": "基准指数（比值分子）",
        "kind": "index",
    },
    INDEX_HL_CODE: {
        "name": "红利低波",
        "secid": "2.H30269",
        "tx_symbol": "",
        "role": "基准指数（比值分母）",
        "kind": "index",
    },
    ETF_CYB_CODE: {
        "name": "创业板 ETF",
        "secid": "0.159915",
        "tx_symbol": "sz159915",
        "role": f"x < {LOW_THRESHOLD:.2f} 全仓推荐",
        "kind": "etf",
    },
    ETF_HL_CODE: {
        "name": "红利低波 ETF",
        "secid": "1.512890",
        "tx_symbol": "sh512890",
        "role": f"x > {HIGH_THRESHOLD:.2f} 全仓推荐",
        "kind": "etf",
    },
}

DEFAULT_DINGTALK_TOKEN = "404c247b5758dfbd6639e8476ca9a64ccb307daeee5b219387246762cd68503d"

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/133.0.0.0 Safari/537.36"
)


# ════════════════════════════════════════════════════════════════════════════
# 🌐  多源 HTTP 请求与行情抓取
# ════════════════════════════════════════════════════════════════════════════

def _http_get(
    url: str,
    params: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = 10,
) -> requests.Response:
    """优先直连请求国内行情接口，如受阻则回退系统代理。"""
    req_headers = {"User-Agent": _UA}
    if headers:
        req_headers.update(headers)

    last_err: Optional[Exception] = None
    for trust_env in (False, True):
        try:
            with requests.Session() as sess:
                sess.trust_env = trust_env
                resp = sess.get(url, params=params, headers=req_headers, timeout=timeout)
                resp.raise_for_status()
                return resp
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"HTTP 请求失败 ({url}): {last_err}")


def fetch_eastmoney_kline(secid: str, limit: int = 4000, fqt: int = 1) -> pd.DataFrame:
    """从东方财富拉取日 K 线（支持指数如 2.H30269 与 ETF 前复权）。"""
    url = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
    params = {
        "secid": secid,
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
        "klt": "101",
        "fqt": str(fqt),
        "end": "20500101",
        "lmt": str(limit),
    }
    try:
        data = _http_get(url, params=params, timeout=20).json()
        klines = (data.get("data") or {}).get("klines") or []
        rows = []
        for line in klines:
            parts = line.split(",")
            if len(parts) < 5:
                continue
            rows.append({
                "date": parts[0],
                "open": float(parts[1]),
                "close": float(parts[2]),
                "high": float(parts[3]),
                "low": float(parts[4]),
            })
        if not rows:
            return pd.DataFrame()
        df = pd.DataFrame(rows)
        df["date"] = df["date"].astype(str).str.slice(0, 10)
        return df.drop_duplicates(subset=["date"]).sort_values("date").reset_index(drop=True)
    except Exception as exc:
        logging.warning("东方财富 K 线获取失败 (%s): %s", secid, exc)
        return pd.DataFrame()


def fetch_csindex_kline(index_code: str, start_date: str = "20140101") -> pd.DataFrame:
    """从中证指数官网拉取 H30269 官方历史行情作为容灾备份。"""
    url = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
    end_date = (datetime.datetime.now() + datetime.timedelta(days=1)).strftime("%Y%m%d")
    params = {
        "indexCode": index_code,
        "startDate": start_date,
        "endDate": end_date,
    }
    try:
        data = _http_get(url, params=params, timeout=12).json()
        items = data.get("data") or []
        rows = []
        for item in items:
            raw_d = str(item.get("tradeDate", "")).strip()
            if len(raw_d) != 8:
                continue
            date_str = f"{raw_d[:4]}-{raw_d[4:6]}-{raw_d[6:8]}"
            close_v = item.get("close")
            if close_v is None:
                continue
            rows.append({
                "date": date_str,
                "open": float(item.get("open") or close_v),
                "close": float(close_v),
                "high": float(item.get("high") or close_v),
                "low": float(item.get("low") or close_v),
            })
        if not rows:
            return pd.DataFrame()
        df = pd.DataFrame(rows)
        return df.drop_duplicates(subset=["date"]).sort_values("date").reset_index(drop=True)
    except Exception as exc:
        logging.warning("中证指数官网 K 线获取失败 (%s): %s", index_code, exc)
        return pd.DataFrame()


def fetch_tencent_kline(tx_symbol: str, limit: int = 800) -> pd.DataFrame:
    """从腾讯财经拉取前复权日 K 线作为容灾备份。"""
    if not tx_symbol:
        return pd.DataFrame()
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={tx_symbol},day,,,{limit},qfq"
    try:
        data = _http_get(url, timeout=10).json()
        sym_data = (data.get("data") or {}).get(tx_symbol) or {}
        day_list = sym_data.get("qfqday") or sym_data.get("day") or []
        rows = []
        for item in day_list:
            if len(item) < 5:
                continue
            rows.append({
                "date": str(item[0])[:10],
                "open": float(item[1]),
                "close": float(item[2]),
                "high": float(item[3]),
                "low": float(item[4]),
            })
        if not rows:
            return pd.DataFrame()
        df = pd.DataFrame(rows)
        return df.drop_duplicates(subset=["date"]).sort_values("date").reset_index(drop=True)
    except Exception as exc:
        logging.warning("腾讯 K 线获取失败 (%s): %s", tx_symbol, exc)
        return pd.DataFrame()


def get_kline_with_fallback(code: str) -> pd.DataFrame:
    """带多源容灾的日 K 线抓取。"""
    meta = ASSET_META[code]
    fqt = 0 if meta["kind"] == "index" else 1
    df = fetch_eastmoney_kline(meta["secid"], limit=4000, fqt=fqt)
    if not df.empty:
        return df

    if code == INDEX_HL_CODE:
        df = fetch_csindex_kline(INDEX_HL_CODE)
        if not df.empty:
            return df

    if meta["tx_symbol"]:
        df = fetch_tencent_kline(meta["tx_symbol"], limit=2000)
        if not df.empty:
            return df

    return pd.DataFrame()


def fetch_realtime_quotes() -> Tuple[Dict[str, Dict[str, Any]], Optional[str]]:
    """获取 4 个核心标的实时行情，并尽力提取最新交易日期。"""
    quotes: Dict[str, Dict[str, Any]] = {}
    quote_trade_date: Optional[str] = None

    # 1. 东方财富批量快照（支持 H30269）
    secids = ",".join(meta["secid"] for meta in ASSET_META.values())
    em_url = (
        "https://push2.eastmoney.com/api/qt/ulist.np/get"
        f"?fltt=2&secids={secids}&fields=f12,f14,f2,f3,f4,f15,f16,f17,f18"
    )
    try:
        resp = _http_get(em_url, timeout=8).json()
        for item in (resp.get("data") or {}).get("diff") or []:
            code = str(item.get("f12", "")).strip()
            price = item.get("f2")
            if code in ASSET_META and price not in (None, "-", ""):
                quotes[code] = {
                    "code": code,
                    "name": ASSET_META[code]["name"],
                    "price": float(price),
                    "change_pct": float(item.get("f3") or 0.0),
                    "high": float(item.get("f15") or price),
                    "low": float(item.get("f16") or price),
                    "open": float(item.get("f17") or price),
                    "prev_close": float(item.get("f18") or price),
                }
    except Exception as exc:
        logging.warning("东方财富实时快照获取异常: %s", exc)

    # 2. 腾讯财经实时快照（补充缺少标的并校验交易日期）
    tx_codes = [c for c, m in ASSET_META.items() if m["tx_symbol"]]
    tx_query = ",".join(ASSET_META[c]["tx_symbol"] for c in tx_codes)
    try:
        resp = _http_get(
            f"https://qt.gtimg.cn/q={tx_query}",
            headers={"Referer": "https://gu.qq.com"},
            timeout=8,
        )
        resp.encoding = "gbk"
        for line in resp.text.strip().split(";"):
            m = re.match(r'v_(\w+)="([^"]*)"', line.strip())
            if not m:
                continue
            parts = m.group(2).split("~")
            if len(parts) < 35:
                continue
            raw_code = parts[2].strip()
            ts = parts[30].strip() if len(parts) > 30 else ""
            if len(ts) >= 8 and ts[:8].isdigit():
                quote_trade_date = f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}"
            if raw_code in ASSET_META and raw_code not in quotes and parts[3]:
                price = float(parts[3])
                quotes[raw_code] = {
                    "code": raw_code,
                    "name": ASSET_META[raw_code]["name"],
                    "price": price,
                    "change_pct": float(parts[32]) if parts[32] else 0.0,
                    "high": float(parts[33]) if parts[33] else price,
                    "low": float(parts[34]) if parts[34] else price,
                    "open": float(parts[5]) if parts[5] else price,
                    "prev_close": float(parts[4]) if parts[4] else price,
                }
    except Exception as exc:
        logging.warning("腾讯实时快照获取异常: %s", exc)

    return quotes, quote_trade_date


def merge_realtime_into_kline(
    df: pd.DataFrame,
    quote: Optional[Dict[str, Any]],
    quote_date: Optional[str],
    target_date: str,
) -> pd.DataFrame:
    """仅当实时行情属于当前目标交易日时，将其合并进 K 线序列。"""
    if df.empty:
        return df

    sliced = df[df["date"] <= target_date].copy().reset_index(drop=True)
    if not quote or quote.get("price", 0) <= 0:
        return sliced

    today_str = datetime.datetime.now().strftime("%Y-%m-%d")
    if target_date != today_str:
        return sliced

    effective_date = quote_date or today_str
    if effective_date > target_date:
        return sliced

    price = float(quote["price"])
    open_p = float(quote.get("open") or price)
    high_p = float(quote.get("high") or price)
    low_p = float(quote.get("low") or price)

    if sliced.empty:
        return pd.DataFrame([{"date": effective_date, "open": open_p, "close": price, "high": high_p, "low": low_p}])

    last_date = sliced["date"].iloc[-1]
    if last_date == effective_date:
        sliced.loc[sliced.index[-1], "close"] = price
        sliced.loc[sliced.index[-1], "high"] = max(float(sliced["high"].iloc[-1]), high_p)
        sliced.loc[sliced.index[-1], "low"] = min(float(sliced["low"].iloc[-1]), low_p)
    elif last_date < effective_date:
        new_row = pd.DataFrame([{"date": effective_date, "open": open_p, "close": price, "high": high_p, "low": low_p}])
        sliced = pd.concat([sliced, new_row], ignore_index=True)

    return sliced


# ════════════════════════════════════════════════════════════════════════════
# 🧠  策略核心计算：状态机、阈值推演、历史切换、动态回测
# ════════════════════════════════════════════════════════════════════════════

def _pct_change(series: pd.Series, periods: int) -> Optional[float]:
    if len(series) <= periods:
        return None
    past = float(series.iloc[-(periods + 1)])
    curr = float(series.iloc[-1])
    return round((curr / past - 1.0) * 100.0, 2) if past > 0 else None


def _build_asset_row(
    code: str,
    df: pd.DataFrame,
    quote: Optional[Dict[str, Any]],
    is_today: bool,
    target_etf: Optional[str],
    cyb_trigger_low: float,
    cyb_trigger_high: float,
    hl_trigger_low: float,
    hl_trigger_high: float,
) -> Dict[str, Any]:
    meta = ASSET_META[code]
    closes = df["close"]
    price = float(closes.iloc[-1])

    pct_1 = _pct_change(closes, 1)
    if is_today and quote and quote.get("change_pct") is not None:
        pct_1 = round(float(quote["change_pct"]), 2)
    pct_5 = _pct_change(closes, 5)
    pct_20 = _pct_change(closes, 20)
    pct_60 = _pct_change(closes, 60)

    recent_250 = df.tail(250)
    high_52w = round(float(recent_250["high"].max()), 3 if meta["kind"] == "etf" else 2)
    low_52w = round(float(recent_250["low"].min()), 3 if meta["kind"] == "etf" else 2)

    is_target = (code == target_etf)
    if meta["kind"] == "index":
        if code == INDEX_CYB_CODE:
            trigger_hint = f"跌破 {cyb_trigger_low:.2f} 买159915 / 涨破 {cyb_trigger_high:.2f} 买512890"
        else:
            trigger_hint = f"涨破 {hl_trigger_low:.2f} 买159915 / 跌破 {hl_trigger_high:.2f} 买512890"
        status = "比值基准"
    else:
        trigger_hint = f"x < {LOW_THRESHOLD:.2f} 全仓买入" if code == ETF_CYB_CODE else f"x > {HIGH_THRESHOLD:.2f} 全仓买入"
        status = "★ 当前全仓持仓" if is_target else "空仓待机"

    return {
        "code": code,
        "name": meta["name"],
        "kind": meta["kind"],
        "role": meta["role"],
        "price": round(price, 3 if meta["kind"] == "etf" else 2),
        "pct_1": pct_1,
        "pct_5": pct_5,
        "pct_20": pct_20,
        "pct_60": pct_60,
        "high_52w": high_52w,
        "low_52w": low_52w,
        "is_target": is_target,
        "status": status,
        "trigger_hint": trigger_hint,
    }


def compute_strategy_payload(
    klines: Dict[str, pd.DataFrame],
    quotes: Dict[str, Dict[str, Any]],
    quote_date: Optional[str],
    target_date: str,
) -> Dict[str, Any]:
    """基于各标的历史与当日行情计算完整策略数据载荷。"""
    today_str = datetime.datetime.now().strftime("%Y-%m-%d")
    is_today = (target_date == today_str)

    merged: Dict[str, pd.DataFrame] = {}
    for code, df in klines.items():
        merged[code] = merge_realtime_into_kline(df, quotes.get(code), quote_date, target_date)

    df_cyb = merged[INDEX_CYB_CODE]
    df_hl = merged[INDEX_HL_CODE]
    df_etf_cyb = merged[ETF_CYB_CODE]
    df_etf_hl = merged[ETF_HL_CODE]

    if df_cyb.empty or df_hl.empty:
        raise RuntimeError(f"在目标日期 {target_date} 之前缺少创业板指或红利低波指数数据。")

    cyb_map = dict(zip(df_cyb["date"], df_cyb["close"]))
    hl_map = dict(zip(df_hl["date"], df_hl["close"]))
    etf_cyb_map = dict(zip(df_etf_cyb["date"], df_etf_cyb["close"]))
    etf_hl_map = dict(zip(df_etf_hl["date"], df_etf_hl["close"]))

    overlap_dates = sorted(set(cyb_map.keys()) & set(hl_map.keys()))
    if not overlap_dates:
        raise RuntimeError("创业板指与红利低波指数无重叠交易日数据。")

    # ── 1. 状态机全历史回溯 ────────────────────────────────────────────────
    holding: Optional[str] = None
    prev_holding: Optional[str] = None
    switches: List[Dict[str, Any]] = []
    history_series: List[List[Any]] = []

    for idx, d in enumerate(overlap_dates):
        cyb_p = float(cyb_map[d])
        hl_p = float(hl_map[d])
        ratio = cyb_p / hl_p if hl_p > 0 else 0.0

        prev_state_today = holding
        if ratio < LOW_THRESHOLD:
            new_holding = ETF_CYB_CODE
        elif ratio > HIGH_THRESHOLD:
            new_holding = ETF_HL_CODE
        else:
            new_holding = holding

        if idx == len(overlap_dates) - 1:
            prev_holding = prev_state_today

        if new_holding != holding and new_holding is not None:
            reason = (
                f"比值跌破 {LOW_THRESHOLD:.2f}（{ratio:.4f}），全仓切换至创业板 ETF"
                if new_holding == ETF_CYB_CODE
                else f"比值突破 {HIGH_THRESHOLD:.2f}（{ratio:.4f}），全仓切换至红利低波 ETF"
            )
            etf_p = (
                etf_cyb_map.get(d) if new_holding == ETF_CYB_CODE else etf_hl_map.get(d)
            )
            switches.append({
                "date": d,
                "ratio": round(ratio, 4),
                "cyb_price": round(cyb_p, 2),
                "hl_price": round(hl_p, 2),
                "from_code": holding,
                "to_code": new_holding,
                "to_name": ASSET_META[new_holding]["name"],
                "etf_price": round(float(etf_p), 3) if etf_p is not None else None,
                "reason": reason,
            })
            holding = new_holding

        history_series.append([
            d,
            round(ratio, 4),
            round(cyb_p, 2),
            round(hl_p, 2),
            holding,
        ])

    # 计算每次切换持仓区间的持续天数与区间收益
    data_date = overlap_dates[-1]
    for i, sw in enumerate(switches):
        start_d = sw["date"]
        end_d = switches[i + 1]["date"] if i + 1 < len(switches) else data_date
        d_start_dt = datetime.datetime.strptime(start_d, "%Y-%m-%d").date()
        d_end_dt = datetime.datetime.strptime(end_d, "%Y-%m-%d").date()
        sw["holding_days"] = (d_end_dt - d_start_dt).days
        sw["end_date"] = "至今" if i == len(switches) - 1 else end_d

        etf_map = etf_cyb_map if sw["to_code"] == ETF_CYB_CODE else etf_hl_map
        p_start = etf_map.get(start_d)
        p_end = etf_map.get(end_d)
        if p_start and p_end and p_start > 0:
            sw["leg_return_pct"] = round((p_end / p_start - 1.0) * 100.0, 2)
        else:
            sw["leg_return_pct"] = None

    # ── 2. 当日核心比值、信号与阈值敏感度 ──────────────────────────────────
    latest_cyb = float(cyb_map[data_date])
    latest_hl = float(hl_map[data_date])
    latest_ratio = latest_cyb / latest_hl if latest_hl > 0 else 0.0
    latest_ratio_round = round(latest_ratio, 4)

    all_ratios = [row[1] for row in history_series]
    min_ratio = min(all_ratios)
    max_ratio = max(all_ratios)
    pct_rank = round(sum(1 for r in all_ratios if r <= latest_ratio) / len(all_ratios) * 100.0, 1)

    is_switch = (holding != prev_holding) and (holding is not None)

    if latest_ratio < LOW_THRESHOLD:
        zone = "BUY_159915"
        zone_label = f"低估极值区 (x < {LOW_THRESHOLD:.2f})"
    elif latest_ratio > HIGH_THRESHOLD:
        zone = "BUY_512890"
        zone_label = f"过热极值区 (x > {HIGH_THRESHOLD:.2f})"
    else:
        zone = "HOLD_BUFFER"
        zone_label = f"缓冲持有区 ({LOW_THRESHOLD:.2f} ≤ x ≤ {HIGH_THRESHOLD:.2f})"

    # 距离两个切换阈值的敏感度分析
    pct_to_low = round((LOW_THRESHOLD / latest_ratio - 1.0) * 100.0, 2) if latest_ratio > 0 else 0.0
    pct_to_high = round((HIGH_THRESHOLD / latest_ratio - 1.0) * 100.0, 2) if latest_ratio > 0 else 0.0
    cyb_trigger_low = round(latest_hl * LOW_THRESHOLD, 2)
    cyb_trigger_high = round(latest_hl * HIGH_THRESHOLD, 2)
    hl_trigger_low = round(latest_cyb / LOW_THRESHOLD, 2)
    hl_trigger_high = round(latest_cyb / HIGH_THRESHOLD, 2)

    near_low = (not (latest_ratio < LOW_THRESHOLD)) and (latest_ratio <= LOW_THRESHOLD * (1.0 + NEAR_PCT / 100.0))
    near_high = (not (latest_ratio > HIGH_THRESHOLD)) and (latest_ratio >= HIGH_THRESHOLD * (1.0 - NEAR_PCT / 100.0))
    near_signal = near_low or near_high

    last_trigger = switches[-1] if switches else None

    if is_switch:
        target_name = ASSET_META[holding]["name"]
        if holding == ETF_CYB_CODE:
            action = f"全仓买入 {ETF_CYB_CODE}"
            signal_desc = (
                f"🚨 触发风格切换信号！当前比值 x = {latest_ratio_round:.4f} 已跌破 {LOW_THRESHOLD:.2f}，"
                f"创业板相对红利低波进入极度低估区间，建议全仓买入 {target_name} ({ETF_CYB_CODE})。"
            )
        else:
            action = f"全仓买入 {ETF_HL_CODE}"
            signal_desc = (
                f"🚨 触发风格切换信号！当前比值 x = {latest_ratio_round:.4f} 已突破 {HIGH_THRESHOLD:.2f}，"
                f"创业板相对红利低波进入过热区间，建议全仓买入 {target_name} ({ETF_HL_CODE})。"
            )
    elif holding is not None:
        target_name = ASSET_META[holding]["name"]
        if zone == "BUY_159915":
            action = f"全仓持有 {ETF_CYB_CODE}"
            signal_desc = (
                f"🟢 当前比值 x = {latest_ratio_round:.4f} < {LOW_THRESHOLD:.2f}，仍处于创业板低估区，"
                f"继续全仓持有 {target_name} ({ETF_CYB_CODE})。"
            )
        elif zone == "BUY_512890":
            action = f"全仓持有 {ETF_HL_CODE}"
            signal_desc = (
                f"🛡️ 当前比值 x = {latest_ratio_round:.4f} > {HIGH_THRESHOLD:.2f}，仍处于红利防守区，"
                f"继续全仓持有 {target_name} ({ETF_HL_CODE})。"
            )
        else:
            trigger_info = (
                f"（沿用 {last_trigger['date']} x = {last_trigger['ratio']:.4f} 触发的信号）"
                if last_trigger else ""
            )
            action = f"继续全仓持有 {holding}"
            signal_desc = (
                f"★ 当前比值 x = {latest_ratio_round:.4f} 位于 [{LOW_THRESHOLD:.2f}, {HIGH_THRESHOLD:.2f}] 缓冲持有区{trigger_info}，"
                f"未触发反向切换，继续全仓持有 {target_name} ({holding})。"
            )
    else:
        action = "观望等待触发"
        signal_desc = (
            f"⚪ 截至 {data_date} 尚未出现跌破 {LOW_THRESHOLD:.2f} 或突破 {HIGH_THRESHOLD:.2f} 的历史触发信号，"
            "建议保持观望等待首次极端偏离。"
        )

    # ── 3. 无前视偏差动态回测（自 512890 与 159915 共同上市日开始）──────────
    etf_overlap = sorted(set(overlap_dates) & set(etf_cyb_map.keys()) & set(etf_hl_map.keys()))
    backtest: Dict[str, Any] = {}
    if len(etf_overlap) >= 2:
        bt_start = etf_overlap[0]
        bt_end = etf_overlap[-1]
        # 以 bt_start 当日之前（含当日）已经确立的信号作为起始持仓
        bt_state: Optional[str] = None
        for d in overlap_dates:
            if d > bt_start:
                break
            r = cyb_map[d] / hl_map[d]
            if r < LOW_THRESHOLD:
                bt_state = ETF_CYB_CODE
            elif r > HIGH_THRESHOLD:
                bt_state = ETF_HL_CODE
        if bt_state is None:
            bt_state = ETF_CYB_CODE if (cyb_map[bt_start] / hl_map[bt_start]) < 0.265 else ETF_HL_CODE

        nav = 1.0
        peak = 1.0
        max_dd = 0.0
        bt_switches = 0
        for i in range(1, len(etf_overlap)):
            prev_d, d = etf_overlap[i - 1], etf_overlap[i]
            if bt_state == ETF_CYB_CODE:
                daily_ret = etf_cyb_map[d] / etf_cyb_map[prev_d] - 1.0
            else:
                daily_ret = etf_hl_map[d] / etf_hl_map[prev_d] - 1.0
            nav *= (1.0 + daily_ret)
            if nav > peak:
                peak = nav
            dd = nav / peak - 1.0
            if dd < max_dd:
                max_dd = dd

            # 当日收盘计算信号，供次日开盘/收盘后持仓（无前视偏差）
            r = cyb_map[d] / hl_map[d]
            new_s = bt_state
            if r < LOW_THRESHOLD:
                new_s = ETF_CYB_CODE
            elif r > HIGH_THRESHOLD:
                new_s = ETF_HL_CODE
            if new_s != bt_state:
                bt_switches += 1
                bt_state = new_s

        years = max(
            (datetime.datetime.strptime(bt_end, "%Y-%m-%d") - datetime.datetime.strptime(bt_start, "%Y-%m-%d")).days / 365.25,
            0.1,
        )
        cagr = (math.pow(nav, 1.0 / years) - 1.0) * 100.0 if nav > 0 else 0.0
        ret_cyb = (etf_cyb_map[bt_end] / etf_cyb_map[bt_start] - 1.0) * 100.0
        ret_hl = (etf_hl_map[bt_end] / etf_hl_map[bt_start] - 1.0) * 100.0

        backtest = {
            "start_date": bt_start,
            "end_date": bt_end,
            "strategy_total_return_pct": round((nav - 1.0) * 100.0, 2),
            "strategy_cagr_pct": round(cagr, 2),
            "strategy_max_drawdown_pct": round(max_dd * 100.0, 2),
            "etf_159915_return_pct": round(ret_cyb, 2),
            "etf_512890_return_pct": round(ret_hl, 2),
            "switch_count": bt_switches,
        }

    # ── 4. 组装 4 大核心标的实时快照 ────────────────────────────────────────
    assets = [
        _build_asset_row(
            code, merged[code], quotes.get(code), is_today, holding,
            cyb_trigger_low, cyb_trigger_high, hl_trigger_low, hl_trigger_high,
        )
        for code in (INDEX_CYB_CODE, INDEX_HL_CODE, ETF_CYB_CODE, ETF_HL_CODE)
        if not merged[code].empty
    ]

    target_asset_info = next((a for a in assets if a["code"] == holding), None) if holding else None
    update_time_str = (
        datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if is_today
        else f"{data_date} 15:00:00"
    )

    return {
        "update_time": update_time_str,
        "target_date": target_date,
        "data_date": data_date,
        "strategy_rules": {
            "numerator_code": INDEX_CYB_CODE,
            "numerator_name": ASSET_META[INDEX_CYB_CODE]["name"],
            "denominator_code": INDEX_HL_CODE,
            "denominator_name": ASSET_META[INDEX_HL_CODE]["name"],
            "low_threshold": LOW_THRESHOLD,
            "high_threshold": HIGH_THRESHOLD,
            "low_etf_code": ETF_CYB_CODE,
            "low_etf_name": ASSET_META[ETF_CYB_CODE]["name"],
            "high_etf_code": ETF_HL_CODE,
            "high_etf_name": ASSET_META[ETF_HL_CODE]["name"],
        },
        "current": {
            "ratio": latest_ratio_round,
            "cyb_price": round(latest_cyb, 2),
            "hl_price": round(latest_hl, 2),
            "zone": zone,
            "zone_label": zone_label,
            "action": action,
            "signal_desc": signal_desc,
            "is_switch": is_switch,
            "near_signal": near_signal,
            "near_low": near_low,
            "near_high": near_high,
            "holding_code": holding,
            "holding_name": ASSET_META[holding]["name"] if holding else None,
            "holding_price": target_asset_info["price"] if target_asset_info else None,
            "holding_change_pct": target_asset_info["pct_1"] if target_asset_info else None,
            "percentile_rank": pct_rank,
            "history_min_ratio": round(min_ratio, 4),
            "history_max_ratio": round(max_ratio, 4),
            "last_trigger": last_trigger,
        },
        "thresholds": {
            "low": LOW_THRESHOLD,
            "high": HIGH_THRESHOLD,
            "diff_to_low": round(latest_ratio - LOW_THRESHOLD, 4),
            "pct_to_low": pct_to_low,
            "cyb_trigger_low": cyb_trigger_low,
            "hl_trigger_low": hl_trigger_low,
            "diff_to_high": round(HIGH_THRESHOLD - latest_ratio, 4),
            "pct_to_high": pct_to_high,
            "cyb_trigger_high": cyb_trigger_high,
            "hl_trigger_high": hl_trigger_high,
        },
        "assets": assets,
        "backtest": backtest,
        "switches": list(reversed(switches)),
        "history_series_format": ["date", "ratio", "cyb", "hl", "holding"],
        "history_series": history_series,
    }


# ════════════════════════════════════════════════════════════════════════════
# 📢  钉钉推送模块
# ════════════════════════════════════════════════════════════════════════════

def send_dingtalk(token_or_url: str, title: str, content: str) -> bool:
    token_val = (token_or_url or DEFAULT_DINGTALK_TOKEN).strip()
    url = (
        token_val
        if token_val.startswith("http")
        else f"https://oapi.dingtalk.com/robot/send?access_token={token_val}"
    )
    payload = {
        "msgtype": "markdown",
        "markdown": {"title": title, "text": content},
    }
    try:
        r = requests.post(url, headers={"Content-Type": "application/json"}, json=payload, timeout=12)
        res_json = r.json()
        if res_json.get("errcode") == 0:
            logging.info("钉钉消息推送成功: %s", title)
            return True
        logging.error("钉钉推送返回异常: %s", res_json)
        return False
    except Exception as exc:
        logging.error("钉钉消息推送失败: %s", exc)
        return False


def build_dingtalk_message(payload: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    curr = payload["current"]
    th = payload["thresholds"]
    data_date = payload["data_date"]
    is_friday = datetime.datetime.strptime(data_date, "%Y-%m-%d").weekday() == 4

    should_notify = curr["is_switch"] or curr["near_signal"] or is_friday
    if not should_notify:
        return None

    if curr["is_switch"]:
        title = f"Testing {data_date} 🚨 创红轮动触发全仓切换！"
    elif curr["near_signal"]:
        title = f"Testing {data_date} ⚠️ 创红轮动临近切换阈值"
    else:
        title = f"Testing {data_date} 📊 创红轮动周度状态汇总"

    target_str = (
        f"**{curr['holding_name']} ({curr['holding_code']})** @ `{curr['holding_price']}`"
        if curr["holding_code"] else "观望"
    )
    content = (
        f"## ⚖️ {title}\n"
        f"> ⏳ 基准日期：`{data_date}` | 策略：`创业板指(399006) ÷ 红利低波(H30269)`\n\n"
        f"- **当前比值 x**：`{curr['ratio']:.4f}` （`{curr['cyb_price']:.2f} ÷ {curr['hl_price']:.2f}`）\n"
        f"- **当前区间**：{curr['zone_label']}\n"
        f"- **推荐持仓**：{target_str}\n"
        f"- **距离 {th['low']:.2f} (买 159915)**：创业板需跌破 `{th['cyb_trigger_low']:.2f}`（`{th['pct_to_low']:+.2f}%`）\n"
        f"- **距离 {th['high']:.2f} (买 512890)**：创业板需涨破 `{th['cyb_trigger_high']:.2f}`（`{th['pct_to_high']:+.2f}%`）\n\n"
        f"> {curr['signal_desc']}\n"
    )
    return title, content


# ════════════════════════════════════════════════════════════════════════════
# 💾  持久化与发布控制
# ════════════════════════════════════════════════════════════════════════════

def find_website_dir() -> Path:
    cwd = Path.cwd()
    if (cwd / "index.html").exists() and (cwd / "data").exists():
        return cwd
    parent = Path(__file__).resolve().parent.parent
    if (parent / "index.html").exists() and (parent / "data").exists():
        return parent
    raise FileNotFoundError("无法定位 my_website 根目录")


def save_and_publish(payload: Dict[str, Any], target_date: str, no_publish: bool) -> Path:
    website_dir = find_website_dir()
    data_dir = website_dir / "data"
    history_dir = data_dir / "history"
    data_dir.mkdir(parents=True, exist_ok=True)
    history_dir.mkdir(parents=True, exist_ok=True)

    main_file = data_dir / "style_rotation_data.json"
    history_file = history_dir / f"style_rotation_data_{target_date}.json"

    with open(main_file, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))

    # 历史归档仅保留最近 120 个交易日走势以控制仓库体积，完整走势可从主文件切片
    history_payload = dict(payload)
    history_payload["history_series"] = (payload.get("history_series") or [])[-120:]
    with open(history_file, "w", encoding="utf-8") as f:
        json.dump(history_payload, f, ensure_ascii=False, indent=2)

    logging.info("已输出策略数据至: %s & %s", main_file, history_file)

    if not no_publish:
        subprocess.run(["git", "-C", str(website_dir), "add", "data/"], check=True)
        status_res = subprocess.run(
            ["git", "-C", str(website_dir), "status", "--porcelain"],
            capture_output=True, text=True,
        )
        if status_res.stdout.strip():
            subprocess.run(
                ["git", "-C", str(website_dir), "commit", "-m", f"auto: update style rotation data {target_date}"],
                check=True,
            )
            subprocess.run(["git", "-C", str(website_dir), "push"], check=True)
            logging.info("Git 自动推送完成！")
        else:
            logging.info("数据无改动，跳过 Git 提交。")

    return main_file


def run_style_rotation(
    target_date: str,
    dingtalk_token: str = "",
    no_publish: bool = False,
    no_notify: bool = False,
) -> Dict[str, Any]:
    logging.info("开始运行创红比值轮动策略 (目标日期: %s)...", target_date)

    klines: Dict[str, pd.DataFrame] = {}
    for code in ASSET_META:
        df = get_kline_with_fallback(code)
        if df.empty:
            raise RuntimeError(f"无法获取 {code} ({ASSET_META[code]['name']}) 历史 K 线数据")
        klines[code] = df
        logging.info("获取 %s (%s) K 线 %d 条 (%s ~ %s)", code, ASSET_META[code]["name"], len(df), df["date"].iloc[0], df["date"].iloc[-1])

    today_str = datetime.datetime.now().strftime("%Y-%m-%d")
    is_today = (target_date == today_str)
    quotes: Dict[str, Dict[str, Any]] = {}
    quote_date: Optional[str] = None
    if is_today:
        quotes, quote_date = fetch_realtime_quotes()
        logging.info("实时快照获取完成 (%d/4 只, 行情交易日: %s)", len(quotes), quote_date or "未知")

    payload = compute_strategy_payload(klines, quotes, quote_date, target_date)
    save_and_publish(payload, target_date, no_publish=no_publish)

    if is_today and not no_notify:
        msg = build_dingtalk_message(payload)
        if msg:
            send_dingtalk(dingtalk_token, msg[0], msg[1])
        else:
            logging.info("今日处于缓冲区间且未临近切换阈值（非周五），跳过钉钉推送。")
    else:
        logging.info("跳过钉钉推送 (is_today=%s, no_notify=%s)", is_today, no_notify)

    curr = payload["current"]
    logging.info(
        "计算完成: x = %.4f (399006=%.2f / H30269=%.2f) | 区间=%s | 推荐持仓=%s (%s)",
        curr["ratio"], curr["cyb_price"], curr["hl_price"],
        curr["zone_label"], curr["holding_code"], curr["holding_name"],
    )
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description="创业板 / 红利低波 比值轮动量化策略")
    parser.add_argument("--once", action="store_true", default=True, help="单次执行并生成数据")
    parser.add_argument("--date", type=str, default="", help="指定查询日期 YYYY-MM-DD（默认今天）")
    parser.add_argument("--webhook", type=str, default=DEFAULT_DINGTALK_TOKEN, help="钉钉 Webhook Token 或 URL")
    parser.add_argument("--no-publish", action="store_true", help="跳过自动 Git 提交推送")
    parser.add_argument("--no-notify", action="store_true", help="跳过钉钉推送（用于本地测试）")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout)],
    )
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    target_date = args.date.strip() if args.date else datetime.datetime.now().strftime("%Y-%m-%d")
    token = os.environ.get("DINGTALK_TOKEN", "").strip() or args.webhook
    run_style_rotation(target_date, dingtalk_token=token, no_publish=args.no_publish, no_notify=args.no_notify)


if __name__ == "__main__":
    main()
