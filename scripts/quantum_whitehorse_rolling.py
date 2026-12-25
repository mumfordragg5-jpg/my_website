#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
白马股 MA120 滚动分位自适应策略监控脚本（方案 A · 38 股结构宽池）
================================================================
独立于老版三类固定阈值脚本 (quantum_etf_whitehorse.py)，专供新界面 whitehorse_rolling.html：
  - 股票池：38 只结构性宽池（剔除 601006 大秦铁路、600570 恒生电子；600377 宁沪高速标注保留观察）
  - 核心规则：MA120 + 近 625 个交易日(2.5年) shift(1) 严格零前视滚动分位
      * buy1 = 滚动 P05（首批建仓，需站上 MA5 企稳）
      * buy2 = min(滚动 P03, buy1 - 0.015)（二批加满，需站上 MA5 企稳）
      * sell = max(滚动 P95, buy1 + 0.05)（高抛止盈）
      * 单档仓位参考：slot = 8%（双档满仓 16%）
  - 复权口径：基于 yfinance 几何全收益复权价 (Adj Close) 计算 MA120 / MA5 / 滚动分位，
              再按当日复权因子精确映射回当日原始人民币价位，兼顾无失真回测口径与实盘报价对齐。
  - 线上健壮性修复：严格 UTC+8 北京时间、钉钉 Testing 安全词与 errcode 校验、环境变量 Token 优先。
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import math
import os
import re
import sys
import time
import urllib.request
import warnings
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests

warnings.filterwarnings("ignore")

# ════════════════════════════════════════════════════════════════════════════
# ⚙️  配置区（P0.5.2 锁定定稿）
# ════════════════════════════════════════════════════════════════════════════

DEFAULT_DINGTALK_TOKEN = "404c247b5758dfbd6639e8476ca9a64ccb307daeee5b219387246762cd68503d"
TZ_CN = datetime.timezone(datetime.timedelta(hours=8))

MA_WINDOW = 120
MA5_WINDOW = 5
ROLL_WINDOW = 625      # 近 2.5 年交易日
MIN_PERIODS = 60       # 次新股渐进预热下限
Q_BUY1 = 0.05
Q_BUY2 = 0.03
Q_SELL = 0.95
REQUIRE_MA5_TURN = True
SLOT_PCT = 0.08
NEAR_PCT = 3.0         # 距买点1空间 ≤ 3% 触发「即将到位」预警

