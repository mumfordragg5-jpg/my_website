#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
风格比值轮动量化策略脚本（创红分档轮动 + 国证成价100滚动分位轮动）
====================================================================
包含两套大波段风格比值轮动模型：
  1. 创业板指(399006) / 中证红利低波价格指数(H30269) — 四档梯队切换
     - x < 0.18：100% 创业板 ETF（159915）
     - 0.18 <= x < 0.21：由红利端向下突破时，先切至 50% 创业板 + 50% 红利低波
     - 0.32 < x <= 0.36：由创业板端向上突破时，先止盈至 50% 创业板 + 50% 红利低波
     - x > 0.36：100% 红利低波 ETF（512890）
     - 中间缓冲带保持当前档位不变，避免频繁换手磨损，同时保留原版 [0.19, 0.34] 对照指标
  2. 国证成长100(980080) / 国证价值100(980081) — 滚动分位数动态阈值（根治单边向上漂移）
     - 默认推荐：5年滚动分位 [15%, 85%]（近 1250 交易日严格滚动后视，零前视偏差）
     - 另提供：5年滚动极值 [10%, 90%]、4年滚动分位 [15%, 85%] 与原版固定阈值 [1.50, 1.85] 对照
     - 对应买卖：成长 ETF 易方达（159259） / 价值 ETF 易方达（159263）

运行示例：
  python scripts/quantum_style_rotation.py --once --no-publish
  python scripts/quantum_style_rotation.py --once --date 2026-11-16 --no-publish --no-notify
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
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests

# ════════════════════════════════════════════════════════════════════════════
# ⚙️  策略核心参数配置
# ════════════════════════════════════════════════════════════════════════════

TZ_CN = datetime.timezone(datetime.timedelta(hours=8))

# 策略一：创业板 vs 红利低波（分档梯队切换 + 原版一刀切对照）
TIER_LOW_1 = 0.21    # 向下跌破 0.21：从 100% 红利切入 50% 创业板 + 50% 红利
TIER_LOW_2 = 0.18    # 向下跌破 0.18：加满至 100% 创业板
TIER_HIGH_1 = 0.32   # 向上突破 0.32：从 100% 创业板止盈至 50% 创业板 + 50% 红利
TIER_HIGH_2 = 0.36   # 向上突破 0.36：切满至 100% 红利低波

CLASSIC_LOW_THRESHOLD = 0.19
CLASSIC_HIGH_THRESHOLD = 0.34
NEAR_PCT = 5.0
COMMISSION_RATE = 0.0002  # 单边交易费率（万二）

INDEX_CYB_CODE = "399006"
INDEX_HL_CODE = "H30269"
ETF_CYB_CODE = "159915"
ETF_HL_CODE = "512890"

# 策略二：国证成长100 vs 国证价值100（动态滚动分位数为主，保留固定阈值对照）
INDEX_CNI_G_CODE = "980080"
INDEX_CNI_V_CODE = "980081"
ETF_CNI_G_CODE = "159259"
ETF_CNI_V_CODE = "159263"

CNI_PRESETS: List[Dict[str, Any]] = [
    {
        "key": "rolling_5y_15",
        "mode": "rolling",
        "label": "5年滚动分位 [15%, 85%]",
        "badge": "推荐 · 抗漂移自适应",
        "window": 1250,
        "min_periods": 250,
        "q_low": 15.0,
        "q_high": 85.0,
        "desc": "近5年(1250日)严格滚动分位，自动跟随比值中枢上移，根治价值除权导致的固定阈值失效",
    },
    {
        "key": "rolling_5y_10",
        "mode": "rolling",
        "label": "5年滚动极值 [10%, 90%]",
        "badge": "高夏普 · 极低频",
        "window": 1250,
        "min_periods": 250,
        "q_low": 10.0,
        "q_high": 90.0,
        "desc": "仅在近5年极端10%/90%分位触发切换，夏普与Calmar均优，适合追求极简低换手投资者",
    },
    {
        "key": "rolling_4y_15",
        "mode": "rolling",
        "label": "4年滚动分位 [15%, 85%]",
        "badge": "中周期自适应",
        "window": 1000,
        "min_periods": 250,
        "q_low": 15.0,
        "q_high": 85.0,
        "desc": "近4年(1000日)滚动窗口，贴合A股3-4年风格轮动节奏，切换更灵敏",
    },
    {
        "key": "fixed_legacy",
        "mode": "fixed",
        "label": "原版固定阈值 [1.50, 1.85]",
        "badge": "历史对照 · 存在漂移风险",
        "low": 1.50,
        "high": 1.85,
        "desc": "原版绝对数值阈值（仅作历史对照；因980081价格指数不含分红，未来比值中枢上移后易失效）",
    },
]

ASSET_META: Dict[str, Dict[str, str]] = {
    INDEX_CYB_CODE: {
        "name": "创业板指",
        "secid": "0.399006",
        "tx_symbol": "sz399006",
        "role": "基准指数（比值分子 · 价格指数）",
        "kind": "index",
        "source": "eastmoney",
    },
    INDEX_HL_CODE: {
        "name": "红利低波",
        "secid": "2.H30269",
        "tx_symbol": "",
        "role": "基准指数（比值分母 · 价格指数）",
        "kind": "index",
        "source": "eastmoney",
    },
    ETF_CYB_CODE: {
        "name": "创业板 ETF",
        "secid": "0.159915",
        "tx_symbol": "sz159915",
        "role": f"x < {TIER_LOW_1:.2f} 建50% / < {TIER_LOW_2:.2f} 满100%",
        "kind": "etf",
        "source": "eastmoney",
    },
    ETF_HL_CODE: {
        "name": "红利低波 ETF",
        "secid": "1.512890",
        "tx_symbol": "sh512890",
        "role": f"x > {TIER_HIGH_1:.2f} 切50% / > {TIER_HIGH_2:.2f} 满100%",
        "kind": "etf",
        "source": "eastmoney",
    },
    INDEX_CNI_G_CODE: {
        "name": "国证成长100",
        "secid": "",
        "tx_symbol": "",
        "role": "基准指数（成长/价值 分子）",
        "kind": "index",
        "source": "cnindex",
    },
    INDEX_CNI_V_CODE: {
        "name": "国证价值100",
        "secid": "",
        "tx_symbol": "",
        "role": "基准指数（成长/价值 分母）",
        "kind": "index",
        "source": "cnindex",
    },
    ETF_CNI_G_CODE: {
        "name": "成长 ETF 易方达",
        "secid": "0.159259",
        "tx_symbol": "sz159259",
        "role": "滚动分位跌破下轨 → 全仓推荐",
        "kind": "etf",
        "source": "tencent",
    },
    ETF_CNI_V_CODE: {
        "name": "价值 ETF 易方达",
        "secid": "0.159263",
        "tx_symbol": "sz159263",
        "role": "滚动分位突破上轨 → 全仓推荐",
        "kind": "etf",
        "source": "tencent",
    },
}

DEFAULT_DINGTALK_TOKEN = "404c247b5758dfbd6639e8476ca9a64ccb307daeee5b219387246762cd68503d"

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/133.0.0.0 Safari/537.36"
)


def now_cn() -> datetime.datetime:
    return datetime.datetime.now(TZ_CN)


def today_cn_str() -> str:
    return now_cn().strftime("%Y-%m-%d")


# ════════════════════════════════════════════════════════════════════════════
# 🌐  多源 HTTP 请求与行情抓取
# ════════════════════════════════════════════════════════════════════════════

def _http_get(
    url: str,
    params: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: int = 12,
    retries: int = 2,
) -> requests.Response:
    """优先直连请求国内行情接口，自动重试并回退系统代理。"""
    req_headers = {"User-Agent": _UA}
    if headers:
        req_headers.update(headers)

    last_err: Optional[Exception] = None
    for trust_env in (False, True):
        for attempt in range(retries):
            try:
                with requests.Session() as sess:
                    sess.trust_env = trust_env
                    resp = sess.get(url, params=params, headers=req_headers, timeout=timeout)
                    resp.raise_for_status()
                    return resp
            except Exception as exc:
                last_err = exc
                if attempt + 1 < retries:
                    time.sleep(0.4)
    raise RuntimeError(f"HTTP 请求失败 ({url}): {last_err}")


