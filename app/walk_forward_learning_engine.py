from __future__ import annotations

import datetime
import json
import math
import os
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from lightgbm import LGBMClassifier
from sklearn.metrics import accuracy_score, precision_score, roc_auc_score

from app.config import DB_PATH
from app.database import db
from app.indicators import add_indicators

MODEL_PATH = Path(__file__).resolve().parent.parent / "data" / "confluence_model.joblib"
WF_REPORT_PATH = Path(__file__).resolve().parent.parent / "data" / "wf_learning_report.json"

LOOKBACK_WINDOWS = [5, 7, 10, 15, 30, 60, 90]

# 360° Technical Footprint Features (Daily + Multi-Indicator + Multi-Window)
FEATURE_NAMES = [
    # 1. Price Geometry & Volatility Squeeze
    "gap_pct",
    "is_deep_gap",
    "prev_body_ratio",
    "prev_uwick_ratio",
    "prev_lwick_ratio",
    "prev_rng_atr_ratio",
    "is_nr7",
    "is_inside_day",
    # 2. Institutional Milestones & Liquidity Anchors
    "dist_round_milestone_pct",
    "dist_pdh_pct",
    "dist_pdl_pct",
    "dist_pwh_pct",
    "dist_pwl_pct",
    "dist_s20_pct",
    "dist_s100_pct",
    "headroom_ratio",
    # 3. Volume & Absorption Footprints
    "rvol_prev",
    "rvol_5d",
    "vol_surge_prev",
    # 4. Technical Trend & Momentum (EMA, RSI, ADX, CCI, MFI, MACD, Supertrend)
    "ema_dist9_pct",
    "ema_dist21_pct",
    "ema_dist50_pct",
    "ema_alignment",
    "rsi14",
    "rsi_slope",
    "atr14_pct",
    "adx14",
    "adx_slope",
    "cci20",
    "mfi14",
    "macd_hist_pct",
    "supertrend_dir",
    # 5. Universe Breadth & Direction
    "mkt_green_ratio",
    "dir_code",  # 1 for LONG, -1 for SHORT
]