# 38 只结构性宽池（剔除 601006 大秦铁路、600570 恒生电子）
POOL_38_STOCKS: Dict[str, Dict[str, Any]] = {
    "000001": {"name": "平安银行", "sector": "银行", "watch_note": ""},
    "000333": {"name": "美的集团", "sector": "家电", "watch_note": ""},
    "000429": {"name": "粤高速A",  "sector": "高速", "watch_note": ""},
    "000543": {"name": "皖能电力", "sector": "电力", "watch_note": ""},
    "000651": {"name": "格力电器", "sector": "家电", "watch_note": ""},
    "000921": {"name": "海信家电", "sector": "家电", "watch_note": ""},
    "001965": {"name": "招商公路", "sector": "高速", "watch_note": ""},
    "002415": {"name": "海康威视", "sector": "安防", "watch_note": ""},
    "300059": {"name": "东方财富", "sector": "券商", "watch_note": ""},
    "510500": {"name": "中证500ETF", "sector": "宽基", "watch_note": ""},
    "512890": {"name": "红利低波", "sector": "红利ETF", "watch_note": ""},
    "600000": {"name": "浦发银行", "sector": "银行", "watch_note": ""},
    "600015": {"name": "华夏银行", "sector": "银行", "watch_note": ""},
    "600018": {"name": "上港集团", "sector": "港口", "watch_note": ""},
    "600023": {"name": "浙能电力", "sector": "电力", "watch_note": ""},
    "600028": {"name": "中国石化", "sector": "能源", "watch_note": ""},
    "600036": {"name": "招商银行", "sector": "银行", "watch_note": ""},
    "600269": {"name": "赣粤高速", "sector": "高速", "watch_note": ""},
    "600350": {"name": "山东高速", "sector": "高速", "watch_note": ""},
    "600377": {"name": "宁沪高速", "sector": "高速", "watch_note": "保留观察"},
    "600660": {"name": "福耀玻璃", "sector": "汽配", "watch_note": ""},
    "600690": {"name": "海尔智家", "sector": "家电", "watch_note": ""},
    "600900": {"name": "长江电力", "sector": "水电", "watch_note": ""},
    "600938": {"name": "中国海油", "sector": "能源", "watch_note": ""},
    "600941": {"name": "中国移动", "sector": "电信", "watch_note": ""},
    "600958": {"name": "东方证券", "sector": "券商", "watch_note": ""},
    "601088": {"name": "中国神华", "sector": "煤炭", "watch_note": ""},
    "601166": {"name": "兴业银行", "sector": "银行", "watch_note": ""},
    "601225": {"name": "陕西煤业", "sector": "煤炭", "watch_note": ""},
    "601288": {"name": "农业银行", "sector": "银行", "watch_note": ""},
    "601298": {"name": "青岛港",   "sector": "港口", "watch_note": ""},
    "601318": {"name": "中国平安", "sector": "保险", "watch_note": ""},
    "601328": {"name": "交通银行", "sector": "银行", "watch_note": ""},
    "601398": {"name": "工商银行", "sector": "银行", "watch_note": ""},
    "601728": {"name": "中国电信", "sector": "电信", "watch_note": ""},
    "601857": {"name": "中国石油", "sector": "能源", "watch_note": ""},
    "601919": {"name": "中远海控", "sector": "航运", "watch_note": ""},
    "601939": {"name": "建设银行", "sector": "银行", "watch_note": ""},
}

EXCLUDED_STOCKS = [
    {"code": "601006", "name": "大秦铁路", "reason": "结构剔除：全期波动带仅 0.16 (<0.18)，MA120 均线波段物理失效"},
    {"code": "600570", "name": "恒生电子", "reason": "结构禁用：高波成长科技股（历史回撤 -40%、胜率 50%），不适合白马 MA120 波段"},
]

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def now_cn() -> datetime.datetime:
    return datetime.datetime.now(TZ_CN)


def normalize_code(code: str) -> str:
    return re.sub(r"^(sh|sz|bj)", "", code.strip().lower()).zfill(6)


def yf_ticker(code: str) -> str:
    c = normalize_code(code)
    return f"{c}.SS" if c.startswith(("6", "5", "9")) else f"{c}.SZ"


def tx_prefix(code: str) -> str:
    c = normalize_code(code)
    return "sh" if c.startswith(("6", "5", "9")) else "sz"


def _safe_float(val: Any) -> Optional[float]:
    if val is None or str(val).strip() in ("", "--", "-", "null", "None", "nan"):
        return None
    try:
        v = float(val)
        return None if math.isnan(v) else v
    except (ValueError, TypeError):
        return None


def find_website_dir() -> Path:
    script_dir = Path(__file__).resolve().parent
    return script_dir.parent if script_dir.name == "scripts" else script_dir


# ════════════════════════════════════════════════════════════════════════════
# 📡  行情与历史几何复权 K 线抓取
# ════════════════════════════════════════════════════════════════════════════