def fetch_eastmoney_kline(secid: str, limit: int = 4000, fqt: int = 1) -> pd.DataFrame:
    """从东方财富拉取日 K 线（支持指数如 2.H30269 与 ETF 前复权）。"""
    if not secid:
        return pd.DataFrame()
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
    end_date = (now_cn() + datetime.timedelta(days=1)).strftime("%Y%m%d")
    params = {"indexCode": index_code, "startDate": start_date, "endDate": end_date}
    try:
        data = _http_get(url, params=params, timeout=14).json()
        items = data.get("data") or []
        rows = []
        for item in items:
            raw_d = str(item.get("tradeDate", "")).strip()
            if len(raw_d) != 8:
                continue
            close_v = item.get("close")
            if close_v is None:
                continue
            rows.append({
                "date": f"{raw_d[:4]}-{raw_d[4:6]}-{raw_d[6:8]}",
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


def fetch_cnindex_kline(index_code: str, start_date: str = "2010-01-01") -> pd.DataFrame:
    """从国证指数官网拉取 980080 / 980081 官方日 K 线（显式按 UTC+8 转换时间戳）。"""
    url = "https://hq.cnindex.com.cn/market/market/getIndexDailyData"
    end_date = (now_cn() + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    params = {"indexCode": index_code, "startDate": start_date, "endDate": end_date}
    try:
        data = _http_get(url, params=params, timeout=16).json()
        items = (data.get("data") or {}).get("data") or []
        rows = []
        for item in items:
            if len(item) < 6 or item[5] is None:
                continue
            ts_ms = float(item[0])
            date_str = datetime.datetime.fromtimestamp(ts_ms / 1000.0, tz=TZ_CN).strftime("%Y-%m-%d")
            close_v = float(item[5])
            rows.append({
                "date": date_str,
                "open": float(item[3] if item[3] is not None else close_v),
                "close": close_v,
                "high": float(item[2] if item[2] is not None else close_v),
                "low": float(item[4] if item[4] is not None else close_v),
            })
        if not rows:
            return pd.DataFrame()
        df = pd.DataFrame(rows)
        return df.drop_duplicates(subset=["date"]).sort_values("date").reset_index(drop=True)
    except Exception as exc:
        logging.warning("国证指数官网 K 线获取失败 (%s): %s", index_code, exc)
        return pd.DataFrame()


def fetch_tencent_kline(tx_symbol: str, limit: int = 2500) -> pd.DataFrame:
    """从腾讯财经分段拉取完整前复权日 K 线（每次最多 640 根，向历史翻页拼接）。"""
    if not tx_symbol:
        return pd.DataFrame()

    all_rows: List[Dict[str, Any]] = []
    seen_dates = set()
    end_dt = now_cn().date() + datetime.timedelta(days=1)
    max_chunks = max(1, (limit + 639) // 640)

    for _ in range(max_chunks):
        end_str = end_dt.strftime("%Y-%m-%d")
        url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={tx_symbol},day,2010-01-01,{end_str},640,qfq"
        try:
            data = _http_get(url, timeout=12).json()
        except Exception as exc:
            logging.warning("腾讯 K 线获取失败 (%s, end=%s): %s", tx_symbol, end_str, exc)
            break

        sym_data = (data.get("data") or {}).get(tx_symbol) or {}
        day_list = sym_data.get("qfqday") or sym_data.get("day") or []
        if not day_list:
            break

        chunk_dates: List[str] = []
        for item in day_list:
            if len(item) < 5:
                continue
            d_str = str(item[0])[:10]
            chunk_dates.append(d_str)
            if d_str in seen_dates:
                continue
            seen_dates.add(d_str)
            all_rows.append({
                "date": d_str,
                "open": float(item[1]),
                "close": float(item[2]),
                "high": float(item[3]),
                "low": float(item[4]),
            })

        if len(day_list) < 620 or not chunk_dates:
            break

        earliest_dt = datetime.datetime.strptime(min(chunk_dates), "%Y-%m-%d").date()
        next_end = earliest_dt - datetime.timedelta(days=1)
        if next_end >= end_dt or next_end.year < 2010:
            break
        end_dt = next_end

    if not all_rows:
        return pd.DataFrame()
    df = pd.DataFrame(all_rows)
    return df.drop_duplicates(subset=["date"]).sort_values("date").reset_index(drop=True)


def get_kline_with_fallback(code: str) -> pd.DataFrame:
    """带多源容灾的日 K 线抓取（国内镜像优先，快速稳定）。"""
    meta = ASSET_META[code]
    fqt = 0 if meta["kind"] == "index" else 1

    if meta["source"] == "cnindex":
        df = fetch_cnindex_kline(code)
        if not df.empty:
            return df

    if code == INDEX_HL_CODE:
        df = fetch_csindex_kline(INDEX_HL_CODE)
        if not df.empty:
            return df

    if meta["tx_symbol"]:
        df = fetch_tencent_kline(meta["tx_symbol"], limit=4000)
        if not df.empty:
            return df

    if meta["secid"]:
        df = fetch_eastmoney_kline(meta["secid"], limit=4000, fqt=fqt)
        if not df.empty:
            return df

    return pd.DataFrame()


def fetch_realtime_quotes() -> Tuple[Dict[str, Dict[str, Any]], Optional[str]]:
    """获取全量追踪标的实时行情，并提取当前交易日。"""
    quotes: Dict[str, Dict[str, Any]] = {}
    quote_trade_date: Optional[str] = None

    tx_codes = [c for c, m in ASSET_META.items() if m["tx_symbol"]]
    tx_query = ",".join(ASSET_META[c]["tx_symbol"] for c in tx_codes)
    try:
        resp = _http_get(
            f"https://qt.gtimg.cn/q={tx_query}",
            headers={"Referer": "https://gu.qq.com"},
            timeout=10,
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
            if raw_code in ASSET_META and parts[3]:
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

    em_codes = [c for c, m in ASSET_META.items() if m["secid"] and (c == INDEX_HL_CODE or c not in quotes)]
    if em_codes:
        secids = ",".join(ASSET_META[c]["secid"] for c in em_codes)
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

    for cni_code in (INDEX_CNI_G_CODE, INDEX_CNI_V_CODE):
        try:
            resp = _http_get(
                "https://hq.cnindex.com.cn/market/market/getIndexRealTimeData",
                params={"indexCode": cni_code},
                timeout=8,
            ).json()
            raw_rows = (resp.get("data") or {}).get("data") or []
            rows = [r for r in raw_rows if r and len(r) > 1 and r[1] is not None]
            if rows:
                last = rows[-1]
                cur_p = float(last[1])
                pct_val = float(last[7]) * 100.0 if last[7] is not None else 0.0
                ts_date = datetime.datetime.fromtimestamp(float(last[0]) / 1000.0, tz=TZ_CN).strftime("%Y-%m-%d")
                if not quote_trade_date:
                    quote_trade_date = ts_date
                quotes[cni_code] = {
                    "code": cni_code,
                    "name": ASSET_META[cni_code]["name"],
                    "price": cur_p,
                    "change_pct": round(pct_val, 2),
                    "high": float(last[2] if last[2] is not None else cur_p),
                    "low": float(last[4] if last[4] is not None else cur_p),
                    "open": float(last[3] if last[3] is not None else cur_p),
                    "prev_close": cur_p,
                    "prefer_daily_close": True,
                }
        except Exception as exc:
            logging.warning("国证指数实时快照获取异常 (%s): %s", cni_code, exc)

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

    if target_date != today_cn_str():
        return sliced

    effective_date = quote_date or target_date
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
        if not quote.get("prefer_daily_close"):
            sliced.loc[sliced.index[-1], "close"] = price
            sliced.loc[sliced.index[-1], "high"] = max(float(sliced["high"].iloc[-1]), high_p)
            sliced.loc[sliced.index[-1], "low"] = min(float(sliced["low"].iloc[-1]), low_p)
    elif last_date < effective_date:
        new_row = pd.DataFrame([{"date": effective_date, "open": open_p, "close": price, "high": high_p, "low": low_p}])
        sliced = pd.concat([sliced, new_row], ignore_index=True)

    return sliced


# ════════════════════════════════════════════════════════════════════════════
# 🧠  通用指标与资产行构建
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
    target_weights: Dict[str, float],
    role_override: str,
    trigger_hint: str,
    status_override: Optional[str] = None,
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
    dec = 3 if meta["kind"] == "etf" else 2
    high_52w = round(float(recent_250["high"].max()), dec)
    low_52w = round(float(recent_250["low"].min()), dec)

    w = float(target_weights.get(code, 0.0))
    is_target = w > 0.0
    if status_override:
        status = status_override
    elif meta["kind"] == "index":
        status = "比值基准"
    elif w >= 0.99:
        status = "★ 当前 100% 满仓"
    elif w > 0.01:
        status = f"⚖️ 当前 {int(round(w * 100))}% 仓位"
    else:
        status = "空仓待机"

    return {
        "code": code,
        "name": meta["name"],
        "kind": meta["kind"],
        "role": role_override,
        "price": round(price, dec),
        "pct_1": pct_1,
        "pct_5": pct_5,
        "pct_20": pct_20,
        "pct_60": pct_60,
        "high_52w": high_52w,
        "low_52w": low_52w,
        "target_weight": round(w, 2),
        "is_target": is_target,
        "status": status,
        "trigger_hint": trigger_hint,
    }


def _calc_perf_stats(nav: float, max_dd: float, rets: List[float], start_date: str, end_date: str) -> Dict[str, float]:
    years = max(
        (datetime.datetime.strptime(end_date, "%Y-%m-%d") - datetime.datetime.strptime(start_date, "%Y-%m-%d")).days / 365.25,
        0.1,
    )
    cagr = (math.pow(nav, 1.0 / years) - 1.0) * 100.0 if nav > 0 else 0.0
    if rets:
        mean_r = sum(rets) / len(rets)
        std_r = math.sqrt(sum((x - mean_r) ** 2 for x in rets) / len(rets))
        sharpe = (mean_r * 252.0 - 0.02) / (std_r * math.sqrt(252.0)) if std_r > 0 else 0.0
    else:
        sharpe = 0.0
    calmar = cagr / abs(max_dd * 100.0) if max_dd < 0 else 0.0
    return {
        "total_return_pct": round((nav - 1.0) * 100.0, 2),
        "cagr_pct": round(cagr, 2),
        "max_drawdown_pct": round(max_dd * 100.0, 2),
        "sharpe_ratio": round(sharpe, 3),
        "calmar_ratio": round(calmar, 3),
    }


# ════════════════════════════════════════════════════════════════════════════
# 1️⃣  策略一核心引擎：创红比值四档梯队切换（0% / 50% / 100%）
# ════════════════════════════════════════════════════════════════════════════

def _s1_weight_label(cyb_w: float) -> str:
    if cyb_w >= 0.99:
        return f"100% 创业板 ({ETF_CYB_CODE})"
    if cyb_w <= 0.01:
        return f"100% 红利低波 ({ETF_HL_CODE})"
    return f"50% 创业板 + 50% 红利"


def _s1_holding_tag(cyb_w: float) -> str:
    if cyb_w >= 0.99:
        return ETF_CYB_CODE
    if cyb_w <= 0.01:
        return ETF_HL_CODE
    return "MIX_50"


def _simulate_tiered_series(
    dates: List[str],
    signal_num: Dict[str, float],
    signal_den: Dict[str, float],
    trade_low: Dict[str, float],
    trade_high: Dict[str, float],
    l1: float,
    l2: float,
    h1: float,
    h2: float,
    init_cyb_w: float,
    comm: float = COMMISSION_RATE,
) -> Dict[str, Any]:
    """给定交易日序列与初始创业板权重，做无前视、含自然漂移与双边手续费的分档回测。"""
    if len(dates) < 2:
        return {}

    target_w = init_cyb_w
    w_low_cur = init_cyb_w
    w_high_cur = 1.0 - init_cyb_w

    nav = 1.0
    peak = 1.0
    max_dd = 0.0
    switches = 0
    rets: List[float] = []

    for i in range(1, len(dates)):
        prev_d, d = dates[i - 1], dates[i]
        r_low = trade_low[d] / trade_low[prev_d] - 1.0
        r_high = trade_high[d] / trade_high[prev_d] - 1.0
        port_ret = w_low_cur * r_low + w_high_cur * r_high
        rets.append(port_ret)
        nav *= (1.0 + port_ret)

        v_low = w_low_cur * (1.0 + r_low)
        v_high = w_high_cur * (1.0 + r_high)
        v_tot = v_low + v_high
        if v_tot > 0:
            w_low_cur = v_low / v_tot
            w_high_cur = v_high / v_tot

        if nav > peak:
            peak = nav
        dd = nav / peak - 1.0
        if dd < max_dd:
            max_dd = dd

        ratio = signal_num[d] / signal_den[d]
        new_w = target_w
        if ratio < l2:
            new_w = 1.0
        elif ratio < l1:
            new_w = max(target_w, 0.5)
        elif ratio > h2:
            new_w = 0.0
        elif ratio > h1:
            new_w = min(target_w, 0.5)

        if abs(new_w - target_w) > 1e-6:
            turnover = abs(new_w - w_low_cur)
            # 卖出 + 买入双边万二费率
            nav *= (1.0 - comm * turnover * 2.0)
            switches += 1
            target_w = new_w
            w_low_cur = new_w
            w_high_cur = 1.0 - new_w

    bt_start, bt_end = dates[0], dates[-1]
    stats = _calc_perf_stats(nav, max_dd, rets, bt_start, bt_end)
    ret_low = (trade_low[bt_end] / trade_low[bt_start] - 1.0) * 100.0
    ret_high = (trade_high[bt_end] / trade_high[bt_start] - 1.0) * 100.0
    return {
        "start_date": bt_start,
        "end_date": bt_end,
        "strategy_total_return_pct": stats["total_return_pct"],
        "strategy_cagr_pct": stats["cagr_pct"],
        "strategy_max_drawdown_pct": stats["max_drawdown_pct"],
        "sharpe_ratio": stats["sharpe_ratio"],
        "calmar_ratio": stats["calmar_ratio"],
        "etf_low_return_pct": round(ret_low, 2),
        "etf_high_return_pct": round(ret_high, 2),
        "switch_count": switches,
    }


def compute_s1_tiered_rotation(
    overlap_dates: List[str],
    cyb_map: Dict[str, float],
    hl_map: Dict[str, float],
    etf_cyb_map: Dict[str, float],
    etf_hl_map: Dict[str, float],
    l1: float = TIER_LOW_1,
    l2: float = TIER_LOW_2,
    h1: float = TIER_HIGH_1,
    h2: float = TIER_HIGH_2,
    near_pct: float = NEAR_PCT,
) -> Dict[str, Any]:
    """策略一：创红比值四档梯队切换引擎（0% / 50% / 100%）。"""
    r0 = cyb_map[overlap_dates[0]] / hl_map[overlap_dates[0]]
    if r0 < l2:
        init_w = 1.0
    elif r0 > h2:
        init_w = 0.0
    elif r0 < l1:
        init_w = 0.5
    elif r0 > h1:
        init_w = 0.5
    else:
        init_w = 0.0 if r0 >= (l1 + h1) / 2.0 else 1.0

    cur_w = init_w
    prev_w = init_w
    switches: List[Dict[str, Any]] = []
    history_series: List[List[Any]] = []
    state_by_date: Dict[str, float] = {}

    for idx, d in enumerate(overlap_dates):
        cyb_p = float(cyb_map[d])
        hl_p = float(hl_map[d])
        ratio = cyb_p / hl_p if hl_p > 0 else 0.0

        prev_today = cur_w
        new_w = cur_w
        if ratio < l2:
            new_w = 1.0
        elif ratio < l1:
            new_w = max(cur_w, 0.5)
        elif ratio > h2:
            new_w = 0.0
        elif ratio > h1:
            new_w = min(cur_w, 0.5)

        if idx == len(overlap_dates) - 1:
            prev_w = prev_today

        if abs(new_w - cur_w) > 1e-6:
            from_lbl = _s1_weight_label(cur_w)
            to_lbl = _s1_weight_label(new_w)
            if new_w == 1.0:
                reason = f"比值跌破 {l2:.2f}（{ratio:.4f}），由 {from_lbl} 加满至 100% 创业板 ETF"
                to_code = ETF_CYB_CODE
                to_name = "100% 创业板 ETF"
            elif new_w == 0.0:
                reason = f"比值突破 {h2:.2f}（{ratio:.4f}），由 {from_lbl} 切满至 100% 红利低波 ETF"
                to_code = ETF_HL_CODE
                to_name = "100% 红利低波 ETF"
            elif new_w > cur_w:
                reason = f"比值跌破 {l1:.2f}（{ratio:.4f}），左侧分批建仓 → 50% 创业板 + 50% 红利"
                to_code = "MIX_50"
                to_name = "50% 创业板 + 50% 红利"
            else:
                reason = f"比值突破 {h1:.2f}（{ratio:.4f}），右侧分批止盈 → 50% 创业板 + 50% 红利"
                to_code = "MIX_50"
                to_name = "50% 创业板 + 50% 红利"

            etf_c = etf_cyb_map.get(d)
            etf_h = etf_hl_map.get(d)
            switches.append({
                "date": d,
                "ratio": round(ratio, 4),
                "num_price": round(cyb_p, 2),
                "den_price": round(hl_p, 2),
                "cyb_price": round(cyb_p, 2),
                "hl_price": round(hl_p, 2),
                "from_weight": cur_w,
                "to_weight": new_w,
                "from_label": from_lbl,
                "to_label": to_lbl,
                "to_code": to_code,
                "to_name": to_name,
                "etf_cyb_price": round(float(etf_c), 3) if etf_c is not None else None,
                "etf_hl_price": round(float(etf_h), 3) if etf_h is not None else None,
                "etf_price": (
                    round(float(etf_c), 3) if (to_code == ETF_CYB_CODE and etf_c is not None)
                    else (round(float(etf_h), 3) if (to_code == ETF_HL_CODE and etf_h is not None) else None)
                ),
                "reason": reason,
            })
            cur_w = new_w

        state_by_date[d] = cur_w
        history_series.append([d, round(ratio, 4), round(cyb_p, 2), round(hl_p, 2), _s1_holding_tag(cur_w)])

    data_date = overlap_dates[-1]
    for i, sw in enumerate(switches):
        start_d = sw["date"]
        end_d = switches[i + 1]["date"] if i + 1 < len(switches) else data_date
        d_start_dt = datetime.datetime.strptime(start_d, "%Y-%m-%d").date()
        d_end_dt = datetime.datetime.strptime(end_d, "%Y-%m-%d").date()
        sw["holding_days"] = (d_end_dt - d_start_dt).days
        sw["end_date"] = "至今" if i == len(switches) - 1 else end_d

        w_c = sw["to_weight"]
        w_h = 1.0 - w_c
        ec0, ec1 = etf_cyb_map.get(start_d), etf_cyb_map.get(end_d)
        eh0, eh1 = etf_hl_map.get(start_d), etf_hl_map.get(end_d)
        if w_c == 1.0 and ec0 and ec1:
            sw["leg_return_pct"] = round((ec1 / ec0 - 1.0) * 100.0, 2)
            sw["leg_return_basis"] = "ETF"
        elif w_h == 1.0 and eh0 and eh1:
            sw["leg_return_pct"] = round((eh1 / eh0 - 1.0) * 100.0, 2)
            sw["leg_return_basis"] = "ETF"
        elif ec0 and ec1 and eh0 and eh1:
            sw["leg_return_pct"] = round((w_c * (ec1 / ec0) + w_h * (eh1 / eh0) - 1.0) * 100.0, 2)
            sw["leg_return_basis"] = "ETF组合"
        else:
            ic0, ic1 = cyb_map.get(start_d), cyb_map.get(end_d)
            ih0, ih1 = hl_map.get(start_d), hl_map.get(end_d)
            if ic0 and ic1 and ih0 and ih1:
                sw["leg_return_pct"] = round((w_c * (ic1 / ic0) + w_h * (ih1 / ih0) - 1.0) * 100.0, 2)
                sw["leg_return_basis"] = "指数"
            else:
                sw["leg_return_pct"] = None
                sw["leg_return_basis"] = None

    latest_cyb = float(cyb_map[data_date])
    latest_hl = float(hl_map[data_date])
    latest_ratio = latest_cyb / latest_hl if latest_hl > 0 else 0.0
    latest_ratio_r = round(latest_ratio, 4)

    all_ratios = [row[1] for row in history_series]
    pct_rank = round(sum(1 for r in all_ratios if r <= latest_ratio) / len(all_ratios) * 100.0, 1)

    is_switch = abs(cur_w - prev_w) > 1e-6
    holding_tag = _s1_holding_tag(cur_w)
    holding_label = _s1_weight_label(cur_w)
    last_trigger = switches[-1] if switches else None

    # 计算当前仓位下的「下一次有效调仓阈值」（向下加仓创业板 / 向上切向红利）
    if cur_w <= 0.01:
        next_down_th: Optional[float] = l1
        next_down_action = f"切入 50% 创业板 + 50% 红利 (x < {l1:.2f})"
        next_up_th: Optional[float] = None
        next_up_action = "当前已 100% 满仓红利低波，无需继续上调"
    elif cur_w >= 0.99:
        next_down_th = None
        next_down_action = "当前已 100% 满仓创业板，无需继续加仓"
        next_up_th = h1
        next_up_action = f"止盈至 50% 创业板 + 50% 红利 (x > {h1:.2f})"
    else:
        next_down_th = l2
        next_down_action = f"加满至 100% 创业板 ETF (x < {l2:.2f})"
        next_up_th = h2
        next_up_action = f"切满至 100% 红利低波 ETF (x > {h2:.2f})"

    near_down = (
        next_down_th is not None
        and latest_ratio >= next_down_th
        and latest_ratio <= next_down_th * (1.0 + near_pct / 100.0)
    )
    near_up = (
        next_up_th is not None
        and latest_ratio <= next_up_th
        and latest_ratio >= next_up_th * (1.0 - near_pct / 100.0)
    )
    near_signal = near_down or near_up

    if latest_ratio < l2:
        zone, zone_label = "TIER_CYB_100", f"极度低估区 (x < {l2:.2f})"
    elif latest_ratio < l1:
        zone, zone_label = "TIER_CYB_50", f"左侧建仓区 ({l2:.2f} ≤ x < {l1:.2f})"
    elif latest_ratio > h2:
        zone, zone_label = "TIER_HL_100", f"极度过热区 (x > {h2:.2f})"
    elif latest_ratio > h1:
        zone, zone_label = "TIER_HL_50", f"右侧止盈区 ({h1:.2f} < x ≤ {h2:.2f})"
    else:
        zone, zone_label = "HOLD_BUFFER", f"缓冲持有区 ({l1:.2f} ≤ x ≤ {h1:.2f})"

    if is_switch:
        action = f"🚨 调仓至 {holding_label}"
        signal_desc = (
            f"🚨 今日触发分档调仓！比值 x = {latest_ratio_r:.4f}，"
            f"轮动仓位由【{_s1_weight_label(prev_w)}】切换为【{holding_label}】。{last_trigger['reason'] if last_trigger else ''}"
        )
    else:
        trig_txt = (
            f"（沿用 {last_trigger['date']} x = {last_trigger['ratio']:.4f} 触发的调仓指令）"
            if last_trigger else ""
        )
        action = f"保持 {holding_label}"
        signal_desc = (
            f"⚖️ 当前比值 x = {latest_ratio_r:.4f} 处于{zone_label}{trig_txt}，"
            f"未触及下一档位切换线，轮动仓位维持【{holding_label}】。"
        )

    # ── 回测指标：ETF 重叠期（含双边费率） + 全历史指数（2014~至今，含2015股灾回撤） + 原版对照 ──
    etf_overlap = sorted(set(overlap_dates) & set(etf_cyb_map) & set(etf_hl_map))
    etf_backtest: Dict[str, Any] = {}
    classic_etf_bt: Dict[str, Any] = {}
    if len(etf_overlap) >= 2:
        bt_start = etf_overlap[0]
        etf_init_w = state_by_date.get(bt_start, init_w)
        etf_backtest = _simulate_tiered_series(
            etf_overlap, cyb_map, hl_map, etf_cyb_map, etf_hl_map,
            l1, l2, h1, h2, etf_init_w, comm=COMMISSION_RATE,
        )
        # 计算原版 [0.19, 0.34] 在相同 ETF 重叠期的对照表现
        c_init = 0.0
        for d in overlap_dates:
            if d > bt_start:
                break
            rr = cyb_map[d] / hl_map[d]
            if rr < CLASSIC_LOW_THRESHOLD:
                c_init = 1.0
            elif rr > CLASSIC_HIGH_THRESHOLD:
                c_init = 0.0
        classic_etf_bt = _simulate_tiered_series(
            etf_overlap, cyb_map, hl_map, etf_cyb_map, etf_hl_map,
            CLASSIC_LOW_THRESHOLD, CLASSIC_LOW_THRESHOLD,
            CLASSIC_HIGH_THRESHOLD, CLASSIC_HIGH_THRESHOLD,
            c_init, comm=COMMISSION_RATE,
        )

    index_backtest = _simulate_tiered_series(
        overlap_dates, cyb_map, hl_map, cyb_map, hl_map,
        l1, l2, h1, h2, init_w, comm=COMMISSION_RATE,
    )
    classic_index_bt = _simulate_tiered_series(
        overlap_dates, cyb_map, hl_map, cyb_map, hl_map,
        CLASSIC_LOW_THRESHOLD, CLASSIC_LOW_THRESHOLD,
        CLASSIC_HIGH_THRESHOLD, CLASSIC_HIGH_THRESHOLD,
        0.0, comm=COMMISSION_RATE,
    )

    def _dist_obj(th_val: Optional[float]) -> Dict[str, Any]:
        if th_val is None or latest_ratio <= 0:
            return {"threshold": None, "pct": None, "cyb_trigger": None, "hl_trigger": None}
        return {
            "threshold": th_val,
            "pct": round((th_val / latest_ratio - 1.0) * 100.0, 2),
            "cyb_trigger": round(latest_hl * th_val, 2),
            "hl_trigger": round(latest_cyb / th_val, 2),
        }

    return {
        "data_date": data_date,
        "cyb_weight": cur_w,
        "hl_weight": round(1.0 - cur_w, 2),
        "prev_cyb_weight": prev_w,
        "prev_hl_weight": round(1.0 - prev_w, 2),
        "holding_code": holding_tag,
        "holding_label": holding_label,
        "zone": zone,
        "zone_label": zone_label,
        "action": action,
        "signal_desc": signal_desc,
        "is_switch": is_switch,
        "near_signal": near_signal,
        "near_down": near_down,
        "near_up": near_up,
        "next_down_action": next_down_action,
        "next_up_action": next_up_action,
        "ratio": latest_ratio_r,
        "cyb_price": round(latest_cyb, 2),
        "hl_price": round(latest_hl, 2),
        "percentile_rank": pct_rank,
        "history_min_ratio": round(min(all_ratios), 4),
        "history_max_ratio": round(max(all_ratios), 4),
        "last_trigger": last_trigger,
        "thresholds": {
            "low_1": l1,
            "low_2": l2,
            "high_1": h1,
            "high_2": h2,
            "low": l2,
            "high": h2,
            "next_down": _dist_obj(next_down_th),
            "next_up": _dist_obj(next_up_th),
            "cyb_trigger_l1": round(latest_hl * l1, 2),
            "cyb_trigger_l2": round(latest_hl * l2, 2),
            "cyb_trigger_h1": round(latest_hl * h1, 2),
            "cyb_trigger_h2": round(latest_hl * h2, 2),
        },
        "backtest": {
            "start_date": etf_backtest.get("start_date"),
            "end_date": etf_backtest.get("end_date"),
            "strategy_total_return_pct": etf_backtest.get("strategy_total_return_pct"),
            "strategy_cagr_pct": etf_backtest.get("strategy_cagr_pct"),
            "strategy_max_drawdown_pct": etf_backtest.get("strategy_max_drawdown_pct"),
            "sharpe_ratio": etf_backtest.get("sharpe_ratio"),
            "calmar_ratio": etf_backtest.get("calmar_ratio"),
            "etf_159915_return_pct": etf_backtest.get("etf_low_return_pct"),
            "etf_512890_return_pct": etf_backtest.get("etf_high_return_pct"),
            "switch_count": etf_backtest.get("switch_count"),
            "classic_etf_total_return_pct": classic_etf_bt.get("strategy_total_return_pct"),
            "classic_etf_cagr_pct": classic_etf_bt.get("strategy_cagr_pct"),
            "classic_etf_max_drawdown_pct": classic_etf_bt.get("strategy_max_drawdown_pct"),
            "full_index_start_date": index_backtest.get("start_date"),
            "full_index_total_return_pct": index_backtest.get("strategy_total_return_pct"),
            "full_index_cagr_pct": index_backtest.get("strategy_cagr_pct"),
            "full_index_max_drawdown_pct": index_backtest.get("strategy_max_drawdown_pct"),
            "full_index_sharpe": index_backtest.get("sharpe_ratio"),
            "full_index_calmar": index_backtest.get("calmar_ratio"),
            "full_index_switch_count": index_backtest.get("switch_count"),
            "classic_index_total_return_pct": classic_index_bt.get("strategy_total_return_pct"),
            "classic_index_cagr_pct": classic_index_bt.get("strategy_cagr_pct"),
            "classic_index_max_drawdown_pct": classic_index_bt.get("strategy_max_drawdown_pct"),
        },
        "switches": list(reversed(switches)),
        "history_series": history_series,
    }


# ════════════════════════════════════════════════════════════════════════════
# 2️⃣  策略二核心引擎：国证成长100 / 国证价值100（滚动分位数 + 固定对照）
# ════════════════════════════════════════════════════════════════════════════

def _simulate_binary_index_backtest(
    dates: List[str],
    num_map: Dict[str, float],
    den_map: Dict[str, float],
    holdings: List[Optional[str]],
    low_code: str,
    start_idx: int = 0,
    comm: float = COMMISSION_RATE,
) -> Dict[str, Any]:
    """根据逐日无前视持仓序列计算区间收益/回撤/夏普/Calmar。"""
    # 找到 start_idx 起首个非空持仓
    first_i = None
    for i in range(start_idx, len(dates)):
        if holdings[i] is not None:
            first_i = i
            break
    if first_i is None or len(dates) - first_i < 2:
        return {}

    nav = 1.0
    peak = 1.0
    max_dd = 0.0
    switches = 0
    rets: List[float] = []
    cur_state = holdings[first_i]

    for i in range(first_i + 1, len(dates)):
        prev_d, d = dates[i - 1], dates[i]
        # 使用昨日收盘决定的 cur_state 吃今日收益（严格无前视）
        ret = (
            num_map[d] / num_map[prev_d] - 1.0
            if cur_state == low_code
            else den_map[d] / den_map[prev_d] - 1.0
        )
        rets.append(ret)
        nav *= (1.0 + ret)
        if nav > peak:
            peak = nav
        dd = nav / peak - 1.0
        if dd < max_dd:
            max_dd = dd

        new_state = holdings[i]
        if new_state is not None and new_state != cur_state:
            nav *= (1.0 - comm * 2.0)
            switches += 1
            cur_state = new_state

    bt_start, bt_end = dates[first_i], dates[-1]
    stats = _calc_perf_stats(nav, max_dd, rets, bt_start, bt_end)
    bh_num = (num_map[bt_end] / num_map[bt_start] - 1.0) * 100.0
    bh_den = (den_map[bt_end] / den_map[bt_start] - 1.0) * 100.0
    return {
        "start_date": bt_start,
        "end_date": bt_end,
        **stats,
        "switch_count": switches,
        "benchmark_num_return_pct": round(bh_num, 2),
        "benchmark_den_return_pct": round(bh_den, 2),
    }


def compute_cni_preset(
    overlap_dates: List[str],
    gro_map: Dict[str, float],
    val_map: Dict[str, float],
    etf_g_map: Dict[str, float],
    etf_v_map: Dict[str, float],
    cfg: Dict[str, Any],
) -> Dict[str, Any]:
    """计算单个国证成价100方案（支持 rolling 滚动分位与 fixed 固定阈值）。"""
    mode = cfg["mode"]
    n = len(overlap_dates)
    ratios = np.array([gro_map[d] / val_map[d] for d in overlap_dates], dtype=float)

    band_lows: List[Optional[float]] = [None] * n
    band_highs: List[Optional[float]] = [None] * n
    rolling_pcts: List[Optional[float]] = [None] * n
    holdings: List[Optional[str]] = [None] * n

    holding: Optional[str] = None
    prev_holding: Optional[str] = None
    switches: List[Dict[str, Any]] = []

    if mode == "rolling":
        win = int(cfg["window"])
        min_p = int(cfg.get("min_periods", 250))
        q_low = float(cfg["q_low"])
        q_high = float(cfg["q_high"])

        for i in range(n):
            d = overlap_dates[i]
            s = max(0, i - win + 1)
            sub = ratios[s : i + 1]
            if len(sub) < min_p:
                continue

            cur_r = float(ratios[i])
            pct_val = float(np.mean(sub <= cur_r) * 100.0)
            b_low = float(np.quantile(sub, q_low / 100.0))
            b_high = float(np.quantile(sub, q_high / 100.0))

            rolling_pcts[i] = round(pct_val, 1)
            band_lows[i] = round(b_low, 4)
            band_highs[i] = round(b_high, 4)

            if holding is None:
                # 首次达到滚动窗口最小样本时，按分位中位数初始化方向
                holding = ETF_CNI_G_CODE if pct_val < 50.0 else ETF_CNI_V_CODE
                holdings[i] = holding
                continue

            prev_today = holding
            if pct_val < q_low:
                new_h = ETF_CNI_G_CODE
            elif pct_val > q_high:
                new_h = ETF_CNI_V_CODE
            else:
                new_h = holding

            if i == n - 1:
                prev_holding = prev_today

            if new_h != holding:
                reason = (
                    f"滚动分位跌破 {q_low:.0f}%（{pct_val:.1f}%，比值 {cur_r:.4f} < 动态下轨 {b_low:.4f}），全仓切换至 成长 ETF 易方达"
                    if new_h == ETF_CNI_G_CODE
                    else f"滚动分位突破 {q_high:.0f}%（{pct_val:.1f}%，比值 {cur_r:.4f} > 动态上轨 {b_high:.4f}），全仓切换至 价值 ETF 易方达"
                )
                etf_p = etf_g_map.get(d) if new_h == ETF_CNI_G_CODE else etf_v_map.get(d)
                switches.append({
                    "date": d,
                    "ratio": round(cur_r, 4),
                    "rolling_pct": round(pct_val, 1),
                    "band_low": round(b_low, 4),
                    "band_high": round(b_high, 4),
                    "num_price": round(float(gro_map[d]), 2),
                    "den_price": round(float(val_map[d]), 2),
                    "from_code": holding,
                    "to_code": new_h,
                    "to_name": ASSET_META[new_h]["name"],
                    "etf_price": round(float(etf_p), 3) if etf_p is not None else None,
                    "reason": reason,
                })
                holding = new_h

            holdings[i] = holding
    else:
        low_th = float(cfg["low"])
        high_th = float(cfg["high"])
        r0 = float(ratios[0])
        holding = ETF_CNI_G_CODE if r0 < (low_th + high_th) / 2.0 else ETF_CNI_V_CODE
        for i in range(n):
            d = overlap_dates[i]
            cur_r = float(ratios[i])
            band_lows[i] = low_th
            band_highs[i] = high_th
            prev_today = holding
            new_h = ETF_CNI_G_CODE if cur_r < low_th else (ETF_CNI_V_CODE if cur_r > high_th else holding)
            if i == n - 1:
                prev_holding = prev_today
            if new_h != holding:
                reason = (
                    f"比值跌破固定下限 {low_th:.2f}（{cur_r:.4f}），切换至 成长 ETF 易方达"
                    if new_h == ETF_CNI_G_CODE
                    else f"比值突破固定上限 {high_th:.2f}（{cur_r:.4f}），切换至 价值 ETF 易方达"
                )
                etf_p = etf_g_map.get(d) if new_h == ETF_CNI_G_CODE else etf_v_map.get(d)
                switches.append({
                    "date": d,
                    "ratio": round(cur_r, 4),
                    "rolling_pct": None,
                    "band_low": low_th,
                    "band_high": high_th,
                    "num_price": round(float(gro_map[d]), 2),
                    "den_price": round(float(val_map[d]), 2),
                    "from_code": holding,
                    "to_code": new_h,
                    "to_name": ASSET_META[new_h]["name"],
                    "etf_price": round(float(etf_p), 3) if etf_p is not None else None,
                    "reason": reason,
                })
                holding = new_h
            holdings[i] = holding

    data_date = overlap_dates[-1]
    for i, sw in enumerate(switches):
        start_d = sw["date"]
        end_d = switches[i + 1]["date"] if i + 1 < len(switches) else data_date
        d_s = datetime.datetime.strptime(start_d, "%Y-%m-%d").date()
        d_e = datetime.datetime.strptime(end_d, "%Y-%m-%d").date()
        sw["holding_days"] = (d_e - d_s).days
        sw["end_date"] = "至今" if i == len(switches) - 1 else end_d

        etf_m = etf_g_map if sw["to_code"] == ETF_CNI_G_CODE else etf_v_map
        idx_m = gro_map if sw["to_code"] == ETF_CNI_G_CODE else val_map
        if etf_m.get(start_d) and etf_m.get(end_d):
            sw["leg_return_pct"] = round((etf_m[end_d] / etf_m[start_d] - 1.0) * 100.0, 2)
            sw["leg_return_basis"] = "ETF"
        elif idx_m.get(start_d) and idx_m.get(end_d):
            sw["leg_return_pct"] = round((idx_m[end_d] / idx_m[start_d] - 1.0) * 100.0, 2)
            sw["leg_return_basis"] = "指数"
        else:
            sw["leg_return_pct"] = None
            sw["leg_return_basis"] = None

    latest_num = float(gro_map[data_date])
    latest_den = float(val_map[data_date])
    latest_ratio = latest_num / latest_den if latest_den > 0 else 0.0
    latest_ratio_r = round(latest_ratio, 4)

    eff_low = float(band_lows[-1]) if band_lows[-1] is not None else float(cfg.get("low", 1.50))
    eff_high = float(band_highs[-1]) if band_highs[-1] is not None else float(cfg.get("high", 1.85))
    cur_roll_pct = rolling_pcts[-1]
    full_pct_rank = round(float(np.mean(ratios <= latest_ratio) * 100.0), 1)
    is_switch = (holding != prev_holding) and (holding is not None) and (prev_holding is not None)

    if mode == "rolling":
        q_low = float(cfg["q_low"])
        q_high = float(cfg["q_high"])
        in_low = cur_roll_pct is not None and cur_roll_pct < q_low
        in_high = cur_roll_pct is not None and cur_roll_pct > q_high
        if in_low:
            zone, zone_label = "BUY_LOW", f"低估极值区 (滚动分位 < {q_low:.0f}%)"
        elif in_high:
            zone, zone_label = "BUY_HIGH", f"过热极值区 (滚动分位 > {q_high:.0f}%)"
        else:
            zone, zone_label = "HOLD_BUFFER", f"动态缓冲持有区 ({q_low:.0f}% ≤ 分位 ≤ {q_high:.0f}%)"
    else:
        in_low = latest_ratio < eff_low
        in_high = latest_ratio > eff_high
        if in_low:
            zone, zone_label = "BUY_LOW", f"低估极值区 (x₂ < {eff_low:.2f})"
        elif in_high:
            zone, zone_label = "BUY_HIGH", f"过热极值区 (x₂ > {eff_high:.2f})"
        else:
            zone, zone_label = "HOLD_BUFFER", f"缓冲持有区 ({eff_low:.2f} ≤ x₂ ≤ {eff_high:.2f})"

    near_low = (not in_low) and (latest_ratio <= eff_low * (1.0 + NEAR_PCT / 100.0))
    near_high = (not in_high) and (latest_ratio >= eff_high * (1.0 - NEAR_PCT / 100.0))
    if holding == ETF_CNI_V_CODE:
        near_signal = near_low
    elif holding == ETF_CNI_G_CODE:
        near_signal = near_high
    else:
        near_signal = near_low or near_high

    last_trigger = switches[-1] if switches else None
    target_name = ASSET_META[holding]["name"] if holding else "观望"

    if is_switch:
        action = f"🚨 调仓至 {holding}"
        signal_desc = (
            f"🚨 今日触发风格切换！当前比值 x₂ = {latest_ratio_r:.4f}"
            + (f"（滚动分位 {cur_roll_pct:.1f}%）" if cur_roll_pct is not None else "")
            + f"，由 {prev_holding} 全仓切换至 {target_name} ({holding})。"
        )
    else:
        trig_txt = (
            f"（沿用 {last_trigger['date']} x₂ = {last_trigger['ratio']:.4f} 触发的信号）"
            if last_trigger else ""
        )
        pct_txt = f"，近{int(cfg['window']//250)}年滚动分位 {cur_roll_pct:.1f}%" if mode == "rolling" and cur_roll_pct is not None else ""
        action = f"继续全仓持有 {holding}"
        signal_desc = (
            f"★ 当前比值 x₂ = {latest_ratio_r:.4f}{pct_txt}，动态区间 [{eff_low:.2f}, {eff_high:.2f}]{trig_txt}，"
            f"继续全仓持有 {target_name} ({holding})。"
        )

    # 全期指数回测 & 2020-2026 近7年样本外回测
    idx_bt = _simulate_binary_index_backtest(overlap_dates, gro_map, val_map, holdings, ETF_CNI_G_CODE, start_idx=0)
    idx_2020 = next((i for i, dt in enumerate(overlap_dates) if dt >= "2020-01-01"), 0)
    recent_bt = _simulate_binary_index_backtest(overlap_dates, gro_map, val_map, holdings, ETF_CNI_G_CODE, start_idx=idx_2020)

    # ETF 实盘上市重叠期回测（含双边费率）
    etf_overlap = sorted(set(overlap_dates) & set(etf_g_map) & set(etf_v_map))
    etf_bt: Dict[str, Any] = {}
    if len(etf_overlap) >= 2:
        hold_by_date = dict(zip(overlap_dates, holdings))
        etf_holds = [hold_by_date.get(d) for d in etf_overlap]
        eb = _simulate_binary_index_backtest(etf_overlap, etf_g_map, etf_v_map, etf_holds, ETF_CNI_G_CODE, start_idx=0)
        if eb:
            etf_bt = {
                "start_date": eb["start_date"],
                "end_date": eb["end_date"],
                "strategy_total_return_pct": eb["total_return_pct"],
                "strategy_cagr_pct": eb["cagr_pct"],
                "strategy_max_drawdown_pct": eb["max_drawdown_pct"],
                "etf_low_return_pct": eb["benchmark_num_return_pct"],
                "etf_high_return_pct": eb["benchmark_den_return_pct"],
                "switch_count": eb["switch_count"],
            }

    return {
        "key": cfg["key"],
        "mode": mode,
        "label": cfg["label"],
        "badge": cfg["badge"],
        "desc": cfg["desc"],
        "window": cfg.get("window"),
        "q_low": cfg.get("q_low"),
        "q_high": cfg.get("q_high"),
        "ratio": latest_ratio_r,
        "reciprocal_ratio": round(1.0 / latest_ratio, 4) if latest_ratio > 0 else 0.0,
        "num_price": round(latest_num, 2),
        "den_price": round(latest_den, 2),
        "rolling_pct": cur_roll_pct,
        "percentile_rank": cur_roll_pct if cur_roll_pct is not None else full_pct_rank,
        "full_percentile_rank": full_pct_rank,
        "history_min_ratio": round(float(ratios.min()), 4),
        "history_max_ratio": round(float(ratios.max()), 4),
        "zone": zone,
        "zone_label": zone_label,
        "action": action,
        "signal_desc": signal_desc,
        "is_switch": is_switch,
        "near_signal": near_signal,
        "holding_code": holding,
        "holding_name": target_name,
        "prev_holding_code": prev_holding,
        "last_trigger": last_trigger,
        "thresholds": {
            "low": round(eff_low, 4),
            "high": round(eff_high, 4),
            "reciprocal_low": round(1.0 / eff_high, 4) if eff_high > 0 else 0.0,
            "reciprocal_high": round(1.0 / eff_low, 4) if eff_low > 0 else 0.0,
            "diff_to_low": round(latest_ratio - eff_low, 4),
            "pct_to_low": round((eff_low / latest_ratio - 1.0) * 100.0, 2) if latest_ratio > 0 else 0.0,
            "num_trigger_low": round(latest_den * eff_low, 2),
            "den_trigger_low": round(latest_num / eff_low, 2) if eff_low > 0 else 0.0,
            "diff_to_high": round(eff_high - latest_ratio, 4),
            "pct_to_high": round((eff_high / latest_ratio - 1.0) * 100.0, 2) if latest_ratio > 0 else 0.0,
            "num_trigger_high": round(latest_den * eff_high, 2),
            "den_trigger_high": round(latest_num / eff_high, 2) if eff_high > 0 else 0.0,
        },
        "index_backtest": idx_bt,
        "recent_backtest": recent_bt,
        "etf_backtest": etf_bt,
        "switches": list(reversed(switches)),
        "holding_series": holdings,
        "band_low_series": band_lows,
        "band_high_series": band_highs,
        "rolling_pct_series": rolling_pcts,
    }


def compute_cni_comparison_table(
    overlap_dates: List[str],
    gro_map: Dict[str, float],
    val_map: Dict[str, float],
    presets_map: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """生成滚动分位 vs 原版固定阈值的横向对比榜（含 2020-2026 样本外检验）。"""
    extra_cfgs = [
        {"key": None, "mode": "rolling", "label": "5年滚动宽带 [20%, 80%]", "badge": "", "desc": "", "window": 1250, "min_periods": 250, "q_low": 20.0, "q_high": 80.0},
        {"key": None, "mode": "rolling", "label": "3年滚动分位 [15%, 85%]", "badge": "", "desc": "", "window": 750, "min_periods": 250, "q_low": 15.0, "q_high": 85.0},
        {"key": None, "mode": "fixed", "label": "固定阈值对照 [1.35, 1.90]", "badge": "", "desc": "", "low": 1.35, "high": 1.90},
    ]

    ordered_items: List[Tuple[Optional[str], Dict[str, Any]]] = [
        ("rolling_5y_15", presets_map["rolling_5y_15"]),
        ("rolling_5y_10", presets_map["rolling_5y_10"]),
        ("rolling_4y_15", presets_map["rolling_4y_15"]),
    ]
    for ecfg in extra_cfgs[:2]:
        ordered_items.append((None, compute_cni_preset(overlap_dates, gro_map, val_map, {}, {}, ecfg)))
    ordered_items.append(("fixed_legacy", presets_map["fixed_legacy"]))
    ordered_items.append((None, compute_cni_preset(overlap_dates, gro_map, val_map, {}, {}, extra_cfgs[2])))

    rows: List[Dict[str, Any]] = []
    for pkey, p in ordered_items:
        ib = p.get("index_backtest") or {}
        rb = p.get("recent_backtest") or {}
        if not ib:
            continue
        th = p["thresholds"]
        rule_str = (
            f"近{int(p['window']//250)}年 [{int(p['q_low'])}%, {int(p['q_high'])}%]"
            if p["mode"] == "rolling"
            else f"写死 [{th['low']:.2f}, {th['high']:.2f}]"
        )
        rows.append({
            "label": p["label"],
            "preset_key": pkey,
            "mode": p["mode"],
            "rule_str": rule_str,
            "cur_band_str": f"[{th['low']:.2f}, {th['high']:.2f}]",
            "total_return_pct": ib["total_return_pct"],
            "cagr_pct": ib["cagr_pct"],
            "max_drawdown_pct": ib["max_drawdown_pct"],
            "sharpe_ratio": ib["sharpe_ratio"],
            "calmar_ratio": ib["calmar_ratio"],
            "switch_count": ib["switch_count"],
            "recent_cagr_pct": rb.get("cagr_pct"),
            "recent_mdd_pct": rb.get("max_drawdown_pct"),
            "current_holding": p["holding_code"],
            "current_holding_name": p["holding_name"],
        })
    return rows


# ════════════════════════════════════════════════════════════════════════════
# 🧩  主数据组装函数
# ════════════════════════════════════════════════════════════════════════════

def compute_strategy_payload(
    klines: Dict[str, pd.DataFrame],
    quotes: Dict[str, Dict[str, Any]],
    quote_date: Optional[str],
    target_date: str,
) -> Dict[str, Any]:
    """计算双策略全量数据载荷。"""
    today_str = today_cn_str()
    is_today = (target_date == today_str)

    merged: Dict[str, pd.DataFrame] = {
        code: merge_realtime_into_kline(df, quotes.get(code), quote_date, target_date)
        for code, df in klines.items()
    }

    # ── 1. 策略一：创业板指 (399006) / 红利低波 (H30269) 分档轮动 ────────────
    df_cyb, df_hl = merged[INDEX_CYB_CODE], merged[INDEX_HL_CODE]
    df_etf_cyb, df_etf_hl = merged[ETF_CYB_CODE], merged[ETF_HL_CODE]
    if df_cyb.empty or df_hl.empty:
        raise RuntimeError(f"在目标日期 {target_date} 之前缺少创业板指或红利低波指数数据。")

    cyb_map = dict(zip(df_cyb["date"], df_cyb["close"]))
    hl_map = dict(zip(df_hl["date"], df_hl["close"]))
    etf_cyb_map = dict(zip(df_etf_cyb["date"], df_etf_cyb["close"]))
    etf_hl_map = dict(zip(df_etf_hl["date"], df_etf_hl["close"]))
    overlap_1 = sorted(set(cyb_map) & set(hl_map))
    if not overlap_1:
        raise RuntimeError("创业板指与红利低波指数无重叠交易日数据。")

    core_1 = compute_s1_tiered_rotation(
        overlap_1, cyb_map, hl_map, etf_cyb_map, etf_hl_map,
        TIER_LOW_1, TIER_LOW_2, TIER_HIGH_1, TIER_HIGH_2, NEAR_PCT,
    )
    th1 = core_1["thresholds"]
    s1_weights = {
        ETF_CYB_CODE: core_1["cyb_weight"],
        ETF_HL_CODE: core_1["hl_weight"],
    }

    assets_1 = [
        _build_asset_row(
            INDEX_CYB_CODE, df_cyb, quotes.get(INDEX_CYB_CODE), is_today, s1_weights,
            ASSET_META[INDEX_CYB_CODE]["role"],
            f"分档点位: <{th1['cyb_trigger_l1']:.0f}建50% / <{th1['cyb_trigger_l2']:.0f}满仓 / >{th1['cyb_trigger_h1']:.0f}止盈",
        ),
        _build_asset_row(
            INDEX_HL_CODE, df_hl, quotes.get(INDEX_HL_CODE), is_today, s1_weights,
            ASSET_META[INDEX_HL_CODE]["role"],
            "价格指数（不含分红，保比值长期平稳）",
        ),
        _build_asset_row(
            ETF_CYB_CODE, df_etf_cyb, quotes.get(ETF_CYB_CODE), is_today, s1_weights,
            ASSET_META[ETF_CYB_CODE]["role"],
            f"x < {TIER_LOW_1:.2f} 切50% · x < {TIER_LOW_2:.2f} 满100%",
        ),
        _build_asset_row(
            ETF_HL_CODE, df_etf_hl, quotes.get(ETF_HL_CODE), is_today, s1_weights,
            ASSET_META[ETF_HL_CODE]["role"],
            f"x > {TIER_HIGH_1:.2f} 切50% · x > {TIER_HIGH_2:.2f} 满100%",
        ),
    ]
    etf_cyb_row = next(a for a in assets_1 if a["code"] == ETF_CYB_CODE)
    etf_hl_row = next(a for a in assets_1 if a["code"] == ETF_HL_CODE)

    # ── 2. 策略二：国证成长100 (980080) / 国证价值100 (980081) 滚动分位 ──────
    df_cni_g, df_cni_v = merged[INDEX_CNI_G_CODE], merged[INDEX_CNI_V_CODE]
    df_etf_g, df_etf_v = merged[ETF_CNI_G_CODE], merged[ETF_CNI_V_CODE]

    cni_strategy: Dict[str, Any] = {}
    if not df_cni_g.empty and not df_cni_v.empty:
        cni_g_map = dict(zip(df_cni_g["date"], df_cni_g["close"]))
        cni_v_map = dict(zip(df_cni_v["date"], df_cni_v["close"]))
        etf_g_map = dict(zip(df_etf_g["date"], df_etf_g["close"]))
        etf_v_map = dict(zip(df_etf_v["date"], df_etf_v["close"]))
        overlap_2 = sorted(set(cni_g_map) & set(cni_v_map))

        if overlap_2:
            presets_map: Dict[str, Any] = {}
            default_preset_key = "rolling_5y_15"
            shared_history = [
                [d, round(cni_g_map[d] / cni_v_map[d], 4), round(float(cni_g_map[d]), 2), round(float(cni_v_map[d]), 2)]
                for d in overlap_2
            ]

            for p_cfg in CNI_PRESETS:
                presets_map[p_cfg["key"]] = compute_cni_preset(
                    overlap_2, cni_g_map, cni_v_map, etf_g_map, etf_v_map, p_cfg
                )

            default_core = presets_map[default_preset_key]
            th2 = default_core["thresholds"]
            holding_2 = default_core["holding_code"]
            s2_weights = {
                ETF_CNI_G_CODE: 1.0 if holding_2 == ETF_CNI_G_CODE else 0.0,
                ETF_CNI_V_CODE: 1.0 if holding_2 == ETF_CNI_V_CODE else 0.0,
            }

            assets_2 = [
                _build_asset_row(
                    INDEX_CNI_G_CODE, df_cni_g, quotes.get(INDEX_CNI_G_CODE), is_today, s2_weights,
                    ASSET_META[INDEX_CNI_G_CODE]["role"],
                    f"动态买成长 < {th2['num_trigger_low']:.0f} / 买价值 > {th2['num_trigger_high']:.0f}",
                ),
                _build_asset_row(
                    INDEX_CNI_V_CODE, df_cni_v, quotes.get(INDEX_CNI_V_CODE), is_today, s2_weights,
                    ASSET_META[INDEX_CNI_V_CODE]["role"],
                    "价格指数（不含高股息，动态分位自动校准漂移）",
                ),
            ]
            if not df_etf_g.empty:
                assets_2.append(_build_asset_row(
                    ETF_CNI_G_CODE, df_etf_g, quotes.get(ETF_CNI_G_CODE), is_today, s2_weights,
                    "5年滚动分位 < 15% 全仓推荐",
                    f"今日动态下轨 x₂ < {th2['low']:.2f}",
                ))
            if not df_etf_v.empty:
                assets_2.append(_build_asset_row(
                    ETF_CNI_V_CODE, df_etf_v, quotes.get(ETF_CNI_V_CODE), is_today, s2_weights,
                    "5年滚动分位 > 85% 全仓推荐",
                    f"今日动态上轨 x₂ > {th2['high']:.2f}",
                ))

            cni_strategy = {
                "data_date": overlap_2[-1],
                "default_preset": default_preset_key,
                "rules": {
                    "numerator_code": INDEX_CNI_G_CODE,
                    "numerator_name": ASSET_META[INDEX_CNI_G_CODE]["name"],
                    "denominator_code": INDEX_CNI_V_CODE,
                    "denominator_name": ASSET_META[INDEX_CNI_V_CODE]["name"],
                    "low_etf_code": ETF_CNI_G_CODE,
                    "low_etf_name": ASSET_META[ETF_CNI_G_CODE]["name"],
                    "high_etf_code": ETF_CNI_V_CODE,
                    "high_etf_name": ASSET_META[ETF_CNI_V_CODE]["name"],
                },
                "assets": assets_2,
                "optimization_grid": compute_cni_comparison_table(overlap_2, cni_g_map, cni_v_map, presets_map),
                "presets": presets_map,
                "history_series_format": ["date", "ratio", "num", "den"],
                "history_series": shared_history,
            }

    update_time_str = (
        now_cn().strftime("%Y-%m-%d %H:%M:%S")
        if is_today
        else f"{core_1['data_date']} 15:00:00"
    )

    return {
        "update_time": update_time_str,
        "target_date": target_date,
        "data_date": core_1["data_date"],
        "strategy_rules": {
            "mode": "tiered",
            "numerator_code": INDEX_CYB_CODE,
            "numerator_name": ASSET_META[INDEX_CYB_CODE]["name"],
            "denominator_code": INDEX_HL_CODE,
            "denominator_name": ASSET_META[INDEX_HL_CODE]["name"],
            "tier_low_1": TIER_LOW_1,
            "tier_low_2": TIER_LOW_2,
            "tier_high_1": TIER_HIGH_1,
            "tier_high_2": TIER_HIGH_2,
            "low_threshold": TIER_LOW_2,
            "high_threshold": TIER_HIGH_2,
            "low_etf_code": ETF_CYB_CODE,
            "low_etf_name": ASSET_META[ETF_CYB_CODE]["name"],
            "high_etf_code": ETF_HL_CODE,
            "high_etf_name": ASSET_META[ETF_HL_CODE]["name"],
            "recommended_sleeve_pct": [30, 50],
        },
        "current": {
            "ratio": core_1["ratio"],
            "cyb_price": core_1["cyb_price"],
            "hl_price": core_1["hl_price"],
            "cyb_weight": core_1["cyb_weight"],
            "hl_weight": core_1["hl_weight"],
            "prev_cyb_weight": core_1["prev_cyb_weight"],
            "prev_hl_weight": core_1["prev_hl_weight"],
            "holding_code": core_1["holding_code"],
            "holding_name": core_1["holding_label"],
            "cyb_etf_price": etf_cyb_row["price"],
            "cyb_etf_chg": etf_cyb_row["pct_1"],
            "hl_etf_price": etf_hl_row["price"],
            "hl_etf_chg": etf_hl_row["pct_1"],
            "zone": core_1["zone"],
            "zone_label": core_1["zone_label"],
            "action": core_1["action"],
            "signal_desc": core_1["signal_desc"],
            "is_switch": core_1["is_switch"],
            "near_signal": core_1["near_signal"],
            "near_down": core_1["near_down"],
            "near_up": core_1["near_up"],
            "next_down_action": core_1["next_down_action"],
            "next_up_action": core_1["next_up_action"],
            "percentile_rank": core_1["percentile_rank"],
            "history_min_ratio": core_1["history_min_ratio"],
            "history_max_ratio": core_1["history_max_ratio"],
            "last_trigger": core_1["last_trigger"],
        },
        "thresholds": th1,
        "assets": assets_1,
        "backtest": core_1["backtest"],
        "switches": core_1["switches"],
        "history_series_format": ["date", "ratio", "cyb", "hl", "holding"],
        "history_series": core_1["history_series"],
        "cni_strategy": cni_strategy,
    }


# ════════════════════════════════════════════════════════════════════════════
# 📢  钉钉推送模块（每次调仓必发 + 临近下档位预警 + 周五汇总）
# ════════════════════════════════════════════════════════════════════════════

def send_dingtalk(token_or_url: str, title: str, content: str) -> bool:
    token_val = (token_or_url or DEFAULT_DINGTALK_TOKEN).strip()
    url = (
        token_val
        if token_val.startswith("http")
        else f"https://oapi.dingtalk.com/robot/send?access_token={token_val}"
    )
    payload = {"msgtype": "markdown", "markdown": {"title": title, "text": content}}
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

    cni = payload.get("cni_strategy") or {}
    cni_def = (cni.get("presets") or {}).get(cni.get("default_preset", "rolling_5y_15"))

    s1_switch = bool(curr.get("is_switch"))
    s2_switch = bool(cni_def and cni_def.get("is_switch"))
    any_switch = s1_switch or s2_switch
    any_near = bool(curr.get("near_signal")) or bool(cni_def and cni_def.get("near_signal"))

    if not (any_switch or any_near or is_friday):
        return None

    if any_switch:
        title = f"Testing {data_date} 🚨 风格轮动触发调仓提醒！"
    elif any_near:
        title = f"Testing {data_date} ⚠️ 风格轮动临近调仓阈值"
    else:
        title = f"Testing {data_date} 📊 双风格比值轮动周度汇总"

    s1_prev_lbl = _s1_weight_label(curr.get("prev_cyb_weight", curr["cyb_weight"]))
    s1_cur_lbl = curr["holding_name"]
    nd = th.get("next_down") or {}
    nu = th.get("next_up") or {}

    lines = [
        f"## ⚖️ {title}",
        f"> ⏳ 基准日期：`{data_date}` | 定位：股票权益仓位风格配置器（建议占总资产 30%~50%）",
        "",
        "### 1️⃣ 创红分档轮动（399006 ÷ H30269）",
        f"- **当前比值 x**：`{curr['ratio']:.4f}`（`{curr['cyb_price']:.2f} ÷ {curr['hl_price']:.2f}`，历史 `{curr['percentile_rank']}%` 分位）",
        f"- **当前轮动仓位**：**{s1_cur_lbl}**"
        + (f"（🚨 今日由 `{s1_prev_lbl}` 触发调仓！）" if s1_switch else ""),
        f"- **实时净值**：`159915` `{curr['cyb_etf_price']}` 元 / `512890` `{curr['hl_etf_price']}` 元",
    ]
    if nd.get("threshold") is not None:
        lines.append(
            f"- **向下加仓线**：`{curr['next_down_action']}` → 创业板需跌破 `{nd['cyb_trigger']:.2f}`（`{nd['pct']:+.2f}%`）"
        )
    if nu.get("threshold") is not None:
        lines.append(
            f"- **向上止盈线**：`{curr['next_up_action']}` → 创业板需涨破 `{nu['cyb_trigger']:.2f}`（`{nu['pct']:+.2f}%`）"
        )

    if cni_def:
        th2 = cni_def["thresholds"]
        rp = cni_def.get("rolling_pct")
        rp_txt = f"，5年滚动分位 `{rp:.1f}%`" if rp is not None else ""
        lines.extend([
            "",
            "### 2️⃣ 国证成价100滚动分位（980080 ÷ 980081）",
            f"- **当前比值 x₂**：`{cni_def['ratio']:.4f}`{rp_txt}",
            f"- **推荐持仓**：**{cni_def['holding_name']} ({cni_def['holding_code']})**"
            + (f"（🚨 今日由 `{cni_def.get('prev_holding_code')}` 触发调仓！）" if s2_switch else ""),
            f"- **今日动态下轨 (< {th2['low']:.2f} 买159259)**：成长100需跌破 `{th2['num_trigger_low']:.2f}`（`{th2['pct_to_low']:+.2f}%`）",
            f"- **今日动态上轨 (> {th2['high']:.2f} 买159263)**：成长100需涨破 `{th2['num_trigger_high']:.2f}`（`{th2['pct_to_high']:+.2f}%`）",
        ])

    lines.extend(["", "---", "*本通知由 Quantum 风格比值轮动策略自动生成 · 调仓必达*"])
    return title, "\n".join(lines) + "\n"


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


def _trim_history_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """裁剪历史归档中的长曲线序列以保持仓库体积轻量，同时保留完整切换日志与回测。"""
    hp = dict(payload)
    hp["history_series"] = (payload.get("history_series") or [])[-120:]

    cni = payload.get("cni_strategy")
    if isinstance(cni, dict) and cni:
        cni_copy = dict(cni)
        cni_copy["history_series"] = (cni.get("history_series") or [])[-120:]
        presets_copy = {}
        for k, v in (cni.get("presets") or {}).items():
            pv = dict(v)
            for seq_key in ("holding_series", "band_low_series", "band_high_series", "rolling_pct_series"):
                if isinstance(v.get(seq_key), list):
                    pv[seq_key] = v[seq_key][-120:]
            presets_copy[k] = pv
        cni_copy["presets"] = presets_copy
        hp["cni_strategy"] = cni_copy

    return hp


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

    with open(history_file, "w", encoding="utf-8") as f:
        json.dump(_trim_history_payload(payload), f, ensure_ascii=False, indent=2)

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
    logging.info("开始运行双风格比值轮动策略 (目标日期: %s)...", target_date)

    klines: Dict[str, pd.DataFrame] = {}
    for code in ASSET_META:
        df = get_kline_with_fallback(code)
        if df.empty:
            raise RuntimeError(f"无法获取 {code} ({ASSET_META[code]['name']}) 历史 K 线数据")
        klines[code] = df
        logging.info("获取 %s (%s) K 线 %d 条 (%s ~ %s)", code, ASSET_META[code]["name"], len(df), df["date"].iloc[0], df["date"].iloc[-1])

    is_today = (target_date == today_cn_str())
    quotes: Dict[str, Dict[str, Any]] = {}
    quote_date: Optional[str] = None
    if is_today:
        quotes, quote_date = fetch_realtime_quotes()
        logging.info("实时快照获取完成 (%d/%d 只, 行情交易日: %s)", len(quotes), len(ASSET_META), quote_date or "未知")

    payload = compute_strategy_payload(klines, quotes, quote_date, target_date)
    save_and_publish(payload, target_date, no_publish=no_publish)

    if is_today and not no_notify:
        msg = build_dingtalk_message(payload)
        if msg:
            send_dingtalk(dingtalk_token, msg[0], msg[1])
        else:
            logging.info("今日未触发调仓且未临近下一档位阈值（非周五），跳过钉钉推送。")
    else:
        logging.info("跳过钉钉推送 (is_today=%s, no_notify=%s)", is_today, no_notify)

    curr = payload["current"]
    cni = payload.get("cni_strategy") or {}
    cni_def = (cni.get("presets") or {}).get(cni.get("default_preset", "rolling_5y_15"), {})
    logging.info(
        "策略一(创红分档): x=%.4f | %s | 仓位=%s | 策略二(国证滚动): x2=%.4f (分位=%s%%) | 推荐=%s",
        curr["ratio"], curr["zone_label"], curr["holding_name"],
        cni_def.get("ratio", 0.0), cni_def.get("rolling_pct", "--"), cni_def.get("holding_code", "--"),
    )
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description="风格比值轮动量化策略（创红分档 + 国证成价100滚动分位）")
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

    target_date = args.date.strip() if args.date else today_cn_str()
    token = os.environ.get("DINGTALK_TOKEN", "").strip() or args.webhook
    run_style_rotation(target_date, dingtalk_token=token, no_publish=args.no_publish, no_notify=args.no_notify)


if __name__ == "__main__":
    main()
