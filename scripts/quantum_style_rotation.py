#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
风格比值轮动量化策略脚本（创红轮动 + 国证成价100轮动）
======================================================
包含两套大波段风格比值轮动模型：
  1. 创业板指(399006) / 红利低波(H30269)
     - x < 0.19：全仓买入创业板 ETF（159915）
     - x > 0.34：全仓买入红利低波 ETF（512890）
     - 0.19 <= x <= 0.34：缓冲持有，沿用上次触发方向
  2. 国证成长100(980080) / 国证价值100(980081)
     - 默认均衡风控最优区间 [1.50, 1.85]（14年 Calmar 比率第一，等价价值/成长 [0.5405, 0.6667]）
     - 另提供极低频高弹性 [1.35, 2.60]、低换手稳健 [1.35, 1.90] 等寻优预设与全量寻优榜
     - 对应买卖：成长 ETF 易方达（159259） / 价值 ETF 易方达（159263）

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
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import requests

# ════════════════════════════════════════════════════════════════════════════
# ⚙️  策略核心参数配置
# ════════════════════════════════════════════════════════════════════════════

TZ_CN = datetime.timezone(datetime.timedelta(hours=8))

# 策略一：创业板 vs 红利低波
LOW_THRESHOLD = 0.19
HIGH_THRESHOLD = 0.34
NEAR_PCT = 5.0

INDEX_CYB_CODE = "399006"
INDEX_HL_CODE = "H30269"
ETF_CYB_CODE = "159915"
ETF_HL_CODE = "512890"

# 策略二：国证成长100 vs 国证价值100
INDEX_CNI_G_CODE = "980080"
INDEX_CNI_V_CODE = "980081"
ETF_CNI_G_CODE = "159259"
ETF_CNI_V_CODE = "159263"

CNI_PRESETS: List[Dict[str, Any]] = [
    {
        "key": "balanced",
        "label": "均衡风控最优 [1.50, 1.85]",
        "badge": "推荐 · Calmar 第一",
        "low": 1.50,
        "high": 1.85,
        "desc": "兼顾高复利与大幅降回撤，前后半程样本外均稳健跑赢大盘",
    },
    {
        "key": "low_freq",
        "label": "极低频高收益 [1.35, 2.60]",
        "badge": "14年仅 3 次调仓",
        "low": 1.35,
        "high": 2.60,
        "desc": "只在极端大拐点切换，累计弹性最大但 2015 年顶部回撤较深",
    },
    {
        "key": "conservative",
        "label": "低换手稳健 [1.35, 1.90]",
        "badge": "低频 · 控回撤",
        "low": 1.35,
        "high": 1.90,
        "desc": "仅在核心波段切换 5 次，兼顾低换手与较高夏普比率",
    },
]