def get_tencent_realtime_quotes(codes: List[str]) -> Dict[str, Dict[str, float]]:
    """批量拉取腾讯财经实时行情（用于盘中/收盘即时价与今日涨跌幅）。"""
    prefixed = [f"{tx_prefix(c)}{normalize_code(c)}" for c in codes]
    url = f"https://qt.gtimg.cn/q={','.join(prefixed)}"
    out: Dict[str, Dict[str, float]] = {}
    try:
        req = urllib.request.Request(url, headers={"User-Agent": _UA})
        with urllib.request.urlopen(req, timeout=12) as resp:
            text = resp.read().decode("gbk", errors="ignore")
        for line in text.strip().split(";"):
            m = re.match(r'\s*v_(\w+)="([^"]*)"', line)
            if not m:
                continue
            code = m.group(1)[2:]
            vals = m.group(2).split("~")
            if len(vals) < 35:
                continue
            price = _safe_float(vals[3])
            pre_close = _safe_float(vals[4])
            chg_pct = _safe_float(vals[32])
            if price and price > 0:
                if chg_pct is None and pre_close and pre_close > 0:
                    chg_pct = round((price - pre_close) / pre_close * 100.0, 2)
                out[code] = {
                    "price": price,
                    "pre_close": pre_close or 0.0,
                    "change_pct": round(chg_pct or 0.0, 2),
                }
    except Exception as e:
        logging.warning("腾讯实时行情拉取失败: %s", e)
    return out


def fetch_yfinance_batch(codes: List[str], end_date: str) -> Dict[str, pd.DataFrame]:
    """
    批量拉取近 4 年日 K（满足 MA120 + 625日滚动分位窗口，共需约 760+ 交易日）。
    使用 auto_adjust=False 同时保留 Close（原始收盘价）与 Adj Close（几何全收益复权价）。
    """
    import yfinance as yf

    end_dt = datetime.datetime.strptime(end_date, "%Y-%m-%d")
    start_str = (end_dt - datetime.timedelta(days=1650)).strftime("%Y-%m-%d")
    end_plus = (end_dt + datetime.timedelta(days=2)).strftime("%Y-%m-%d")

    tickers = [yf_ticker(c) for c in codes]
    ticker_to_code = {yf_ticker(c): c for c in codes}
    result: Dict[str, pd.DataFrame] = {}

    try:
        logging.info("批量拉取 yfinance 几何复权日线 (%d 只, %s ~ %s)...", len(codes), start_str, end_date)
        raw_df = yf.download(
            tickers,
            start=start_str,
            end=end_plus,
            auto_adjust=False,
            progress=False,
            group_by="ticker",
            threads=True,
        )
        if raw_df is not None and not raw_df.empty:
            is_multi = isinstance(raw_df.columns, pd.MultiIndex)
            for tk, code in ticker_to_code.items():
                try:
                    sub = raw_df[tk].copy() if is_multi else raw_df.copy()
                    sub = sub.dropna(subset=["Close"])
                    if len(sub) < 150:
                        continue
                    df_c = pd.DataFrame({
                        "trade_date": pd.to_datetime(sub.index).strftime("%Y-%m-%d"),
                        "close": pd.to_numeric(sub["Close"], errors="coerce").values,
                        "adj_close": pd.to_numeric(sub["Adj Close"], errors="coerce").values,
                    }).dropna()
                    df_c = df_c[df_c["trade_date"] <= end_date].drop_duplicates(subset=["trade_date"]).sort_values("trade_date").reset_index(drop=True)
                    if len(df_c) >= 150:
                        result[code] = df_c
                except Exception:
                    continue
    except Exception as e:
        logging.warning("yfinance 批量拉取异常: %s", e)

    # 对缺失标的逐只重试一次
    missing = [c for c in codes if c not in result]
    for code in missing:
        try:
            tk = yf_ticker(code)
            sub = yf.download(tk, start=start_str, end=end_plus, auto_adjust=False, progress=False)
            if sub is not None and not sub.empty:
                if isinstance(sub.columns, pd.MultiIndex):
                    sub.columns = [col[0] for col in sub.columns]
                sub = sub.dropna(subset=["Close"])
                df_c = pd.DataFrame({
                    "trade_date": pd.to_datetime(sub.index).strftime("%Y-%m-%d"),
                    "close": pd.to_numeric(sub["Close"], errors="coerce").values,
                    "adj_close": pd.to_numeric(sub["Adj Close"], errors="coerce").values,
                }).dropna()
                df_c = df_c[df_c["trade_date"] <= end_date].drop_duplicates(subset=["trade_date"]).sort_values("trade_date").reset_index(drop=True)
                if len(df_c) >= 150:
                    result[code] = df_c
        except Exception as e:
            logging.warning("yfinance 单股重试失败 (%s): %s", code, e)

    # 最后兜底：若存在仍缺失的标的，尝试腾讯前复权日线（约 900 日）
    still_missing = [c for c in codes if c not in result]
    for code in still_missing:
        try:
            url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={tx_prefix(code)}{code},day,,,900,qfq"
            r = requests.get(url, headers={"User-Agent": _UA}, timeout=8)
            if r.status_code == 200:
                d = r.json().get("data", {}).get(f"{tx_prefix(code)}{code}", {})
                day_data = d.get("qfqday", d.get("day", []))
                rows = [{"trade_date": x[0], "close": float(x[2]), "adj_close": float(x[2])} for x in day_data if len(x) >= 5]
                if len(rows) >= 150:
                    df_c = pd.DataFrame(rows)
                    df_c = df_c[df_c["trade_date"] <= end_date].drop_duplicates(subset=["trade_date"]).sort_values("trade_date").reset_index(drop=True)
                    result[code] = df_c
                    logging.info("腾讯 K 线兜底成功: %s (%d日)", code, len(df_c))
        except Exception as e:
            logging.warning("腾讯 K 线兜底失败 (%s): %s", code, e)

    return result