def _compute_daily_indicators_strictly_causal(df_sym: pd.DataFrame) -> pd.DataFrame:
    """
    Compute all daily technical indicators strictly causally (at row i, only 0..i are used).
    Includes EMA(9/20/21/50/200), ATR14, RSI14, ADX14, CCI20, MFI14, MACD, Supertrend(10,3).
    """
    df = df_sym.sort_values("ts").reset_index(drop=True).copy()
    c = df["close"].astype(float)
    h = df["high"].astype(float)
    l = df["low"].astype(float)
    v = df["volume"].astype(float)

    df["ema9"] = c.ewm(span=9, adjust=False).mean()
    df["ema21"] = c.ewm(span=21, adjust=False).mean()
    df["ema50"] = c.ewm(span=50, adjust=False).mean()
    df["ema200"] = c.ewm(span=200, adjust=False).mean()

    prev_c = c.shift(1).fillna(c.iloc[0])
    tr = pd.concat([h - l, (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    atr14 = tr.ewm(alpha=1 / 14, adjust=False).mean().bfill().replace(0.0, 0.01)
    df["atr14"] = atr14

    delta = c.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0.0)).ewm(alpha=1 / 14, adjust=False).mean()
    rs = gain / loss.replace(0.0, np.nan)
    df["rsi14"] = (100.0 - (100.0 / (1.0 + rs))).fillna(50.0)

    # ADX(14)
    up_move = h.diff()
    down_move = -l.diff()
    p_dm = pd.Series(np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=df.index)
    m_dm = pd.Series(np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=df.index)
    p_di = 100.0 * p_dm.ewm(alpha=1 / 14, adjust=False).mean() / atr14
    m_di = 100.0 * m_dm.ewm(alpha=1 / 14, adjust=False).mean() / atr14
    dx = (100.0 * (p_di - m_di).abs() / (p_di + m_di).replace(0.0, np.nan)).fillna(0.0)
    df["adx14"] = dx.ewm(alpha=1 / 14, adjust=False).mean().fillna(0.0)

    # CCI(20)
    tp = (h + l + c) / 3.0
    tp_sma = tp.rolling(20, min_periods=5).mean()
    tp_mad = (tp - tp_sma).abs().rolling(20, min_periods=5).mean().replace(0.0, np.nan)
    df["cci20"] = ((tp - tp_sma) / (0.015 * tp_mad)).fillna(0.0).clip(-400.0, 400.0)

    # MFI(14)
    raw_mf = tp * v
    tp_diff = tp.diff()
    pos_mf = pd.Series(np.where(tp_diff > 0, raw_mf, 0.0), index=df.index).rolling(14, min_periods=3).sum()
    neg_mf = pd.Series(np.where(tp_diff < 0, raw_mf, 0.0), index=df.index).rolling(14, min_periods=3).sum().replace(0.0, np.nan)
    df["mfi14"] = (100.0 - (100.0 / (1.0 + (pos_mf / neg_mf)))).fillna(50.0)

    # MACD(12,26,9)
    ema12 = c.ewm(span=12, adjust=False).mean()
    ema26 = c.ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    macd_sig = macd.ewm(span=9, adjust=False).mean()
    df["macd_hist_pct"] = ((macd - macd_sig) / c.replace(0.0, 1.0) * 100.0).fillna(0.0)

    # Supertrend(10, 3)
    atr10 = tr.ewm(alpha=1 / 10, adjust=False).mean().bfill()
    hl2 = (h + l) / 2.0
    ub = (hl2 + 3.0 * atr10).to_numpy()
    lb = (hl2 - 3.0 * atr10).to_numpy()
    c_arr = c.to_numpy()
    n = len(df)
    st_dir = np.ones(n, dtype=float)
    f_ub, f_lb = ub.copy(), lb.copy()
    for i in range(1, n):
        f_lb[i] = lb[i] if (lb[i] > f_lb[i - 1] or c_arr[i - 1] < f_lb[i - 1]) else f_lb[i - 1]
        f_ub[i] = ub[i] if (ub[i] < f_ub[i - 1] or c_arr[i - 1] > f_ub[i - 1]) else f_ub[i - 1]
        if st_dir[i - 1] == 1:
            st_dir[i] = -1.0 if c_arr[i] < f_lb[i] else 1.0
        else:
            st_dir[i] = 1.0 if c_arr[i] > f_ub[i] else -1.0
    df["supertrend_dir"] = st_dir

    df["vol_med20"] = v.rolling(20, min_periods=5).median().bfill().replace(0.0, 1.0)
    df["vol_mean5"] = v.rolling(5, min_periods=2).mean().bfill().replace(0.0, 1.0)
    return df


def build_condition_signature(feat: dict[str, Any], market_regime: str) -> str:
    """
    Create a discrete conditional signature for pattern-level empirical learning.
    Example: 'NEAR_RES|VOL_UP|ADX_UP|ST_BULL|BULL_FAVORABLE'
    """
    # Location relative to resistance/support
    dist_res = min(abs(float(feat.get("dist_pdh_pct", 5.0))), abs(float(feat.get("dist_pwh_pct", 5.0))))
    dist_sup = min(abs(float(feat.get("dist_pdl_pct", 5.0))), abs(float(feat.get("dist_pwl_pct", 5.0))))
    if dist_res <= 0.8:
        loc_tag = "NEAR_RES"
    elif dist_sup <= 0.8:
        loc_tag = "NEAR_SUP"
    else:
        loc_tag = "MID_RANGE"

    rvol = float(feat.get("rvol_prev", 1.0))
    vol_tag = "VOL_SURGE" if rvol >= 1.35 else ("VOL_DRY" if rvol < 0.8 else "VOL_NORM")

    adx_sl = float(feat.get("adx_slope", 0.0))
    adx_tag = "ADX_UP" if adx_sl > 0.5 else "ADX_FLAT"

    st_tag = "ST_BULL" if float(feat.get("supertrend_dir", 1.0)) > 0 else "ST_BEAR"
    return f"{loc_tag}|{vol_tag}|{adx_tag}|{st_tag}|{market_regime}"


def extract_symbol_features(df_sym: pd.DataFrame, mkt_breadth: dict[datetime.date, float]) -> list[dict[str, Any]]:
    """
    Extract zero-lookahead 360-degree feature rows for all valid dates of a symbol.
    All features used to predict Day t (at open / pre-market of Day t) come strictly from <= Day t-1
    (plus gap from Day t-1 close to Day t open if known at open, or strictly <= t-1 for EOD->NextDay).
    """
    if len(df_sym) < 35:
        return []

    df = _compute_daily_indicators_strictly_causal(df_sym)
    closes = df["close"].to_numpy(dtype=float)
    opens = df["open"].to_numpy(dtype=float)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    vols = df["volume"].to_numpy(dtype=float)
    dates = df["dt"].tolist()
    sym = str(df.iloc[0]["symbol"])

    ema9 = df["ema9"].to_numpy()
    ema21 = df["ema21"].to_numpy()
    ema50 = df["ema50"].to_numpy()
    atr14 = df["atr14"].to_numpy()
    rsi14 = df["rsi14"].to_numpy()
    adx14 = df["adx14"].to_numpy()
    cci20 = df["cci20"].to_numpy()
    mfi14 = df["mfi14"].to_numpy()
    macd_hist = df["macd_hist_pct"].to_numpy()
    st_dir = df["supertrend_dir"].to_numpy()
    vol_med20 = df["vol_med20"].to_numpy()
    vol_mean5 = df["vol_mean5"].to_numpy()
    n = len(df)

    records: list[dict[str, Any]] = []
    # Start from index 30 so 30-day indicators are warmed up
    for i in range(30, n):
        trade_date = dates[i]
        today_open = opens[i]
        if today_open <= 0:
            continue

        c_prev = closes[i - 1]
        o_prev = opens[i - 1]
        h_prev = highs[i - 1]
        l_prev = lows[i - 1]
        v_prev = vols[i - 1]

        rng_prev = max(0.01, h_prev - l_prev)
        body_prev = abs(c_prev - o_prev)
        uwick_prev = h_prev - max(o_prev, c_prev)
        lwick_prev = min(o_prev, c_prev) - l_prev

        gap_pct = round((today_open - c_prev) / max(0.01, c_prev) * 100.0, 2)
        is_deep_gap = 1.0 if abs(gap_pct) >= 1.0 else 0.0
        prev_body_ratio = round(body_prev / rng_prev, 4)
        prev_uwick_ratio = round(uwick_prev / rng_prev, 4)
        prev_lwick_ratio = round(lwick_prev / rng_prev, 4)
        prev_rng_atr_ratio = round(rng_prev / max(0.01, atr14[i - 1]), 3)

        recent_ranges = highs[max(0, i - 7) : i] - lows[max(0, i - 7) : i]
        is_nr7 = 1.0 if len(recent_ranges) >= 7 and rng_prev <= np.min(recent_ranges) else 0.0
        is_inside_day = 1.0 if (h_prev <= highs[i - 2] and l_prev >= lows[i - 2]) else 0.0

        if c_prev >= 10000:
            round_step = 1000.0
        elif c_prev >= 3000:
            round_step = 500.0
        elif c_prev >= 1000:
            round_step = 100.0
        elif c_prev >= 300:
            round_step = 50.0
        else:
            round_step = 10.0

        round_ssl = math.floor(today_open / round_step) * round_step
        round_bsl = math.ceil(today_open / round_step) * round_step

        dist_pdh_pct = round((h_prev - today_open) / today_open * 100.0, 2)
        dist_pdl_pct = round((today_open - l_prev) / today_open * 100.0, 2)
        pwh = float(np.max(highs[max(0, i - 6) : max(0, i - 1)])) if i >= 6 else h_prev
        pwl = float(np.min(lows[max(0, i - 6) : max(0, i - 1)])) if i >= 6 else l_prev
        dist_pwh_pct = round((pwh - today_open) / today_open * 100.0, 2)
        dist_pwl_pct = round((today_open - pwl) / today_open * 100.0, 2)

        s20h = float(np.max(highs[max(0, i - 20) : i]))
        s20l = float(np.min(lows[max(0, i - 20) : i]))
        s100h = float(np.max(highs[max(0, i - 100) : i])) if i >= 20 else s20h
        s100l = float(np.min(lows[max(0, i - 100) : i])) if i >= 20 else s20l

        rvol_prev = round(v_prev / max(1.0, vol_med20[i - 1]), 2)
        rvol_5d = round(vol_mean5[i - 1] / max(1.0, vol_med20[i - 1]), 2)
        v_prev2 = vols[i - 2] if i >= 2 else v_prev
        vol_surge_prev = round(v_prev / max(1.0, v_prev2), 2)

        ema_dist9_pct = round((c_prev - ema9[i - 1]) / max(0.01, ema9[i - 1]) * 100.0, 2)
        ema_dist21_pct = round((c_prev - ema21[i - 1]) / max(0.01, ema21[i - 1]) * 100.0, 2)
        ema_dist50_pct = round((c_prev - ema50[i - 1]) / max(0.01, ema50[i - 1]) * 100.0, 2)
        ema_align = 1.0 if (ema9[i - 1] > ema21[i - 1] > ema50[i - 1]) else (-1.0 if (ema9[i - 1] < ema21[i - 1] < ema50[i - 1]) else 0.0)

        r14 = round(rsi14[i - 1], 1)
        r14_prev3 = rsi14[i - 4] if i >= 4 else r14
        rsi_slope = round(r14 - r14_prev3, 1)
        atr_pct = round(atr14[i - 1] / max(0.01, c_prev) * 100.0, 2)
        adx_val = round(adx14[i - 1], 1)
        adx_prev3 = adx14[i - 4] if i >= 4 else adx_val
        adx_slope = round(adx_val - adx_prev3, 1)
        cci_val = round(cci20[i - 1], 1)
        mfi_val = round(mfi14[i - 1], 1)
        macd_h = round(macd_hist[i - 1], 3)
        st_val = float(st_dir[i - 1])

        mkt_grn = mkt_breadth.get(dates[i - 1], 50.0)

        # Multi-window context stats strictly from [i - W .. i - 1]
        win_stats: dict[int, dict[str, float]] = {}
        for w in LOOKBACK_WINDOWS:
            lo_idx = max(0, i - w)
            w_high = float(np.max(highs[lo_idx:i]))
            w_low = float(np.min(lows[lo_idx:i]))
            w_ret = round((c_prev - closes[lo_idx]) / max(0.01, closes[lo_idx]) * 100.0, 2)
            w_rng_pos = round((c_prev - w_low) / max(0.01, w_high - w_low), 3)
            w_rvol = round(float(np.mean(vols[lo_idx:i])) / max(1.0, vol_med20[i - 1]), 2)
            win_stats[w] = {"ret": w_ret, "pos": w_rng_pos, "rvol": w_rvol}

        # Actual Day i outcome (never leaked into features above!)
        h_today, l_today, c_today = highs[i], lows[i], closes[i]
        mfe_long = (h_today - today_open) / today_open * 100.0
        mae_long = (today_open - l_today) / today_open * 100.0
        eod_long = (c_today - today_open) / today_open * 100.0
        close_top_half = (c_today - l_today) / max(0.01, h_today - l_today) >= 0.65
        is_winner_long = 1 if (mfe_long >= 1.8 and mae_long <= 0.65 and eod_long >= 1.2 and close_top_half and (mfe_long / max(0.1, mae_long)) >= 2.5) else 0

        mfe_short = (today_open - l_today) / today_open * 100.0
        mae_short = (h_today - today_open) / today_open * 100.0
        eod_short = (today_open - c_today) / today_open * 100.0
        close_bot_half = (h_today - c_today) / max(0.01, h_today - l_today) >= 0.65
        is_winner_short = 1 if (mfe_short >= 1.8 and mae_short <= 0.65 and eod_short >= 1.2 and close_bot_half and (mfe_short / max(0.1, mae_short)) >= 2.5) else 0

        base_feats = {
            "gap_pct": gap_pct,
            "is_deep_gap": is_deep_gap,
            "prev_body_ratio": prev_body_ratio,
            "prev_uwick_ratio": prev_uwick_ratio,
            "prev_lwick_ratio": prev_lwick_ratio,
            "prev_rng_atr_ratio": prev_rng_atr_ratio,
            "is_nr7": is_nr7,
            "is_inside_day": is_inside_day,
            "dist_pdh_pct": dist_pdh_pct,
            "dist_pdl_pct": dist_pdl_pct,
            "dist_pwh_pct": dist_pwh_pct,
            "dist_pwl_pct": dist_pwl_pct,
            "rvol_prev": rvol_prev,
            "rvol_5d": rvol_5d,
            "vol_surge_prev": vol_surge_prev,
            "ema_dist9_pct": ema_dist9_pct,
            "ema_dist21_pct": ema_dist21_pct,
            "ema_dist50_pct": ema_dist50_pct,
            "ema_alignment": ema_align,
            "rsi14": r14,
            "rsi_slope": rsi_slope,
            "atr14_pct": atr_pct,
            "adx14": adx_val,
            "adx_slope": adx_slope,
            "cci20": cci_val,
            "mfi14": mfi_val,
            "macd_hist_pct": macd_h,
            "supertrend_dir": st_val,
            "mkt_green_ratio": mkt_grn,
        }

        # LONG row
        barriers_long = [b for b in [round_bsl, s100h, s20h, pwh, h_prev] if b > today_open * 1.002]
        headroom_long_val = (min(barriers_long) - today_open) if barriers_long else today_open * 0.04
        records.append({
            **base_feats,
            "symbol": sym,
            "trade_date": trade_date,
            "direction": "LONG",
            "entry_px": today_open,
            "mfe_pct": round(mfe_long, 2),
            "mae_pct": round(mae_long, 2),
            "eod_pct": round(eod_long, 2),
            "is_winner": is_winner_long,
            "dist_round_milestone_pct": round((today_open - round_ssl) / today_open * 100.0, 2),
            "dist_s20_pct": round((s20h - today_open) / today_open * 100.0, 2),
            "dist_s100_pct": round((s100h - today_open) / today_open * 100.0, 2),
            "headroom_ratio": round(headroom_long_val / max(0.1, atr14[i - 1]), 2),
            "dir_code": 1.0,
            "win_stats": win_stats,
        })

        # SHORT row
        barriers_short = [b for b in [round_ssl, s100l, s20l, pwl, l_prev] if b < today_open * 0.998]
        headroom_short_val = (today_open - max(barriers_short)) if barriers_short else today_open * 0.04
        records.append({
            **base_feats,
            "symbol": sym,
            "trade_date": trade_date,
            "direction": "SHORT",
            "entry_px": today_open,
            "mfe_pct": round(mfe_short, 2),
            "mae_pct": round(mae_short, 2),
            "eod_pct": round(eod_short, 2),
            "is_winner": is_winner_short,
            "dist_round_milestone_pct": round((round_bsl - today_open) / today_open * 100.0, 2),
            "dist_s20_pct": round((today_open - s20l) / today_open * 100.0, 2),
            "dist_s100_pct": round((today_open - s100l) / today_open * 100.0, 2),
            "headroom_ratio": round(headroom_short_val / max(0.1, atr14[i - 1]), 2),
            "dir_code": -1.0,
            "win_stats": win_stats,
        })

    return records


def _diagnose_false_signal(row: pd.Series, actual_move_pct: float) -> str:
    """Identify the primary reason a wrong prediction failed."""
    if abs(actual_move_pct) < 0.45:
        return "SIDEWAYS_CHOP"
    if float(row.get("rvol_prev", 1.0)) < 0.95:
        return "LOW_VOLUME_TRAP"
    if abs(float(row.get("gap_pct", 0.0))) >= 2.0:
        return "OVEREXTENDED_GAP_EXHAUSTION"
    reg = float(row.get("mkt_green_ratio", 50.0))
    if (row["direction"] == "LONG" and reg < 45.0) or (row["direction"] == "SHORT" and reg > 58.0):
        return "COUNTER_REGIME"
    if row["direction"] == "LONG":
        return "FALSE_BREAKOUT"
    return "FALSE_BREAKDOWN"


def run_multi_window_walk_forward(
    lookback_days: int = 500,
    warmup_days: int = 90,
    retrain_freq: int = 10,
    save_to_db: bool = True,
) -> dict[str, Any]:
    """
    Zero-leakage chronological walk-forward historical learning system across 2 years (~500 sessions).
    At every Day t:
      - Uses ONLY data <= t-1 to predict Day t across [5, 7, 10, 15, 30, 60, 90]-day windows.
      - Matches current structural state against resolved historical pattern memory (<= t-1).
      - Compares prediction vs actual Day t outcome, performs error analysis, updates pattern memory.
      - Compiles comprehensive 15-metric report and saves to data/wf_learning_report.json & SQLite.
    """
    t_start = time.time()
    print("=" * 82)
    print("  MULTI-WINDOW WALK-FORWARD HISTORICAL LEARNING ENGINE (ZERO LEAKAGE)")
    print("=" * 82)

    with db.connect() as conn:
        df_1d = pd.read_sql_query(
            """
            SELECT symbol, ts, open, high, low, close, volume
            FROM candles
            WHERE timeframe = '1D'
            ORDER BY symbol, ts ASC
            """,
            conn,
        )

    if df_1d.empty:
        return {"error": "No 1D candles found in database"}

    df_1d["dt"] = pd.to_datetime(df_1d["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata").dt.date
    all_dates = sorted(df_1d["dt"].unique())
    if lookback_days > 0 and len(all_dates) > lookback_days + 35:
        keep_dates = set(all_dates[-(lookback_days + 35) :])
        df_1d = df_1d[df_1d["dt"].isin(keep_dates)].copy()
        all_dates = sorted(df_1d["dt"].unique())

    # Precompute daily market breadth strictly per date
    df_1d["is_green"] = (df_1d["close"] >= df_1d["open"]).astype(float)
    mkt_breadth = df_1d.groupby("dt")["is_green"].mean().multiply(100.0).round(1).to_dict()

    # Extract causal features per symbol
    all_rows: list[dict[str, Any]] = []
    for sym, grp in df_1d.groupby("symbol"):
        all_rows.extend(extract_symbol_features(grp, mkt_breadth))

    df_feat = pd.DataFrame(all_rows)
    unique_dates = sorted(df_feat["trade_date"].unique())
    if len(unique_dates) <= warmup_days + 5:
        warmup_days = max(30, len(unique_dates) // 3)

    date_to_idx = df_feat.groupby("trade_date").indices
    print(f"Dataset: {len(df_feat):,} candidate rows | {len(unique_dates)} sessions ({unique_dates[0]} -> {unique_dates[-1]})")
    print(f"Warmup: {warmup_days} days | Out-of-Sample Walk-Forward: {len(unique_dates) - warmup_days} days")

    # Strictly causal pattern memory: updated ONLY AFTER day t resolves!
    pattern_memory: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"n": 0, "bull": 0, "bear": 0, "false_brk": 0, "sideways": 0, "moves": [], "win_scores": defaultdict(list)}
    )
    window_perf: dict[int, dict[str, Any]] = {w: {"correct": 0, "total": 0, "errors": []} for w in LOOKBACK_WINDOWS}
    regime_perf: dict[str, dict[str, int]] = defaultdict(lambda: {"correct": 0, "total": 0})
    stock_perf: dict[str, dict[str, Any]] = defaultdict(lambda: {"correct": 0, "total": 0, "moves": []})
    feature_hit_stats: dict[str, dict[str, int]] = defaultdict(lambda: {"correct": 0, "total": 0})
    combo_hit_stats: dict[str, dict[str, int]] = defaultdict(lambda: {"correct": 0, "total": 0})
    conf_buckets: dict[str, dict[str, int]] = defaultdict(lambda: {"correct": 0, "total": 0})

    prediction_records: list[dict[str, Any]] = []
    model: LGBMClassifier | None = None
    last_train_idx = -999
    sample_weights = np.ones(len(df_feat), dtype=np.float32)

    for day_idx in range(warmup_days, len(unique_dates)):
        cur_date = unique_dates[day_idx]
        if (day_idx - warmup_days) % 50 == 0:
            print(f"  Walk-Forward Progress: Day {day_idx - warmup_days + 1}/{len(unique_dates) - warmup_days} ({cur_date})...", flush=True)

        # Retrain strictly on dates <= day_idx - 1 (Zero Lookahead)
        if model is None or (day_idx - last_train_idx >= retrain_freq):
            train_dates = set(unique_dates[:day_idx])
            tr_mask = df_feat["trade_date"].isin(train_dates)
            model = LGBMClassifier(
                n_estimators=90,
                learning_rate=0.04,
                num_leaves=31,
                max_depth=6,
                subsample=0.8,
                colsample_bytree=0.8,
                class_weight="balanced",
                random_state=42,
                verbosity=-1,
                n_jobs=-1,
            )
            model.fit(df_feat.loc[tr_mask, FEATURE_NAMES], df_feat.loc[tr_mask, "is_winner"], sample_weight=sample_weights[tr_mask.to_numpy()])
            last_train_idx = day_idx

        idxs = date_to_idx.get(cur_date, np.array([]))
        if len(idxs) == 0:
            continue

        day_df = df_feat.iloc[idxs].copy()
        probs = model.predict_proba(day_df[FEATURE_NAMES])[:, 1]
        day_df["ml_prob"] = probs
        day_df["orig_idx"] = idxs

        # Market regime strictly from prior day's breadth
        prev_breadth = mkt_breadth.get(unique_dates[day_idx - 1], 50.0)
        mkt_regime = "BULL_FAVORABLE" if prev_breadth >= 55.0 else ("BEAR_PRESSURE" if prev_breadth <= 45.0 else "SIDEWAYS_CHOP")

        # Select top high-conviction Sniper candidates (filtered by Volume, Body, Gap & Regime — zero-leakage)
        qual_mask = (
            (day_df["ml_prob"] >= 0.65)
            & (day_df["rvol_prev"] >= 1.15)
            & (day_df["gap_pct"].abs() <= 2.5)
            & (day_df["prev_body_ratio"] >= 0.45)
        )
        if prev_breadth < 45.0:
            qual_mask = qual_mask & (day_df["direction"] == "SHORT")
        elif prev_breadth > 58.0:
            qual_mask = qual_mask & (day_df["direction"] == "LONG")
        cands = day_df[qual_mask].sort_values("ml_prob", ascending=False).head(4)
        day_new_obs: list[tuple[str, str, float, int]] = []

        for _, row in cands.iterrows():
            cond_sig = build_condition_signature(row.to_dict(), mkt_regime)
            hist_pat = pattern_memory.get(cond_sig)

            # Combine ML probability with empirical historical pattern match (strictly from <= day_idx - 1)
            ml_conf = float(row["ml_prob"]) * 100.0
            if hist_pat and hist_pat["n"] >= 5:
                dir_rate = (hist_pat["bull"] if row["direction"] == "LONG" else hist_pat["bear"]) / hist_pat["n"] * 100.0
                conf = round(0.60 * ml_conf + 0.40 * dir_rate, 1)
                exp_move = round(float(np.mean(hist_pat["moves"])), 2) if hist_pat["moves"] else 1.5
                sim_summary = {
                    "signature": cond_sig,
                    "matches": hist_pat["n"],
                    "bullish_pct": round(hist_pat["bull"] / hist_pat["n"] * 100.0, 1),
                    "bearish_pct": round(hist_pat["bear"] / hist_pat["n"] * 100.0, 1),
                    "false_breakout_pct": round(hist_pat["false_brk"] / hist_pat["n"] * 100.0, 1),
                    "sideways_pct": round(hist_pat["sideways"] / hist_pat["n"] * 100.0, 1),
                }
            else:
                conf = round(ml_conf, 1)
                exp_move = round(float(row.get("atr14_pct", 1.5)), 2)
                sim_summary = {"signature": cond_sig, "matches": 0}

            # Choose best historical lookback window empirically so far (strictly from window_perf <= t-1)
            best_w = max(
                LOOKBACK_WINDOWS,
                key=lambda w: (window_perf[w]["correct"] / window_perf[w]["total"]) if window_perf[w]["total"] >= 10 else (0.5 if w == 30 else 0.0),
            )
            win_start_date = unique_dates[max(0, day_idx - best_w)].isoformat()
            win_end_date = unique_dates[day_idx - 1].isoformat()

            pred_dir = "Bullish" if row["direction"] == "LONG" else "Bearish"
            pred_move_signed = exp_move if row["direction"] == "LONG" else -abs(exp_move)

            # Observe ACTUAL Day cur_date outcome (strictly AFTER prediction is fixed!)
            actual_eod = float(row["eod_pct"])  # directional return relative to entry
            actual_raw_move = actual_eod if row["direction"] == "LONG" else -actual_eod
            actual_dir = "Bullish" if actual_raw_move > 0.25 else ("Bearish" if actual_raw_move < -0.25 else "Sideways")
            is_dir_correct = 1 if (pred_dir == actual_dir or actual_eod >= 0.40) else 0
            mag_error = round(abs(abs(actual_raw_move) - abs(pred_move_signed)), 2)
            false_reason = "" if is_dir_correct else _diagnose_false_signal(row, actual_raw_move)

            # Self-correction sample weight update
            if not is_dir_correct:
                sample_weights[int(row["orig_idx"])] += 1.5

            # Identify active key signals
            key_sigs = []
            if float(row.get("rvol_prev", 1.0)) >= 1.3:
                key_sigs.append("VOL_SURGE")
            if float(row.get("adx_slope", 0.0)) > 0.5:
                key_sigs.append("ADX_RISING")
            if float(row.get("supertrend_dir", 0.0)) == (1.0 if row["direction"] == "LONG" else -1.0):
                key_sigs.append("SUPERTREND_ALIGNED")
            if abs(float(row.get("dist_pdh_pct", 9.0))) <= 0.8 or abs(float(row.get("dist_pwh_pct", 9.0))) <= 0.8:
                key_sigs.append("NEAR_KEY_SR")
            if float(row.get("ema_alignment", 0.0)) == (1.0 if row["direction"] == "LONG" else -1.0):
                key_sigs.append("EMA_ALIGNED")
            if not key_sigs:
                key_sigs.append("BASELINE_ML")

            # Track metrics across all 7 windows
            w_stats = row["win_stats"]
            for w in LOOKBACK_WINDOWS:
                w_ret = w_stats[w]["ret"]
                w_agrees = (w_ret > 0 and row["direction"] == "LONG") or (w_ret < 0 and row["direction"] == "SHORT")
                if w_agrees:
                    window_perf[w]["total"] += 1
                    if is_dir_correct:
                        window_perf[w]["correct"] += 1
                    window_perf[w]["errors"].append(mag_error)

            regime_perf[mkt_regime]["total"] += 1
            regime_perf[mkt_regime]["correct"] += is_dir_correct

            sym_s = str(row["symbol"])
            stock_perf[sym_s]["total"] += 1
            stock_perf[sym_s]["correct"] += is_dir_correct
            stock_perf[sym_s]["moves"].append(actual_eod)

            for ks in key_sigs:
                feature_hit_stats[ks]["total"] += 1
                feature_hit_stats[ks]["correct"] += is_dir_correct
            if len(key_sigs) >= 2:
                combo_key = " + ".join(sorted(key_sigs[:3]))
                combo_hit_stats[combo_key]["total"] += 1
                combo_hit_stats[combo_key]["correct"] += is_dir_correct

            c_bkt = "80%+" if conf >= 80 else ("70-80%" if conf >= 70 else ("60-70%" if conf >= 60 else "50-60%"))
            conf_buckets[c_bkt]["total"] += 1
            conf_buckets[c_bkt]["correct"] += is_dir_correct

            prediction_records.append({
                "symbol": sym_s,
                "pred_date": cur_date.isoformat(),
                "lookback_window": best_w,
                "data_range": f"{win_start_date} -> {win_end_date}",
                "pred_dir": pred_dir,
                "pred_move_pct": pred_move_signed,
                "confidence": conf,
                "key_signals": key_sigs,
                "market_regime": mkt_regime,
                "similar_patterns": sim_summary,
                "actual_dir": actual_dir,
                "actual_move_pct": round(actual_raw_move, 2),
                "is_correct": is_dir_correct,
                "mag_error": mag_error,
                "false_signal_reason": false_reason,
                "important_features": key_sigs,
            })

            # Queue observation for pattern memory update AFTER today's bar resolves
            day_new_obs.append((cond_sig, actual_dir, actual_raw_move, is_dir_correct))

        # Update causal pattern memory at EOD
        for sig, act_d, act_m, ok in day_new_obs:
            pm = pattern_memory[sig]
            pm["n"] += 1
            if act_d == "Bullish":
                pm["bull"] += 1
            elif act_d == "Bearish":
                pm["bear"] += 1
            else:
                pm["sideways"] += 1
            if not ok:
                pm["false_brk"] += 1
            pm["moves"].append(act_m)

    # Compile Final 15-Metric Report
    tot_p = len(prediction_records)
    correct_p = sum(r["is_correct"] for r in prediction_records)
    up_preds = [r for r in prediction_records if r["pred_dir"] == "Bullish"]
    dn_preds = [r for r in prediction_records if r["pred_dir"] == "Bearish"]
    false_brk_up = sum(1 for r in up_preds if not r["is_correct"])
    false_brk_dn = sum(1 for r in dn_preds if not r["is_correct"])

    report = {
        "generated_at": datetime.datetime.now().isoformat(),
        "duration_sec": round(time.time() - t_start, 2),
        "date_range": f"{unique_dates[warmup_days]} -> {unique_dates[-1]}",
        "total_predictions": tot_p,
        "overall_accuracy_pct": round(correct_p / max(1, tot_p) * 100.0, 2),
        "direction_accuracy_pct": round(correct_p / max(1, tot_p) * 100.0, 2),
        "up_prediction_accuracy_pct": round(sum(r["is_correct"] for r in up_preds) / max(1, len(up_preds)) * 100.0, 2),
        "down_prediction_accuracy_pct": round(sum(r["is_correct"] for r in dn_preds) / max(1, len(dn_preds)) * 100.0, 2),
        "false_breakout_rate_pct": round(false_brk_up / max(1, len(up_preds)) * 100.0, 2),
        "false_breakdown_rate_pct": round(false_brk_dn / max(1, len(dn_preds)) * 100.0, 2),
        "avg_magnitude_error_pct": round(float(np.mean([r["mag_error"] for r in prediction_records])) if tot_p else 0.0, 2),
        "confidence_calibration": {
            k: {"total": v["total"], "accuracy_pct": round(v["correct"] / max(1, v["total"]) * 100.0, 2)}
            for k, v in sorted(conf_buckets.items())
        },
        "best_performing_features": sorted(
            [{"feature": k, "total": v["total"], "accuracy_pct": round(v["correct"] / max(1, v["total"]) * 100.0, 2)} for k, v in feature_hit_stats.items() if v["total"] >= 10],
            key=lambda x: -x["accuracy_pct"],
        ),
        "worst_performing_features": sorted(
            [{"feature": k, "total": v["total"], "accuracy_pct": round(v["correct"] / max(1, v["total"]) * 100.0, 2)} for k, v in feature_hit_stats.items() if v["total"] >= 10],
            key=lambda x: x["accuracy_pct"],
        ),
        "best_feature_combinations": sorted(
            [{"combo": k, "total": v["total"], "accuracy_pct": round(v["correct"] / max(1, v["total"]) * 100.0, 2)} for k, v in combo_hit_stats.items() if v["total"] >= 10],
            key=lambda x: -x["accuracy_pct"],
        )[:10],
        "lookback_window_performance": {
            str(w): {
                "total": v["total"],
                "accuracy_pct": round(v["correct"] / max(1, v["total"]) * 100.0, 2),
                "avg_error_pct": round(float(np.mean(v["errors"])) if v["errors"] else 0.0, 2),
            }
            for w, v in window_perf.items()
        },
        "best_lookback_window": max(
            LOOKBACK_WINDOWS,
            key=lambda w: (window_perf[w]["correct"] / window_perf[w]["total"]) if window_perf[w]["total"] >= 10 else 0.0,
        ),
        "market_regime_performance": {
            k: {"total": v["total"], "accuracy_pct": round(v["correct"] / max(1, v["total"]) * 100.0, 2)}
            for k, v in regime_perf.items()
        },
        "top_stocks": sorted(
            [{"symbol": k, "total": v["total"], "accuracy_pct": round(v["correct"] / max(1, v["total"]) * 100.0, 2), "avg_move_pct": round(float(np.mean(v["moves"])), 2)} for k, v in stock_perf.items() if v["total"] >= 5],
            key=lambda x: -x["accuracy_pct"],
        )[:15],
        "recent_predictions": prediction_records[-20:],
    }

    WF_REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(WF_REPORT_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)

    if save_to_db:
        db.save_wf_predictions(prediction_records[-3000:])
        pat_rows = [
            {
                "condition_signature": sig,
                "sample_count": pm["n"],
                "bullish_pct": round(pm["bull"] / max(1, pm["n"]) * 100.0, 1),
                "bearish_pct": round(pm["bear"] / max(1, pm["n"]) * 100.0, 1),
                "false_breakout_pct": round(pm["false_brk"] / max(1, pm["n"]) * 100.0, 1),
                "sideways_pct": round(pm["sideways"] / max(1, pm["n"]) * 100.0, 1),
                "avg_move_pct": round(float(np.mean(pm["moves"])) if pm["moves"] else 0.0, 2),
                "best_window": report["best_lookback_window"],
            }
            for sig, pm in pattern_memory.items()
            if pm["n"] >= 3
        ]
        db.save_wf_pattern_memory(pat_rows)

    print(f"Walk-Forward Completed in {report['duration_sec']}s | Predictions: {tot_p} | Overall Accuracy: {report['overall_accuracy_pct']}% | Best Window: {report['best_lookback_window']}D")
    return report


def query_live_pattern_match(
    dist_res_pct: float,
    dist_sup_pct: float,
    rvol: float,
    adx_slope: float,
    supertrend_bull: bool,
    market_regime: str,
) -> dict[str, Any] | None:
    """Query learned historical conditional pattern memory for live market setups."""
    loc_tag = "NEAR_RES" if dist_res_pct <= 0.8 else ("NEAR_SUP" if dist_sup_pct <= 0.8 else "MID_RANGE")
    vol_tag = "VOL_SURGE" if rvol >= 1.35 else ("VOL_DRY" if rvol < 0.8 else "VOL_NORM")
    adx_tag = "ADX_UP" if adx_slope > 0.5 else "ADX_FLAT"
    st_tag = "ST_BULL" if supertrend_bull else "ST_BEAR"
    sig = f"{loc_tag}|{vol_tag}|{adx_tag}|{st_tag}|{market_regime}"
    return db.get_wf_pattern_memory(sig)


def get_wf_learning_report() -> dict[str, Any]:
    if WF_REPORT_PATH.exists():
        try:
            with open(WF_REPORT_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"status": "not_run_yet"}


if __name__ == "__main__":
    run_multi_window_walk_forward(lookback_days=1050, warmup_days=120, retrain_freq=10)