ASSET_META: Dict[str, Dict[str, str]] = {
    INDEX_CYB_CODE: {
        "name": "创业板指",
        "secid": "0.399006",
        "tx_symbol": "sz399006",
        "role": "基准指数（比值分子）",
        "kind": "index",
        "source": "eastmoney",
    },
    INDEX_HL_CODE: {
        "name": "红利低波",
        "secid": "2.H30269",
        "tx_symbol": "",
        "role": "基准指数（比值分母）",
        "kind": "index",
        "source": "eastmoney",
    },
    ETF_CYB_CODE: {
        "name": "创业板 ETF",
        "secid": "0.159915",
        "tx_symbol": "sz159915",
        "role": f"x < {LOW_THRESHOLD:.2f} 全仓推荐",
        "kind": "etf",
        "source": "eastmoney",
    },
    ETF_HL_CODE: {
        "name": "红利低波 ETF",
        "secid": "1.512890",
        "tx_symbol": "sh512890",
        "role": f"x > {HIGH_THRESHOLD:.2f} 全仓推荐",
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
        "role": "成长低估（x₂ < 下限）全仓推荐",
        "kind": "etf",
        "source": "tencent",
    },
    ETF_CNI_V_CODE: {
        "name": "价值 ETF 易方达",
        "secid": "0.159263",
        "tx_symbol": "sz159263",
        "role": "价值低估（x₂ > 上限）全仓推荐",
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

    # 1. 腾讯财经实时快照（覆盖所有深沪 ETF 及 399006）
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

    # 2. 东方财富补充（尤其 H30269 及缺失标的）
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

    # 3. 国证指数官网实时分钟快照（980080 / 980081）
    for cni_code in (INDEX_CNI_G_CODE, INDEX_CNI_V_CODE):
        try:
            resp = _http_get(
                "https://hq.cnindex.com.cn/market/market/getIndexRealTimeData",
                params={"indexCode": cni_code},
                timeout=8,
            ).json()
            rows = (resp.get("data") or {}).get("data") or []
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
        # 国证指数分钟快照不含收盘后正式清算价，若官方日线已入库当日则仅保留官方收盘价
        if not quote.get("prefer_daily_close"):
            sliced.loc[sliced.index[-1], "close"] = price
            sliced.loc[sliced.index[-1], "high"] = max(float(sliced["high"].iloc[-1]), high_p)
            sliced.loc[sliced.index[-1], "low"] = min(float(sliced["low"].iloc[-1]), low_p)
    elif last_date < effective_date:
        new_row = pd.DataFrame([{"date": effective_date, "open": open_p, "close": price, "high": high_p, "low": low_p}])
        sliced = pd.concat([sliced, new_row], ignore_index=True)

    return sliced


# ════════════════════════════════════════════════════════════════════════════
# 🧠  通用比值轮动引擎（支持多策略共用 & 网格寻优）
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

    is_target = (code == target_etf)
    if status_override:
        status = status_override
    elif meta["kind"] == "index":
        status = "比值基准"
    else:
        status = "★ 当前全仓持仓" if is_target else "空仓待机"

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
        "is_target": is_target,
        "status": status,
        "trigger_hint": trigger_hint,
    }


def _evaluate_index_rotation_metrics(
    overlap_dates: List[str],
    num_map: Dict[str, float],
    den_map: Dict[str, float],
    low_th: float,
    high_th: float,
    low_code: str,
    high_code: str,
    commission_rate: float = 0.0002,
) -> Dict[str, Any]:
    """基于指数日线做无前视偏差全历史回测，返回收益/回撤/夏普/Calmar 等指标。"""
    if len(overlap_dates) < 2:
        return {}

    r0 = num_map[overlap_dates[0]] / den_map[overlap_dates[0]]
    if r0 < low_th:
        state = low_code
    elif r0 > high_th:
        state = high_code
    else:
        state = low_code if r0 < (low_th + high_th) / 2.0 else high_code

    nav = 1.0
    peak = 1.0
    max_dd = 0.0
    switches = 0
    rets: List[float] = []

    for i in range(1, len(overlap_dates)):
        prev_d, d = overlap_dates[i - 1], overlap_dates[i]
        ret = (
            num_map[d] / num_map[prev_d] - 1.0
            if state == low_code
            else den_map[d] / den_map[prev_d] - 1.0
        )
        rets.append(ret)
        nav *= (1.0 + ret)
        if nav > peak:
            peak = nav
        dd = nav / peak - 1.0
        if dd < max_dd:
            max_dd = dd

        ratio = num_map[d] / den_map[d]
        new_state = low_code if ratio < low_th else (high_code if ratio > high_th else state)
        if new_state != state:
            nav *= (1.0 - commission_rate)
            switches += 1
            state = new_state

    bt_start, bt_end = overlap_dates[0], overlap_dates[-1]
    years = max(
        (datetime.datetime.strptime(bt_end, "%Y-%m-%d") - datetime.datetime.strptime(bt_start, "%Y-%m-%d")).days / 365.25,
        0.1,
    )
    cagr = (math.pow(nav, 1.0 / years) - 1.0) * 100.0 if nav > 0 else 0.0
    mean_r = sum(rets) / len(rets)
    std_r = math.sqrt(sum((x - mean_r) ** 2 for x in rets) / len(rets))
    sharpe = (mean_r * 252.0 - 0.02) / (std_r * math.sqrt(252.0)) if std_r > 0 else 0.0
    calmar = cagr / abs(max_dd * 100.0) if max_dd < 0 else 0.0
    bh_num = (num_map[bt_end] / num_map[bt_start] - 1.0) * 100.0
    bh_den = (den_map[bt_end] / den_map[bt_start] - 1.0) * 100.0

    return {
        "start_date": bt_start,
        "end_date": bt_end,
        "total_return_pct": round((nav - 1.0) * 100.0, 2),
        "cagr_pct": round(cagr, 2),
        "max_drawdown_pct": round(max_dd * 100.0, 2),
        "sharpe_ratio": round(sharpe, 3),
        "calmar_ratio": round(calmar, 3),
        "switch_count": switches,
        "benchmark_num_return_pct": round(bh_num, 2),
        "benchmark_den_return_pct": round(bh_den, 2),
    }


def compute_ratio_rotation_core(
    overlap_dates: List[str],
    num_map: Dict[str, float],
    den_map: Dict[str, float],
    etf_low_map: Dict[str, float],
    etf_high_map: Dict[str, float],
    num_code: str,
    den_code: str,
    low_etf_code: str,
    high_etf_code: str,
    low_th: float,
    high_th: float,
    near_pct: float = 5.0,
    allow_untriggered_start: bool = True,
) -> Dict[str, Any]:
    """给定阈值对 (low_th, high_th)，执行状态机回溯、阈值距离与资产对比计算。"""
    holding: Optional[str] = None
    if not allow_untriggered_start and overlap_dates:
        r0 = num_map[overlap_dates[0]] / den_map[overlap_dates[0]]
        if r0 < low_th:
            holding = low_etf_code
        elif r0 > high_th:
            holding = high_etf_code
        else:
            holding = low_etf_code if r0 < (low_th + high_th) / 2.0 else high_etf_code

    prev_holding: Optional[str] = None
    switches: List[Dict[str, Any]] = []
    history_series: List[List[Any]] = []

    for idx, d in enumerate(overlap_dates):
        num_p = float(num_map[d])
        den_p = float(den_map[d])
        ratio = num_p / den_p if den_p > 0 else 0.0

        prev_state_today = holding
        if ratio < low_th:
            new_holding = low_etf_code
        elif ratio > high_th:
            new_holding = high_etf_code
        else:
            new_holding = holding

        if idx == len(overlap_dates) - 1:
            prev_holding = prev_state_today

        if new_holding != holding and new_holding is not None:
            reason = (
                f"比值跌破 {low_th:.2f}（{ratio:.4f}），全仓切换至 {ASSET_META[low_etf_code]['name']}"
                if new_holding == low_etf_code
                else f"比值突破 {high_th:.2f}（{ratio:.4f}），全仓切换至 {ASSET_META[high_etf_code]['name']}"
            )
            etf_p = etf_low_map.get(d) if new_holding == low_etf_code else etf_high_map.get(d)
            switches.append({
                "date": d,
                "ratio": round(ratio, 4),
                "num_price": round(num_p, 2),
                "den_price": round(den_p, 2),
                # 兼容已有前端字段
                "cyb_price": round(num_p, 2),
                "hl_price": round(den_p, 2),
                "from_code": holding,
                "to_code": new_holding,
                "to_name": ASSET_META[new_holding]["name"],
                "etf_price": round(float(etf_p), 3) if etf_p is not None else None,
                "reason": reason,
            })
            holding = new_holding

        history_series.append([d, round(ratio, 4), round(num_p, 2), round(den_p, 2), holding])

    data_date = overlap_dates[-1]
    for i, sw in enumerate(switches):
        start_d = sw["date"]
        end_d = switches[i + 1]["date"] if i + 1 < len(switches) else data_date
        d_start_dt = datetime.datetime.strptime(start_d, "%Y-%m-%d").date()
        d_end_dt = datetime.datetime.strptime(end_d, "%Y-%m-%d").date()
        sw["holding_days"] = (d_end_dt - d_start_dt).days
        sw["end_date"] = "至今" if i == len(switches) - 1 else end_d

        # 优先使用 ETF 前复权收益，若上市前时段则回退对应指数波段收益并标注
        etf_map = etf_low_map if sw["to_code"] == low_etf_code else etf_high_map
        idx_map = num_map if sw["to_code"] == low_etf_code else den_map
        p_start = etf_map.get(start_d)
        p_end = etf_map.get(end_d)
        if p_start and p_end and p_start > 0:
            sw["leg_return_pct"] = round((p_end / p_start - 1.0) * 100.0, 2)
            sw["leg_return_basis"] = "ETF"
        elif idx_map.get(start_d) and idx_map.get(end_d):
            sw["leg_return_pct"] = round((idx_map[end_d] / idx_map[start_d] - 1.0) * 100.0, 2)
            sw["leg_return_basis"] = "指数"
        else:
            sw["leg_return_pct"] = None
            sw["leg_return_basis"] = None

    latest_num = float(num_map[data_date])
    latest_den = float(den_map[data_date])
    latest_ratio = latest_num / latest_den if latest_den > 0 else 0.0
    latest_ratio_round = round(latest_ratio, 4)

    all_ratios = [row[1] for row in history_series]
    min_ratio = min(all_ratios)
    max_ratio = max(all_ratios)
    pct_rank = round(sum(1 for r in all_ratios if r <= latest_ratio) / len(all_ratios) * 100.0, 1)

    is_switch = (holding != prev_holding) and (holding is not None)

    if latest_ratio < low_th:
        zone = "BUY_LOW"
        zone_label = f"低估极值区 (x < {low_th:.2f})"
    elif latest_ratio > high_th:
        zone = "BUY_HIGH"
        zone_label = f"过热极值区 (x > {high_th:.2f})"
    else:
        zone = "HOLD_BUFFER"
        zone_label = f"缓冲持有区 ({low_th:.2f} ≤ x ≤ {high_th:.2f})"

    pct_to_low = round((low_th / latest_ratio - 1.0) * 100.0, 2) if latest_ratio > 0 else 0.0
    pct_to_high = round((high_th / latest_ratio - 1.0) * 100.0, 2) if latest_ratio > 0 else 0.0
    num_trigger_low = round(latest_den * low_th, 2)
    num_trigger_high = round(latest_den * high_th, 2)
    den_trigger_low = round(latest_num / low_th, 2)
    den_trigger_high = round(latest_num / high_th, 2)

    near_low = (not (latest_ratio < low_th)) and (latest_ratio <= low_th * (1.0 + near_pct / 100.0))
    near_high = (not (latest_ratio > high_th)) and (latest_ratio >= high_th * (1.0 - near_pct / 100.0))
    # 仅当逼近「反向切换阈值」时才计为有效临近预警，避免已持仓一侧反复震荡误报
    if holding == high_etf_code:
        near_signal = near_low
    elif holding == low_etf_code:
        near_signal = near_high
    else:
        near_signal = near_low or near_high

    last_trigger = switches[-1] if switches else None
    num_name = ASSET_META[num_code]["name"]
    den_name = ASSET_META[den_code]["name"]

    if is_switch:
        target_name = ASSET_META[holding]["name"]
        if holding == low_etf_code:
            action = f"全仓买入 {low_etf_code}"
            signal_desc = (
                f"🚨 触发风格切换信号！当前比值 x = {latest_ratio_round:.4f} 已跌破 {low_th:.2f}，"
                f"{num_name}相对{den_name}进入低估区间，建议全仓买入 {target_name} ({low_etf_code})。"
            )
        else:
            action = f"全仓买入 {high_etf_code}"
            signal_desc = (
                f"🚨 触发风格切换信号！当前比值 x = {latest_ratio_round:.4f} 已突破 {high_th:.2f}，"
                f"{num_name}相对{den_name}进入过热区间，建议全仓买入 {target_name} ({high_etf_code})。"
            )
    elif holding is not None:
        target_name = ASSET_META[holding]["name"]
        if zone == "BUY_LOW":
            action = f"全仓持有 {low_etf_code}"
            signal_desc = (
                f"🟢 当前比值 x = {latest_ratio_round:.4f} < {low_th:.2f}，仍处于低估区间，"
                f"继续全仓持有 {target_name} ({low_etf_code})。"
            )
        elif zone == "BUY_HIGH":
            action = f"全仓持有 {high_etf_code}"
            signal_desc = (
                f"🛡️ 当前比值 x = {latest_ratio_round:.4f} > {high_th:.2f}，仍处于过热/防守区间，"
                f"继续全仓持有 {target_name} ({high_etf_code})。"
            )
        else:
            trigger_info = (
                f"（沿用 {last_trigger['date']} x = {last_trigger['ratio']:.4f} 触发的信号）"
                if last_trigger else ""
            )
            action = f"继续全仓持有 {holding}"
            signal_desc = (
                f"★ 当前比值 x = {latest_ratio_round:.4f} 位于 [{low_th:.2f}, {high_th:.2f}] 缓冲持有区{trigger_info}，"
                f"未触发反向切换，继续全仓持有 {target_name} ({holding})。"
            )
    else:
        action = "观望等待触发"
        signal_desc = (
            f"⚪ 截至 {data_date} 尚未出现跌破 {low_th:.2f} 或突破 {high_th:.2f} 的历史触发信号，"
            "建议保持观望等待首次极端偏离。"
        )

    # ── ETF 实际重叠期无前视偏差回测 ─────────────────────────────────────────
    etf_overlap = sorted(set(overlap_dates) & set(etf_low_map.keys()) & set(etf_high_map.keys()))
    backtest: Dict[str, Any] = {}
    if len(etf_overlap) >= 2:
        bt_start = etf_overlap[0]
        bt_end = etf_overlap[-1]
        bt_state: Optional[str] = None
        for d in overlap_dates:
            if d > bt_start:
                break
            r = num_map[d] / den_map[d]
            if r < low_th:
                bt_state = low_etf_code
            elif r > high_th:
                bt_state = high_etf_code
        if bt_state is None:
            bt_state = low_etf_code if (num_map[bt_start] / den_map[bt_start]) < (low_th + high_th) / 2.0 else high_etf_code

        nav = 1.0
        peak = 1.0
        max_dd = 0.0
        bt_switches = 0
        for i in range(1, len(etf_overlap)):
            prev_d, d = etf_overlap[i - 1], etf_overlap[i]
            daily_ret = (
                etf_low_map[d] / etf_low_map[prev_d] - 1.0
                if bt_state == low_etf_code
                else etf_high_map[d] / etf_high_map[prev_d] - 1.0
            )
            nav *= (1.0 + daily_ret)
            if nav > peak:
                peak = nav
            dd = nav / peak - 1.0
            if dd < max_dd:
                max_dd = dd

            r = num_map[d] / den_map[d]
            new_s = low_etf_code if r < low_th else (high_etf_code if r > high_th else bt_state)
            if new_s != bt_state:
                bt_switches += 1
                bt_state = new_s

        years = max(
            (datetime.datetime.strptime(bt_end, "%Y-%m-%d") - datetime.datetime.strptime(bt_start, "%Y-%m-%d")).days / 365.25,
            0.1,
        )
        cagr = (math.pow(nav, 1.0 / years) - 1.0) * 100.0 if nav > 0 else 0.0
        ret_low = (etf_low_map[bt_end] / etf_low_map[bt_start] - 1.0) * 100.0
        ret_high = (etf_high_map[bt_end] / etf_high_map[bt_start] - 1.0) * 100.0

        backtest = {
            "start_date": bt_start,
            "end_date": bt_end,
            "strategy_total_return_pct": round((nav - 1.0) * 100.0, 2),
            "strategy_cagr_pct": round(cagr, 2),
            "strategy_max_drawdown_pct": round(max_dd * 100.0, 2),
            "etf_low_return_pct": round(ret_low, 2),
            "etf_high_return_pct": round(ret_high, 2),
            "switch_count": bt_switches,
        }

    return {
        "data_date": data_date,
        "holding": holding,
        "zone": zone,
        "zone_label": zone_label,
        "action": action,
        "signal_desc": signal_desc,
        "is_switch": is_switch,
        "near_signal": near_signal,
        "near_low": near_low,
        "near_high": near_high,
        "ratio": latest_ratio_round,
        "reciprocal_ratio": round(1.0 / latest_ratio, 4) if latest_ratio > 0 else 0.0,
        "num_price": round(latest_num, 2),
        "den_price": round(latest_den, 2),
        "percentile_rank": pct_rank,
        "history_min_ratio": round(min_ratio, 4),
        "history_max_ratio": round(max_ratio, 4),
        "last_trigger": last_trigger,
        "thresholds": {
            "low": low_th,
            "high": high_th,
            "reciprocal_low": round(1.0 / high_th, 4),
            "reciprocal_high": round(1.0 / low_th, 4),
            "diff_to_low": round(latest_ratio - low_th, 4),
            "pct_to_low": pct_to_low,
            "num_trigger_low": num_trigger_low,
            "den_trigger_low": den_trigger_low,
            # 兼容既有键名
            "cyb_trigger_low": num_trigger_low,
            "hl_trigger_low": den_trigger_low,
            "diff_to_high": round(high_th - latest_ratio, 4),
            "pct_to_high": pct_to_high,
            "num_trigger_high": num_trigger_high,
            "den_trigger_high": den_trigger_high,
            "cyb_trigger_high": num_trigger_high,
            "hl_trigger_high": den_trigger_high,
        },
        "backtest": backtest,
        "index_backtest": _evaluate_index_rotation_metrics(
            overlap_dates, num_map, den_map, low_th, high_th, low_etf_code, high_etf_code
        ),
        "switches": list(reversed(switches)),
        "history_series": history_series,
    }


def compute_cni_optimization_grid(
    overlap_dates: List[str],
    gro_map: Dict[str, float],
    val_map: Dict[str, float],
) -> List[Dict[str, Any]]:
    """对国证成长100 / 国证价值100进行全历史参数对比，生成寻优榜单。"""
    candidates = [
        ("均衡风控最优 (Calmar #1)", 1.50, 1.85, "balanced"),
        ("次优低回撤控仓", 1.50, 1.80, None),
        ("邻域稳健区间", 1.45, 1.85, None),
        ("低换手高夏普 (5次调仓)", 1.35, 1.90, "conservative"),
        ("极低频高收益 (3次调仓)", 1.35, 2.60, "low_freq"),
        ("极端波段顶部 (峰值弹性)", 1.35, 3.15, None),
        ("价值/成长整数档 [0.54, 0.65]", round(1.0 / 0.65, 2), round(1.0 / 0.54, 2), None),
        ("宽松均值中枢 [1.40, 2.00]", 1.40, 2.00, None),
    ]

    rows: List[Dict[str, Any]] = []
    for label, low_th, high_th, preset_key in candidates:
        m = compute_ratio_rotation_core(
            overlap_dates, gro_map, val_map, {}, {},
            INDEX_CNI_G_CODE, INDEX_CNI_V_CODE, ETF_CNI_G_CODE, ETF_CNI_V_CODE,
            low_th, high_th, allow_untriggered_start=False,
        )
        ib = m["index_backtest"]
        if not ib:
            continue
        rows.append({
            "label": label,
            "preset_key": preset_key,
            "low": low_th,
            "high": high_th,
            "vg_low": round(1.0 / high_th, 4),
            "vg_high": round(1.0 / low_th, 4),
            "total_return_pct": ib["total_return_pct"],
            "cagr_pct": ib["cagr_pct"],
            "max_drawdown_pct": ib["max_drawdown_pct"],
            "sharpe_ratio": ib["sharpe_ratio"],
            "calmar_ratio": ib["calmar_ratio"],
            "switch_count": ib["switch_count"],
            "current_holding": m["holding"],
            "current_holding_name": ASSET_META[m["holding"]]["name"] if m["holding"] else None,
        })
    return rows


def compute_strategy_payload(
    klines: Dict[str, pd.DataFrame],
    quotes: Dict[str, Dict[str, Any]],
    quote_date: Optional[str],
    target_date: str,
) -> Dict[str, Any]:
    """计算全量双策略数据载荷（兼容创红轮动旧字段 + 新增 cni_strategy）。"""
    today_str = today_cn_str()
    is_today = (target_date == today_str)

    merged: Dict[str, pd.DataFrame] = {
        code: merge_realtime_into_kline(df, quotes.get(code), quote_date, target_date)
        for code, df in klines.items()
    }

    # ── 1. 策略一：创业板指 (399006) / 红利低波 (H30269) ────────────────────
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

    core_1 = compute_ratio_rotation_core(
        overlap_1, cyb_map, hl_map, etf_cyb_map, etf_hl_map,
        INDEX_CYB_CODE, INDEX_HL_CODE, ETF_CYB_CODE, ETF_HL_CODE,
        LOW_THRESHOLD, HIGH_THRESHOLD, NEAR_PCT, allow_untriggered_start=True,
    )
    th1 = core_1["thresholds"]
    assets_1 = [
        _build_asset_row(
            INDEX_CYB_CODE, df_cyb, quotes.get(INDEX_CYB_CODE), is_today, core_1["holding"],
            ASSET_META[INDEX_CYB_CODE]["role"],
            f"跌破 {th1['num_trigger_low']:.2f} 买159915 / 涨破 {th1['num_trigger_high']:.2f} 买512890",
        ),
        _build_asset_row(
            INDEX_HL_CODE, df_hl, quotes.get(INDEX_HL_CODE), is_today, core_1["holding"],
            ASSET_META[INDEX_HL_CODE]["role"],
            f"涨破 {th1['den_trigger_low']:.2f} 买159915 / 跌破 {th1['den_trigger_high']:.2f} 买512890",
        ),
        _build_asset_row(
            ETF_CYB_CODE, df_etf_cyb, quotes.get(ETF_CYB_CODE), is_today, core_1["holding"],
            ASSET_META[ETF_CYB_CODE]["role"], f"x < {LOW_THRESHOLD:.2f} 全仓买入",
        ),
        _build_asset_row(
            ETF_HL_CODE, df_etf_hl, quotes.get(ETF_HL_CODE), is_today, core_1["holding"],
            ASSET_META[ETF_HL_CODE]["role"], f"x > {HIGH_THRESHOLD:.2f} 全仓买入",
        ),
    ]
    holding_1 = core_1["holding"]
    target_1 = next((a for a in assets_1 if a["code"] == holding_1), None) if holding_1 else None

    bt1 = core_1["backtest"]
    backtest_1 = {
        "start_date": bt1.get("start_date"),
        "end_date": bt1.get("end_date"),
        "strategy_total_return_pct": bt1.get("strategy_total_return_pct"),
        "strategy_cagr_pct": bt1.get("strategy_cagr_pct"),
        "strategy_max_drawdown_pct": bt1.get("strategy_max_drawdown_pct"),
        "etf_159915_return_pct": bt1.get("etf_low_return_pct"),
        "etf_512890_return_pct": bt1.get("etf_high_return_pct"),
        "switch_count": bt1.get("switch_count"),
    }

    # ── 2. 策略二：国证成长100 (980080) / 国证价值100 (980081) ───────────────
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
            default_preset_key = "balanced"
            shared_history: Optional[List[List[Any]]] = None

            for p_cfg in CNI_PRESETS:
                p_res = compute_ratio_rotation_core(
                    overlap_2, cni_g_map, cni_v_map, etf_g_map, etf_v_map,
                    INDEX_CNI_G_CODE, INDEX_CNI_V_CODE, ETF_CNI_G_CODE, ETF_CNI_V_CODE,
                    p_cfg["low"], p_cfg["high"], NEAR_PCT, allow_untriggered_start=False,
                )
                if shared_history is None:
                    shared_history = [row[:4] for row in p_res["history_series"]]

                holding_p = p_res["holding"]
                presets_map[p_cfg["key"]] = {
                    "key": p_cfg["key"],
                    "label": p_cfg["label"],
                    "badge": p_cfg["badge"],
                    "desc": p_cfg["desc"],
                    "ratio": p_res["ratio"],
                    "reciprocal_ratio": p_res["reciprocal_ratio"],
                    "num_price": p_res["num_price"],
                    "den_price": p_res["den_price"],
                    "zone": p_res["zone"],
                    "zone_label": p_res["zone_label"],
                    "action": p_res["action"],
                    "signal_desc": p_res["signal_desc"],
                    "is_switch": p_res["is_switch"],
                    "near_signal": p_res["near_signal"],
                    "holding_code": holding_p,
                    "holding_name": ASSET_META[holding_p]["name"] if holding_p else None,
                    "percentile_rank": p_res["percentile_rank"],
                    "history_min_ratio": p_res["history_min_ratio"],
                    "history_max_ratio": p_res["history_max_ratio"],
                    "last_trigger": p_res["last_trigger"],
                    "thresholds": p_res["thresholds"],
                    "index_backtest": p_res["index_backtest"],
                    "etf_backtest": p_res["backtest"],
                    "switches": p_res["switches"],
                    "holding_series": [row[4] for row in p_res["history_series"]],
                }

            default_core = presets_map[default_preset_key]
            th2 = default_core["thresholds"]
            holding_2 = default_core["holding_code"]

            assets_2 = [
                _build_asset_row(
                    INDEX_CNI_G_CODE, df_cni_g, quotes.get(INDEX_CNI_G_CODE), is_today, holding_2,
                    ASSET_META[INDEX_CNI_G_CODE]["role"],
                    f"跌破 {th2['num_trigger_low']:.2f} 买159259 / 涨破 {th2['num_trigger_high']:.2f} 买159263",
                ),
                _build_asset_row(
                    INDEX_CNI_V_CODE, df_cni_v, quotes.get(INDEX_CNI_V_CODE), is_today, holding_2,
                    ASSET_META[INDEX_CNI_V_CODE]["role"],
                    f"涨破 {th2['den_trigger_low']:.2f} 买159259 / 跌破 {th2['den_trigger_high']:.2f} 买159263",
                ),
            ]
            if not df_etf_g.empty:
                assets_2.append(_build_asset_row(
                    ETF_CNI_G_CODE, df_etf_g, quotes.get(ETF_CNI_G_CODE), is_today, holding_2,
                    f"x₂ < {th2['low']:.2f} (价值/成长 > {th2['reciprocal_high']:.2f}) 全仓推荐",
                    f"x₂ < {th2['low']:.2f} 全仓买入",
                ))
            if not df_etf_v.empty:
                assets_2.append(_build_asset_row(
                    ETF_CNI_V_CODE, df_etf_v, quotes.get(ETF_CNI_V_CODE), is_today, holding_2,
                    f"x₂ > {th2['high']:.2f} (价值/成长 < {th2['reciprocal_low']:.2f}) 全仓推荐",
                    f"x₂ > {th2['high']:.2f} 全仓买入",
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
                "optimization_grid": compute_cni_optimization_grid(overlap_2, cni_g_map, cni_v_map),
                "presets": presets_map,
                "history_series_format": ["date", "ratio", "num", "den"],
                "history_series": shared_history or [],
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
            "ratio": core_1["ratio"],
            "cyb_price": core_1["num_price"],
            "hl_price": core_1["den_price"],
            "zone": core_1["zone"] if core_1["zone"] == "HOLD_BUFFER" else ("BUY_159915" if core_1["zone"] == "BUY_LOW" else "BUY_512890"),
            "zone_label": core_1["zone_label"],
            "action": core_1["action"],
            "signal_desc": core_1["signal_desc"],
            "is_switch": core_1["is_switch"],
            "near_signal": core_1["near_signal"],
            "near_low": core_1["near_low"],
            "near_high": core_1["near_high"],
            "holding_code": holding_1,
            "holding_name": ASSET_META[holding_1]["name"] if holding_1 else None,
            "holding_price": target_1["price"] if target_1 else None,
            "holding_change_pct": target_1["pct_1"] if target_1 else None,
            "percentile_rank": core_1["percentile_rank"],
            "history_min_ratio": core_1["history_min_ratio"],
            "history_max_ratio": core_1["history_max_ratio"],
            "last_trigger": core_1["last_trigger"],
        },
        "thresholds": th1,
        "assets": assets_1,
        "backtest": backtest_1,
        "switches": core_1["switches"],
        "history_series_format": ["date", "ratio", "cyb", "hl", "holding"],
        "history_series": core_1["history_series"],
        "cni_strategy": cni_strategy,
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
    cni_def = (cni.get("presets") or {}).get(cni.get("default_preset", "balanced"))

    any_switch = curr["is_switch"] or bool(cni_def and cni_def.get("is_switch"))
    any_near = curr["near_signal"] or bool(cni_def and cni_def.get("near_signal"))
    if not (any_switch or any_near or is_friday):
        return None

    if any_switch:
        title = f"Testing {data_date} 🚨 风格比值轮动触发全仓切换！"
    elif any_near:
        title = f"Testing {data_date} ⚠️ 风格比值轮动临近切换阈值"
    else:
        title = f"Testing {data_date} 📊 双风格比值轮动周度汇总"

    target_1 = (
        f"**{curr['holding_name']} ({curr['holding_code']})** @ `{curr['holding_price']}`"
        if curr["holding_code"] else "观望"
    )
    lines = [
        f"## ⚖️ {title}",
        f"> ⏳ 基准日期：`{data_date}`",
        "",
        "### 1️⃣ 创业板(399006) ÷ 红利低波(H30269)",
        f"- **当前比值 x**：`{curr['ratio']:.4f}`（`{curr['cyb_price']:.2f} ÷ {curr['hl_price']:.2f}`）",
        f"- **当前区间**：{curr['zone_label']} | **推荐持仓**：{target_1}",
        f"- **距 {th['low']:.2f} (买159915)**：创业板需跌破 `{th['cyb_trigger_low']:.2f}`（`{th['pct_to_low']:+.2f}%`）",
        f"- **距 {th['high']:.2f} (买512890)**：创业板需涨破 `{th['cyb_trigger_high']:.2f}`（`{th['pct_to_high']:+.2f}%`）",
    ]
    if cni_def:
        th2 = cni_def["thresholds"]
        lines.extend([
            "",
            "### 2️⃣ 国证成长100(980080) ÷ 国证价值100(980081)",
            f"- **当前比值 x₂**：`{cni_def['ratio']:.4f}`（倒数价值/成长 `{cni_def['reciprocal_ratio']:.4f}`）",
            f"- **当前区间**：{cni_def['zone_label']} | **推荐持仓**：**{cni_def['holding_name']} ({cni_def['holding_code']})**",
            f"- **距 {th2['low']:.2f} (买159259)**：成长100需跌破 `{th2['num_trigger_low']:.2f}`（`{th2['pct_to_low']:+.2f}%`）",
            f"- **距 {th2['high']:.2f} (买159263)**：成长100需涨破 `{th2['num_trigger_high']:.2f}`（`{th2['pct_to_high']:+.2f}%`）",
        ])

    lines.extend(["", "---", "*本通知由 Quantum 风格比值轮动策略自动生成*"])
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
            pv["holding_series"] = (v.get("holding_series") or [])[-120:]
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
            logging.info("今日处于缓冲区间且未临近切换阈值（非周五），跳过钉钉推送。")
    else:
        logging.info("跳过钉钉推送 (is_today=%s, no_notify=%s)", is_today, no_notify)

    curr = payload["current"]
    cni = payload.get("cni_strategy") or {}
    cni_def = (cni.get("presets") or {}).get(cni.get("default_preset", "balanced"), {})
    logging.info(
        "策略一(创红): x=%.4f | %s | 推荐=%s | 策略二(国证成价): x2=%.4f | %s | 推荐=%s",
        curr["ratio"], curr["zone_label"], curr["holding_code"],
        cni_def.get("ratio", 0.0), cni_def.get("zone_label", "--"), cni_def.get("holding_code", "--"),
    )
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description="风格比值轮动量化策略（创红 + 国证成价100）")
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