def get_dividend_yield_map(codes: List[str]) -> Dict[str, Dict[str, Any]]:
    """批量获取近 1 年每股分红（优先复用现有白马脚本的稳定分红逻辑，失败时静默降级）。"""
    out: Dict[str, Dict[str, Any]] = {}
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import quantum_etf_whitehorse as old_wh  # noqa: E402
        out = old_wh.get_dividend_data_batch(codes)
    except Exception as e:
        logging.warning("分红数据复用拉取失败（不影响核心策略计算）: %s", e)
    return out


# ════════════════════════════════════════════════════════════════════════════
# 🧮  核心 625 日零前视滚动分位计算
# ════════════════════════════════════════════════════════════════════════════

def compute_stock_signal(
    code: str,
    meta: Dict[str, Any],
    df_k: Optional[pd.DataFrame],
    realtime_q: Optional[Dict[str, float]],
    div_info: Dict[str, Any],
    target_date: str,
    is_today: bool,
) -> Dict[str, Any]:
    name = meta["name"]
    sector = meta["sector"]
    watch_note = meta.get("watch_note", "")
    dps = float(div_info.get("dividend_per_share", 0.0) or 0.0)
    div_desc = str(div_info.get("dividend_desc", "") or "")

    if df_k is None or len(df_k) < MA_WINDOW + MIN_PERIODS:
        return {
            "code": code, "name": name, "sector": sector, "watch_note": watch_note,
            "price": 0.0, "ma120": 0.0, "ma5": 0.0, "ratio": 0.0, "ma120_dev_pct": 0.0,
            "buy1": 0.0, "buy2": 0.0, "sell": 0.0,
            "buy1_ratio": 0.0, "buy2_ratio": 0.0, "sell_ratio": 0.0,
            "to_buy1_pct": 0.0, "change_pct": 0.0, "ma5_turned": False,
            "vol_tier": "待计算", "roll_days": 0,
            "dividend_per_share": dps, "dividend_yield": 0.0, "dividend_desc": div_desc,
            "status": "数据失效", "emoji": "❌",
        }

    df = df_k.copy()

    # 若查询今日且拿到实时价，且 K 线最新日期早于今日，或同日更新收盘价
    if is_today and realtime_q and realtime_q.get("price", 0.0) > 0:
        rt_p = float(realtime_q["price"])
        last_dt = str(df["trade_date"].iloc[-1])
        if last_dt == target_date:
            # 保持几何复权今日因子 = 1.0
            df.loc[df.index[-1], "close"] = rt_p
            df.loc[df.index[-1], "adj_close"] = rt_p
        elif last_dt < target_date:
            # 将历史 adj_close 无需重缩放（yfinance 最新日因子本就是 1.0），追加今日实时价
            new_row = pd.DataFrame([{"trade_date": target_date, "close": rt_p, "adj_close": rt_p}])
            df = pd.concat([df, new_row], ignore_index=True)

    # 严格基于几何复权全收益收盘价计算 MA120、MA5、ratio 及 shift(1) 滚动分位
    df["ma120_adj"] = df["adj_close"].rolling(MA_WINDOW).mean()
    df["ma5_adj"] = df["adj_close"].rolling(MA5_WINDOW).mean()
    df["ratio"] = df["adj_close"] / df["ma120_adj"]
    r_past = df["ratio"].shift(1)  # 严格零前视：仅使用截至 t-1 的过去 625 个交易日

    df["b1_r"] = r_past.rolling(ROLL_WINDOW, min_periods=MIN_PERIODS).quantile(Q_BUY1)
    b2_raw = r_past.rolling(ROLL_WINDOW, min_periods=MIN_PERIODS).quantile(Q_BUY2)
    df["b2_r"] = np.minimum(b2_raw, df["b1_r"] - 0.015)
    sp_raw = r_past.rolling(ROLL_WINDOW, min_periods=MIN_PERIODS).quantile(Q_SELL)
    df["sp_r"] = np.maximum(sp_raw, df["b1_r"] + 0.05)

    valid_df = df.dropna(subset=["ma120_adj", "ma5_adj", "b1_r", "b2_r", "sp_r"]).reset_index(drop=True)
    if valid_df.empty:
        return compute_stock_signal(code, meta, None, None, div_info, target_date, is_today)

    last = valid_df.iloc[-1]
    prev_close = float(valid_df.iloc[-2]["close"]) if len(valid_df) >= 2 else float(last["close"])
    price = float(last["close"])
    adj_p = float(last["adj_close"])
    factor = (adj_p / price) if price > 0 else 1.0

    # 将复权均线精确映射回当日原始人民币价位（今日 factor == 1.0，历史日期自动对齐当日裸价）
    ma120_disp = float(last["ma120_adj"]) / factor
    ma5_disp = float(last["ma5_adj"]) / factor
    ratio = float(last["ratio"])
    b1_r = float(last["b1_r"])
    b2_r = float(last["b2_r"])
    sp_r = float(last["sp_r"])

    buy1_p = round(ma120_disp * b1_r, 2)
    buy2_p = round(ma120_disp * b2_r, 2)
    sell_p = round(ma120_disp * sp_r, 2)
    ma120_round = round(ma120_disp, 2)
    ma5_round = round(ma5_disp, 2)

    if is_today and realtime_q and realtime_q.get("price", 0.0) > 0:
        change_pct = float(realtime_q["change_pct"])
    else:
        change_pct = round((price - prev_close) / prev_close * 100.0, 2) if prev_close > 0 else 0.0

    ma120_dev_pct = round((ratio - 1.0) * 100.0, 2)
    to_buy1_pct = round((price - buy1_p) / price * 100.0, 2) if price > 0 else 0.0
    ma5_turned = (adj_p > float(last["ma5_adj"]))
    roll_days = int(min(ROLL_WINDOW, df["ratio"].dropna().shape[0] - 1))

    # 诊断性波动标签（仅作前端展示分组，绝不替代滚动分位规则）
    if b1_r < 0.90:
        vol_tier = "低价/高波"
    elif b1_r < 0.95:
        vol_tier = "中价/中波"
    else:
        vol_tier = "高价/低波"

    div_yield = round((dps / price) * 100.0, 2) if (price > 0 and dps > 0) else 0.0

    # 信号判定（100% 复刻方案 A 回测逻辑）
    status_str = "正常"
    emoji = "⚪"
    if ratio >= sp_r:
        status_str = "卖出信号"
        emoji = "💰"
    elif ratio <= b1_r:
        if REQUIRE_MA5_TURN and not ma5_turned:
            status_str = "破位待稳"
            emoji = "⏳"
        elif ratio <= b2_r:
            status_str = "二批加仓"
            emoji = "🚨🚨"
        else:
            status_str = "首批买入"
            emoji = "🚨"
    elif 0.0 < to_buy1_pct <= NEAR_PCT:
        status_str = "即将到位"
        emoji = "📉"

    return {
        "code": code,
        "name": name,
        "sector": sector,
        "watch_note": watch_note,
        "data_date": str(last["trade_date"]),
        "price": round(price, 2),
        "ma120": ma120_round,
        "ma5": ma5_round,
        "ratio": round(ratio, 4),
        "ma120_dev_pct": ma120_dev_pct,
        "buy1": buy1_p,
        "buy2": buy2_p,
        "sell": sell_p,
        "buy1_ratio": round(b1_r, 4),
        "buy2_ratio": round(b2_r, 4),
        "sell_ratio": round(sp_r, 4),
        "to_buy1_pct": to_buy1_pct,
        "change_pct": change_pct,
        "ma5_turned": ma5_turned,
        "vol_tier": vol_tier,
        "roll_days": roll_days,
        "dividend_per_share": round(dps, 3),
        "dividend_yield": div_yield,
        "dividend_desc": div_desc,
        "status": status_str,
        "emoji": emoji,
    }


# ════════════════════════════════════════════════════════════════════════════
# 📢  钉钉推送（修复 Testing 安全词 + errcode 严格校验）
# ════════════════════════════════════════════════════════════════════════════

def send_dingtalk(token: str, title: str, content: str) -> bool:
    if not token:
        logging.warning("未配置钉钉 Token，跳过推送")
        return False
    # 确保包含钉钉自定义机器人安全关键词 "Testing"
    if "Testing" not in title and "Testing" not in content:
        title = f"[Testing] {title}"
    url = f"https://oapi.dingtalk.com/robot/send?access_token={token}"
    payload = {"msgtype": "markdown", "markdown": {"title": title, "text": content}}
    try:
        r = requests.post(url, headers={"Content-Type": "application/json"}, json=payload, timeout=12)
        if r.status_code == 200:
            body = r.json()
            if body.get("errcode") == 0:
                logging.info("钉钉消息推送成功")
                return True
            logging.error("钉钉推送返回业务错误: %s", body)
        else:
            logging.error("钉钉消息推送失败 HTTP %d", r.status_code)
    except Exception as e:
        logging.error("钉钉消息推送异常: %s", e)
    return False


def build_dingtalk_message(signals: Dict[str, List[Dict[str, Any]]], is_friday: bool, target_date: str) -> Optional[Tuple[str, str]]:
    has_action = bool(signals["buy"] or signals["buy2"] or signals["sell"] or signals["near"])
    if not has_action and not is_friday:
        return None

    title = (
        f"Testing | {target_date} 白马滚动分位预警"
        if has_action
        else f"Testing | {target_date} 白马滚动分位周报"
    )
    lines = [
        f"## 🔄 {title}",
        f"> ⏳ 基准日：`{target_date}` ｜ 38股结构宽池 · 625日滚动 P05/P03/P95 · MA5企稳 · 单档 8%",
        "",
    ]

    def _fmt(items: List[Dict[str, Any]], mode: str) -> str:
        buf = []
        for s in items:
            wn = f" [{s['watch_note']}]" if s.get("watch_note") else ""
            if mode == "sell":
                buf.append(
                    f"- **{s['name']}** ({s['code']}){wn}  \n"
                    f"  现价 **{s['price']:.2f}** ({s['change_pct']:+.2f}%) | 价/MA120 `{s['ratio']:.3f}` ≥ 卖线 `{s['sell_ratio']:.3f}` (**{s['sell']:.2f}**)"
                )
            elif mode == "buy2":
                buf.append(
                    f"- **{s['name']}** ({s['code']}){wn}  \n"
                    f"  现价 **{s['price']:.2f}** ({s['change_pct']:+.2f}%) | 站上MA5 `{s['ma5']:.2f}` | 触发二批 `{s['buy2_ratio']:.3f}` (**{s['buy2']:.2f}**)"
                )
            elif mode == "buy":
                buf.append(
                    f"- **{s['name']}** ({s['code']}){wn}  \n"
                    f"  现价 **{s['price']:.2f}** ({s['change_pct']:+.2f}%) | 站上MA5 `{s['ma5']:.2f}` | 触发首批 `{s['buy1_ratio']:.3f}` (**{s['buy1']:.2f}**)"
                )
            else:
                hint = f"破位待稳 (待站上MA5 {s['ma5']:.2f})" if s["status"] == "破位待稳" else f"距买1仅 {s['to_buy1_pct']:+.2f}%"
                buf.append(
                    f"- **{s['name']}** ({s['code']}){wn}  \n"
                    f"  现价 **{s['price']:.2f}** ({s['change_pct']:+.2f}%) | 买1 `{s['buy1']:.2f}` (`{s['buy1_ratio']:.3f}×`) | {hint}"
                )
        return "\n".join(buf)

    if signals["buy2"]:
        lines.append("### 🚨🚨 二批加仓信号（跌破滚动 P03 且站上 MA5）\n" + _fmt(signals["buy2"], "buy2") + "\n")
    if signals["buy"]:
        lines.append("### 🚨 首批买入信号（跌破滚动 P05 且站上 MA5）\n" + _fmt(signals["buy"], "buy") + "\n")
    if signals["sell"]:
        lines.append("### 💰 高抛止盈信号（突破滚动 P95）\n" + _fmt(signals["sell"], "sell") + "\n")
    if signals["near"]:
        lines.append("### 📉 即将到位 / 破位待稳\n" + _fmt(signals["near"], "near") + "\n")

    lines.append("---\n*注：本策略定位为 ≤85% 均仓 + 低频纪律轮动配置，8.5 年长周期未显著跑赢等权买入持有。*")
    return title, "\n".join(lines)


# ════════════════════════════════════════════════════════════════════════════
# 💾  保存 JSON 与主流程
# ════════════════════════════════════════════════════════════════════════════

def save_rolling_data(payload: Dict[str, Any], target_date: str, no_publish: bool) -> None:
    website_dir = find_website_dir()
    data_dir = website_dir / "data"
    hist_dir = data_dir / "history"
    hist_dir.mkdir(parents=True, exist_ok=True)

    main_file = data_dir / "whitehorse_rolling_data.json"
    hist_file = hist_dir / f"whitehorse_rolling_data_{target_date}.json"

    with open(main_file, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    with open(hist_file, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    logging.info("已写出滚动分位数据: %s 与 %s", main_file, hist_file)

    if no_publish:
        return

    import subprocess
    subprocess.run(["git", "-C", str(website_dir), "add", "data/"], check=True)
    status_res = subprocess.run(["git", "-C", str(website_dir), "status", "--porcelain"], capture_output=True, text=True)
    if not status_res.stdout.strip():
        logging.info("数据无变化，跳过 Git 提交")
        return
    subprocess.run(["git", "-C", str(website_dir), "commit", "-m", f"auto: update whitehorse rolling data {target_date}"], check=True)
    subprocess.run(["git", "-C", str(website_dir), "push"], check=True)


def run_rolling_monitor(target_date: str, no_publish: bool, dingtalk_token: str, no_notify: bool = False) -> None:
    cn_now = now_cn()
    today_str = cn_now.strftime("%Y-%m-%d")
    is_today = (target_date == today_str)
    is_friday = (datetime.datetime.strptime(target_date, "%Y-%m-%d").weekday() == 4)

    codes = sorted(POOL_38_STOCKS.keys())
    logging.info("开始白马股滚动分位巡检 (目标日: %s, 北京时间: %s, 共 %d 只)...", target_date, cn_now.strftime("%Y-%m-%d %H:%M:%S"), len(codes))

    rt_quotes = get_tencent_realtime_quotes(codes) if is_today else {}
    klines = fetch_yfinance_batch(codes, target_date)
    div_map = get_dividend_yield_map(codes)

    signals: Dict[str, List[Dict[str, Any]]] = {"buy": [], "buy2": [], "sell": [], "near": [], "all_status": []}

    for code in codes:
        item = compute_stock_signal(
            code,
            POOL_38_STOCKS[code],
            klines.get(code),
            rt_quotes.get(code),
            div_map.get(code, {}),
            target_date,
            is_today,
        )
        signals["all_status"].append(item)
        st = item["status"]
        if st == "卖出信号":
            signals["sell"].append(item)
        elif st == "二批加仓":
            signals["buy2"].append(item)
        elif st == "首批买入":
            signals["buy"].append(item)
        elif st in ("破位待稳", "即将到位"):
            signals["near"].append(item)

    # 按距买点1空间升序排列
    signals["all_status"].sort(key=lambda x: (999.0 if x["status"] == "数据失效" else x["to_buy1_pct"]))
    signals["near"].sort(key=lambda x: x["to_buy1_pct"])
    signals["sell"].sort(key=lambda x: -(x["ratio"] - x["sell_ratio"]))

    valid_cnt = sum(1 for x in signals["all_status"] if x["status"] != "数据失效")
    logging.info(
        "滚动分位巡检完成：有效 %d/%d 只 | 买入 %d (二批 %d) | 待稳/临近 %d | 卖出 %d",
        valid_cnt, len(codes), len(signals["buy"]), len(signals["buy2"]), len(signals["near"]), len(signals["sell"]),
    )

    payload = {
        "strategy_version": "P0.5.2-Rolling-PlanA",
        "update_time": cn_now.strftime("%Y-%m-%d %H:%M:%S") + " (UTC+8)",
        "target_date": target_date,
        "params": {
            "pool_size": len(codes),
            "ma_window": MA_WINDOW,
            "ma5_window": MA5_WINDOW,
            "roll_window": ROLL_WINDOW,
            "q_buy1": Q_BUY1,
            "q_buy2": Q_BUY2,
            "q_sell": Q_SELL,
            "require_ma5_turn": REQUIRE_MA5_TURN,
            "slot_pct": SLOT_PCT,
        },
        "positioning": "8.5年长周期未跑赢等权买入持有；真实定位为 ≤85% 均仓 + 每年 10~15 次低频纪律低吸高抛 + 宽池轮动补位，拿到接近满仓持有的长期收益，而非持续超额 Alpha。",
        "excluded_stocks": EXCLUDED_STOCKS,
        "signals": {
            "buy": signals["buy"],
            "buy2": signals["buy2"],
            "sell": signals["sell"],
            "near": signals["near"],
        },
        "all_status": signals["all_status"],
    }

    if no_notify:
        logging.info("启用 --no-notify，跳过钉钉推送。")
    elif is_today:
        msg = build_dingtalk_message(signals, is_friday, target_date)
        if msg:
            send_dingtalk(dingtalk_token, msg[0], msg[1])
        else:
            logging.info("今日无交易信号且非周五，跳过钉钉推送。")
    else:
        logging.info("历史日期回溯，跳过钉钉推送。")

    save_rolling_data(payload, target_date, no_publish=no_publish)


def main() -> None:
    parser = argparse.ArgumentParser(description="白马股 MA120 滚动分位自适应监控系统 (方案 A)")
    parser.add_argument("--once", action="store_true", help="运行一次后退出")
    parser.add_argument("--webhook", default="", help="自定义钉钉 Webhook Token")
    parser.add_argument("--no-publish", action="store_true", help="跳过自动 Git 提交推送")
    parser.add_argument("--no-notify", action="store_true", help="跳过钉钉推送")
    parser.add_argument("--date", default="", help="历史日期 YYYY-MM-DD（留空=北京时间今日）")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[logging.StreamHandler(sys.stdout)],
    )
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    token = args.webhook.strip() or os.environ.get("DINGTALK_TOKEN", "").strip() or DEFAULT_DINGTALK_TOKEN
    target_date = args.date.strip() if args.date.strip() else now_cn().strftime("%Y-%m-%d")
    run_rolling_monitor(target_date, args.no_publish, token, no_notify=args.no_notify)


if __name__ == "__main__":
    main()
