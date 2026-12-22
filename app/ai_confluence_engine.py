from __future__ import annotations

import datetime
import json
import math
import os
import sys
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import joblib
import numpy as np
import pandas as pd
from lightgbm import LGBMClassifier
from sklearn.metrics import roc_auc_score, accuracy_score, precision_score
from sklearn.model_selection import TimeSeriesSplit

from app.database import db
from app.playbook_engine import is_valid_fno_symbol
from app.location_context_engine import classify_daily_closing_state
from app.intraday_behavior_engine import analyze_5m_morning_behavior
from app.futures_oi_engine import analyze_futures_oi_at_bar

MODEL_PATH = Path(__file__).resolve().parent.parent / "data" / "confluence_model.joblib"

# Feature Column Names
FEATURE_NAMES = [
    # 1. Price Action & Geometry
    "body_pct",
    "upper_wick_pct",
    "lower_wick_pct",
    "range_atr_ratio",
    "open_drive_ratio",
    "gap_pct",
    "is_deep_gap",
    # 2. HTF Liquidity & Barriers
    "dist_pdh_pct",
    "dist_pdl_pct",
    "dist_pwh_pct",
    "dist_pwl_pct",
    "dist_s20_pct",
    "dist_s100_pct",
    "dist_nearest_barrier_pct",
    "headroom_ratio",
    # 3. Option Chain OI
    "dist_max_ce_pct",
    "dist_max_pe_pct",
    "is_near_call_wall",
    "is_near_put_wall",
    "dist_round_milestone_pct",
    "is_oi_wall_spring",
    # 4. Technical Indicators
    "vwap_dist_pct",
    "vwap_slope_pct",
    "ema9_dist_pct",
    "ema21_dist_pct",
    "ema50_dist_pct",
    "ema_alignment",
    "rsi14",
    "rsi_slope",
    "atr14_pct",
    # 5. Volume & Delta
    "rvol_10",
    "rvol_20",
    "vol_spike_ratio",
    "vol_spike_prev_ratio",
    # 6. Pattern & Breadth
    "pattern_code",
    "mkt_breadth_abv_vwap",
    "mkt_breadth_green_open",
    "dir_code",  # 1 for LONG, -1 for SHORT
    # 7. Dual-Location Closing State
    "t1_state_code",
    "is_at_gate",
    "is_air_pocket",
    "is_follow_through",
    # 8. 5-Minute Behavioral Archetypes
    "archetype_open_drive",
    "archetype_spring_absorption",
    "archetype_vwap_hold",
    "archetype_breakout_shelf",
    "morning_rvol",
    # 9. Futures Open Interest & 4-Quadrant Institutional Buildup
    "bar_delta_oi_pct",
    "session_delta_oi_pct",
    "is_long_buildup",
    "is_short_covering",
    "is_short_buildup",
    "is_long_unwinding",
    "institutional_conviction",
    "oi_confirmed",
    # 10. Early-Stage One-Way & Trap Guards
    "bar0_bar1_concurrence",
    "is_falling_knife_ssl",
    "is_early_one_way_profile",
    # 11. Camarilla Breakout & S&R/OI Confluence
    "cam_r4_dist_pct",
    "cam_s4_dist_pct",
    "cam_r4_confluent",
    "cam_s4_confluent",
    "is_fresh_cam_cross",
    "cam_fresh_headroom_ok",
    # 12. 5-Minute Trend Strength & Money Flow (ADX, Supertrend, MFI, MACD)
    "adx14",
    "adx_slope",
    "supertrend_dir",
    "mfi14",
    "macd_hist_pct",
]

PATTERN_MAP = {
    "Institutional Rejection": 1,
    "Bullish Rejection Wick": 2,
    "Bearish Rejection Wick": 3,
    "Bullish Engulfing": 4,
    "Bearish Engulfing": 5,
    "Bullish Displacement": 6,
    "Bearish Displacement": 7,
    "Shooting Star": 8,
    "Hammer": 9,
}


def _encode_pattern(pat_str: str) -> int:
    for k, v in PATTERN_MAP.items():
        if k in pat_str:
            return v
    return 0


def extract_360_features(
    df5: pd.DataFrame,
    bar_idx: int,
    levels: dict[str, Any],
    direction: str,
    market_breadth: dict[str, Any] | None = None,
) -> dict[str, float]:
    """
    Extract multi-dimensional 360-degree feature vector at entry bar_idx.
    Takes into account Price Action, HTF Swings, Option Barriers, Indicators, Volume, and Market Breadth.
    """
    bar = df5.iloc[bar_idx]
    prev_bar = df5.iloc[bar_idx - 1] if bar_idx > 0 else bar
    c = float(bar["close"])
    o = float(bar["open"])
    h = float(bar["high"])
    l = float(bar["low"])
    rng = max(0.05, h - l)

    # 1. Price Action Geometry
    body = abs(c - o)
    body_pct = round(body / rng, 4)
    upper_wick = h - max(o, c)
    lower_wick = min(o, c) - l
    upper_wick_pct = round(upper_wick / rng, 4)
    lower_wick_pct = round(lower_wick / rng, 4)

    # 14-bar ATR approximation
    recent_ranges = (df5["high"].iloc[max(0, bar_idx - 14) : bar_idx + 1] - df5["low"].iloc[max(0, bar_idx - 14) : bar_idx + 1])
    atr14 = max(0.1, float(recent_ranges.mean()))
    range_atr_ratio = round(rng / atr14, 3)

    is_long = (direction == "LONG")
    dir_code = 1.0 if is_long else -1.0
    open_drive_ratio = round((o - l) / rng if is_long else (h - o) / rng, 4)

    # Gap from T-1 Close (approximated by day open vs first bar or levels)
    day_open = float(df5.iloc[0]["open"])
    pdl = float(levels.get("daily_ssl") or day_open)
    pdh = float(levels.get("daily_bsl") or day_open)
    pwh = float(levels.get("weekly_bsl") or pdh)
    pwl = float(levels.get("weekly_ssl") or pdl)
    s20h = float(levels.get("swing_bsl_20d") or pwh)
    s20l = float(levels.get("swing_ssl_20d") or pwl)
    s100h = float(levels.get("swing_bsl_100d") or s20h)
    s100l = float(levels.get("swing_ssl_100d") or s20l)
    max_ce = float(levels.get("max_call_oi") or 0.0)
    max_pe = float(levels.get("max_put_oi") or 0.0)

    gap_pct = round((day_open - pdl) / pdl * 100, 2) if day_open < pdl else round((day_open - pdh) / pdh * 100, 2)
    is_deep_gap = 1.0 if abs(gap_pct) >= 0.8 else 0.0

    # 2. HTF Liquidity & Barriers
    dist_pdh_pct = round((pdh - c) / c * 100, 2)
    dist_pdl_pct = round((c - pdl) / c * 100, 2)
    dist_pwh_pct = round((pwh - c) / c * 100, 2)
    dist_pwl_pct = round((c - pwl) / c * 100, 2)
    dist_s20_pct = round((s20h - c) / c * 100, 2) if is_long else round((c - s20l) / c * 100, 2)
    dist_s100_pct = round((s100h - c) / c * 100, 2) if is_long else round((c - s100l) / c * 100, 2)

    # Nearest Barrier Distance & Headroom
    if is_long:
        barriers = [b for b in [max_ce, s100h, s20h, pwh, pdh] if b and b > c * 1.001]
        nearest_b = min(barriers) if barriers else c * 1.03
        dist_nearest_barrier_pct = round((nearest_b - c) / c * 100, 2)
        sl_approx = max(0.5, rng * 1.2)
        headroom_ratio = round((nearest_b - c) / sl_approx, 2)
    else:
        barriers = [b for b in [max_pe, s100l, s20l, pwl, pdl] if b and b < c * 0.999]
        nearest_b = max(barriers) if barriers else c * 0.97
        dist_nearest_barrier_pct = round((c - nearest_b) / c * 100, 2)
        sl_approx = max(0.5, rng * 1.2)
        headroom_ratio = round((c - nearest_b) / sl_approx, 2)

    # 3. Option Chain Barriers & Milestone Strikes
    round_ssl = float(levels.get("round_ssl") or 0.0)
    round_bsl = float(levels.get("round_bsl") or 0.0)
    dist_max_ce_pct = round((max_ce - c) / c * 100, 2) if max_ce > 0 else 99.0
    dist_max_pe_pct = round((c - max_pe) / c * 100, 2) if max_pe > 0 else 99.0
    is_near_call_wall = 1.0 if 0 < dist_max_ce_pct <= 0.6 else 0.0
    is_near_put_wall = 1.0 if 0 < dist_max_pe_pct <= 0.6 else 0.0

    if is_long:
        dist_round_milestone_pct = round((c - round_ssl) / c * 100, 2) if round_ssl > 0 else 99.0
    else:
        dist_round_milestone_pct = round((round_bsl - c) / c * 100, 2) if round_bsl > 0 else 99.0

    # 4. Technical Indicators (VWAP, EMA, RSI)
    vwap = float(bar.get("vwap", c))
    vwap_dist_pct = round((c - vwap) / vwap * 100, 2)
    prev_vwap = float(df5["vwap"].iloc[max(0, bar_idx - 3)]) if "vwap" in df5.columns else vwap
    vwap_slope_pct = round((vwap - prev_vwap) / vwap * 100, 3)

    # EMAs calculated up to bar_idx
    close_series = df5["close"].iloc[: bar_idx + 1].astype(float)
    ema9 = float(close_series.ewm(span=9, adjust=False).mean().iloc[-1])
    ema21 = float(close_series.ewm(span=21, adjust=False).mean().iloc[-1])
    ema50 = float(close_series.ewm(span=50, adjust=False).mean().iloc[-1]) if len(close_series) >= 20 else ema21
    ema9_dist_pct = round((c - ema9) / ema9 * 100, 2)
    ema21_dist_pct = round((c - ema21) / ema21 * 100, 2)
    ema50_dist_pct = round((c - ema50) / ema50 * 100, 2)
    ema_alignment = 1.0 if (ema9 > ema21 > ema50) else (-1.0 if (ema9 < ema21 < ema50) else 0.0)

    # RSI (14)
    if len(close_series) >= 15:
        delta = close_series.diff()
        gain = delta.clip(lower=0.0).ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]
        loss = (-delta.clip(upper=0.0)).ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]
        rs = gain / max(1e-4, loss)
        rsi14 = round(100.0 - (100.0 / (1.0 + rs)), 1)
        prev_rsi = 50.0
        if len(close_series) >= 18:
            gain_p = delta.iloc[:-3].clip(lower=0.0).ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]
            loss_p = (-delta.iloc[:-3].clip(upper=0.0)).ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]
            rs_p = gain_p / max(1e-4, loss_p)
            prev_rsi = round(100.0 - (100.0 / (1.0 + rs_p)), 1)
        rsi_slope = round(rsi14 - prev_rsi, 1)
    else:
        rsi14 = 50.0
        rsi_slope = 0.0

    atr14_pct = round(atr14 / c * 100, 2)

    # 4b. 5-Minute ADX(14), Supertrend(10,3), MFI(14), MACD_Hist (Strictly Causal up to bar_idx)
    sub_h = df5["high"].iloc[: bar_idx + 1].astype(float)
    sub_l = df5["low"].iloc[: bar_idx + 1].astype(float)
    sub_v = df5["volume"].iloc[: bar_idx + 1].astype(float)
    if len(close_series) >= 5:
        pc_s = close_series.shift(1).fillna(close_series.iloc[0])
        tr_s = pd.concat([sub_h - sub_l, (sub_h - pc_s).abs(), (sub_l - pc_s).abs()], axis=1).max(axis=1)
        atr_s = tr_s.ewm(alpha=1 / 14, adjust=False).mean().replace(0.0, 0.01)
        up_m = sub_h.diff()
        dn_m = -sub_l.diff()
        pdm = pd.Series(np.where((up_m > dn_m) & (up_m > 0), up_m, 0.0), index=close_series.index)
        mdm = pd.Series(np.where((dn_m > up_m) & (dn_m > 0), dn_m, 0.0), index=close_series.index)
        pdi = 100.0 * pdm.ewm(alpha=1 / 14, adjust=False).mean() / atr_s
        mdi = 100.0 * mdm.ewm(alpha=1 / 14, adjust=False).mean() / atr_s
        dx_s = (100.0 * (pdi - mdi).abs() / (pdi + mdi).replace(0.0, np.nan)).fillna(0.0)
        adx_s = dx_s.ewm(alpha=1 / 14, adjust=False).mean().fillna(0.0)
        adx14 = round(float(adx_s.iloc[-1]), 1)
        adx_prev = round(float(adx_s.iloc[-4]), 1) if len(adx_s) >= 4 else adx14
        adx_slope = round(adx14 - adx_prev, 1)

        tp_s = (sub_h + sub_l + close_series) / 3.0
        rmf = tp_s * sub_v
        tpd = tp_s.diff()
        pmf = pd.Series(np.where(tpd > 0, rmf, 0.0), index=close_series.index).rolling(14, min_periods=2).sum()
        nmf = pd.Series(np.where(tpd < 0, rmf, 0.0), index=close_series.index).rolling(14, min_periods=2).sum().replace(0.0, np.nan)
        mfi14 = round(float((100.0 - (100.0 / (1.0 + (pmf / nmf)))).fillna(50.0).iloc[-1]), 1)

        macd_l = close_series.ewm(span=12, adjust=False).mean() - close_series.ewm(span=26, adjust=False).mean()
        macd_h = macd_l - macd_l.ewm(span=9, adjust=False).mean()
        macd_hist_pct = round(float(macd_h.iloc[-1]) / max(0.01, c) * 100.0, 3)

        hl2_s = (sub_h + sub_l) / 2.0
        atr10_s = tr_s.ewm(alpha=1 / 10, adjust=False).mean().bfill()
        supertrend_dir = 1.0 if c >= float((hl2_s - 3.0 * atr10_s).iloc[-1]) else -1.0
    else:
        adx14, adx_slope, mfi14, macd_hist_pct = 20.0, 0.0, 50.0, 0.0
        supertrend_dir = 1.0 if c >= o else -1.0

    # 5. Volume & Delta
    vol = float(bar["volume"])
    vol_sub = df5["volume"].iloc[: bar_idx + 1]
    vol_med10 = float(vol_sub.rolling(10, min_periods=1).median().iloc[-1])
    vol_med20 = float(vol_sub.rolling(20, min_periods=1).median().iloc[-1])
    rvol_10 = round(vol / max(1.0, vol_med10), 2)
    rvol_20 = round(vol / max(1.0, vol_med20), 2)
    vol_mean10 = float(vol_sub.rolling(10, min_periods=1).mean().iloc[-1])
    vol_spike_ratio = round(vol / max(1.0, vol_mean10), 2)

    prev_vol = float(prev_bar["volume"]) if prev_bar is not None else 1.0
    vol_spike_prev_ratio = round(vol / max(1.0, prev_vol), 2)

    if is_long:
        is_oi_wall_spring = 1.0 if (
            (dist_round_milestone_pct <= 0.35 or dist_max_pe_pct <= 0.35)
            and c > o
            and (vol_spike_prev_ratio >= 1.5 or rvol_10 >= 1.25)
        ) else 0.0
    else:
        is_oi_wall_spring = 1.0 if (
            (dist_round_milestone_pct <= 0.35 or dist_max_ce_pct <= 0.35)
            and c < o
            and (vol_spike_prev_ratio >= 1.5 or rvol_10 >= 1.25)
        ) else 0.0

    # 6. Pattern & Breadth
    from app.liquidity_engine import identify_candle_pattern
    pat_str = identify_candle_pattern(bar, prev_bar)
    pattern_code = float(_encode_pattern(pat_str))

    # Market Breadth
    mb = market_breadth or {}
    mkt_breadth_abv_vwap = float(mb.get("abv_vwap_pct", 50.0))
    mkt_breadth_green_open = float(mb.get("green_open_pct", 50.0))

    # 7. Dual-Location Closing State
    loc_info = classify_daily_closing_state(
        prev_close=c,
        prev_high=pdh,
        prev_low=pdl,
        prev_open=c,
        prev_volume=float(bar.get("volume", 1000)),
        vol_avg20=float(df5["volume"].median() * 20) if "volume" in df5.columns and len(df5) > 0 else 10000.0,
        atr14=atr14,
        levels=levels,
        direction=direction
    )
    t1_state_code = float(loc_info["state_code"])
    is_at_gate = 1.0 if loc_info["is_at_gate"] else 0.0
    is_air_pocket = 1.0 if loc_info["is_air_pocket"] else 0.0
    is_follow_through = 1.0 if loc_info["is_follow_through"] else 0.0

    # 8. 5-Minute Morning Behavioral Archetypes
    morning_slice = df5.iloc[:min(14, bar_idx + 1)]
    m5_info = analyze_5m_morning_behavior(morning_slice, levels, direction=direction)
    archetype_open_drive = float(m5_info["archetype_open_drive"])
    archetype_spring_absorption = float(m5_info["archetype_spring_absorption"])
    archetype_vwap_hold = float(m5_info["archetype_vwap_hold"])
    archetype_breakout_shelf = float(m5_info["archetype_breakout_shelf"])
    morning_rvol = float(m5_info["morning_rvol"])

    # 9. Futures Open Interest & 4-Quadrant Institutional Buildup
    oi_info = analyze_futures_oi_at_bar(df5, bar_idx, direction=direction)
    bar_delta_oi_pct = float(oi_info.get("bar_delta_oi_pct", 0.0))
    session_delta_oi_pct = float(oi_info.get("session_delta_oi_pct", 0.0))
    bar_buildup = oi_info.get("bar_buildup", "NEUTRAL")
    institutional_conviction = float(oi_info.get("institutional_conviction", 0.0))
    is_long_buildup = 1.0 if bar_buildup == "LONG_BUILDUP" else 0.0
    is_short_covering = 1.0 if bar_buildup == "SHORT_COVERING" else 0.0
    is_short_buildup = 1.0 if bar_buildup == "SHORT_BUILDUP" else 0.0
    is_long_unwinding = 1.0 if bar_buildup == "LONG_UNWINDING" else 0.0
    oi_confirmed = 1.0 if oi_info.get("oi_confirmation", True) else 0.0
    oi_bonus = int(oi_info.get("oi_confluence_bonus", 0))

    # 10. Bar 0 & Bar 1 Concurrence & Dead-Cat Bounce Guard
    bar0_bar1_concurrence = 0.0
    if bar_idx == 1 and len(df5) >= 2:
        b0 = df5.iloc[0]
        b1 = df5.iloc[1]
        b0_rng = max(0.01, float(b0["high"]) - float(b0["low"]))
        b0_body = abs(float(b0["close"]) - float(b0["open"]))
        b0_body_ratio = b0_body / b0_rng
        b0_is_green = float(b0["close"]) >= float(b0["open"])
        b1_is_green = float(b1["close"]) >= float(b1["open"])

        if is_long:
            if b0_is_green and b1_is_green and float(b1["close"]) > float(b0["high"]):
                bar0_bar1_concurrence = 1.0   # Pure continuation impulse (e.g. ITC)
            elif not b0_is_green and b0_body_ratio >= 0.50:
                bar0_bar1_concurrence = -1.0  # Dead-cat bounce after heavy red dump (e.g. ADANIENT)
            elif b0_is_green and b1_is_green:
                bar0_bar1_concurrence = 0.5
        else:  # SHORT
            if (not b0_is_green) and (not b1_is_green) and float(b1["close"]) < float(b0["low"]):
                bar0_bar1_concurrence = 1.0   # Pure breakdown impulse (e.g. PERSISTENT)
            elif b0_is_green and b0_body_ratio >= 0.50:
                bar0_bar1_concurrence = -1.0  # False breakdown after heavy green bar
            elif (not b0_is_green) and (not b1_is_green):
                bar0_bar1_concurrence = 0.5
    elif bar_idx > 1:
        prev_is_agree = (float(prev_bar["close"]) > float(prev_bar["open"])) if is_long else (float(prev_bar["close"]) < float(prev_bar["open"]))
        curr_is_agree = (float(bar["close"]) > float(bar["open"])) if is_long else (float(bar["close"]) < float(bar["open"]))
        bar0_bar1_concurrence = 1.0 if (prev_is_agree and curr_is_agree) else 0.0

    # 11. Falling Knife SSL Support Sweep Trap Guard
    is_falling_knife_ssl = 0.0
    if is_long and pdl > 0 and float(bar["low"]) <= pdl:
        mkt_green = float(mkt_breadth_green_open)
        # In weak/mixed breadth without aggressive institutional futures buying, buying support is a falling knife
        if mkt_green < 55.0 and session_delta_oi_pct < 0.50 and bar_delta_oi_pct < 0.25:
            is_falling_knife_ssl = 1.0

    # 12. Early-Stage One-Way Runner Profile (09:20 to 09:45 IST, bars 1 to 6)
    is_early_one_way_profile = 0.0
    if 1 <= bar_idx <= 6:
        is_dir_candle = (float(bar["close"]) > float(bar["open"])) if is_long else (float(bar["close"]) < float(bar["open"]))
        if is_dir_candle and body_pct >= 0.65 and rvol_10 >= 1.8:
            if (is_long and float(bar["close"]) > vwap) or ((not is_long) and float(bar["close"]) < vwap):
                is_early_one_way_profile = 1.0

    # 13. Institutional Camarilla R4/S4 & Confluence Features
    cam_r4 = float(levels.get("camarilla_r4") or 0.0)
    cam_s4 = float(levels.get("camarilla_s4") or 0.0)
    cam_r4_conf = 1.0 if levels.get("is_r4_confluent") else 0.0
    cam_s4_conf = 1.0 if levels.get("is_s4_confluent") else 0.0

    cam_r4_dist_pct = round((cam_r4 - c) / c * 100, 2) if cam_r4 > 0 else 99.0
    cam_s4_dist_pct = round((c - cam_s4) / c * 100, 2) if cam_s4 > 0 else 99.0

    # Fresh VWAP Crossover detection on bar close:
    curr_vwap = float(bar.get("vwap", c))
    prev_vwap = float(df5["vwap"].iloc[max(0, bar_idx - 1)]) if ("vwap" in df5.columns and bar_idx > 0) else curr_vwap

    is_fresh_cam_cross = 0.0
    if is_long and cam_r4 > 0 and cam_r4_conf:
        if prev_vwap <= cam_r4 and curr_vwap > cam_r4 and c >= cam_r4:
            is_fresh_cam_cross = 1.0
    elif (not is_long) and cam_s4 > 0 and cam_s4_conf:
        if prev_vwap >= cam_s4 and curr_vwap < cam_s4 and c <= cam_s4:
            is_fresh_cam_cross = 1.0

    # Fresh Headroom Check: not already overstretched
    sub_df = df5.iloc[: bar_idx + 1]
    day_low_so_far = float(sub_df["low"].min())
    day_high_so_far = float(sub_df["high"].max())
    if is_long:
        cam_fresh_headroom_ok = 1.0 if (c - day_low_so_far) <= max(1.5 * atr14, c * 0.035) else 0.0
    else:
        cam_fresh_headroom_ok = 1.0 if (day_high_so_far - c) <= max(1.5 * atr14, c * 0.035) else 0.0

    return {
        "body_pct": body_pct,
        "upper_wick_pct": upper_wick_pct,
        "lower_wick_pct": lower_wick_pct,
        "range_atr_ratio": range_atr_ratio,
        "open_drive_ratio": open_drive_ratio,
        "gap_pct": gap_pct,
        "is_deep_gap": is_deep_gap,
        "dist_pdh_pct": dist_pdh_pct,
        "dist_pdl_pct": dist_pdl_pct,
        "dist_pwh_pct": dist_pwh_pct,
        "dist_pwl_pct": dist_pwl_pct,
        "dist_s20_pct": dist_s20_pct,
        "dist_s100_pct": dist_s100_pct,
        "dist_nearest_barrier_pct": dist_nearest_barrier_pct,
        "headroom_ratio": headroom_ratio,
        "dist_max_ce_pct": dist_max_ce_pct,
        "dist_max_pe_pct": dist_max_pe_pct,
        "is_near_call_wall": is_near_call_wall,
        "is_near_put_wall": is_near_put_wall,
        "dist_round_milestone_pct": dist_round_milestone_pct,
        "is_oi_wall_spring": is_oi_wall_spring,
        "vwap_dist_pct": vwap_dist_pct,
        "vwap_slope_pct": vwap_slope_pct,
        "ema9_dist_pct": ema9_dist_pct,
        "ema21_dist_pct": ema21_dist_pct,
        "ema50_dist_pct": ema50_dist_pct,
        "ema_alignment": ema_alignment,
        "rsi14": rsi14,
        "rsi_slope": rsi_slope,
        "atr14_pct": atr14_pct,
        "rvol_10": rvol_10,
        "rvol_20": rvol_20,
        "vol_spike_ratio": vol_spike_ratio,
        "vol_spike_prev_ratio": vol_spike_prev_ratio,
        "pattern_code": pattern_code,
        "mkt_breadth_abv_vwap": mkt_breadth_abv_vwap,
        "mkt_breadth_green_open": mkt_breadth_green_open,
        "dir_code": dir_code,
        # Dual-Location & 5M Behavioral Archetypes
        "t1_state_code": t1_state_code,
        "is_at_gate": is_at_gate,
        "is_air_pocket": is_air_pocket,
        "is_follow_through": is_follow_through,
        "archetype_open_drive": archetype_open_drive,
        "archetype_spring_absorption": archetype_spring_absorption,
        "archetype_vwap_hold": archetype_vwap_hold,
        "archetype_breakout_shelf": archetype_breakout_shelf,
        "morning_rvol": morning_rvol,
        # Futures Open Interest features
        "bar_delta_oi_pct": bar_delta_oi_pct,
        "session_delta_oi_pct": session_delta_oi_pct,
        "is_long_buildup": is_long_buildup,
        "is_short_covering": is_short_covering,
        "is_short_buildup": is_short_buildup,
        "is_long_unwinding": is_long_unwinding,
        "institutional_conviction": institutional_conviction,
        "oi_confirmed": oi_confirmed,
        "oi_confluence_bonus": oi_bonus,
        # Early-Stage One-Way & Trap Guards
        "bar0_bar1_concurrence": bar0_bar1_concurrence,
        "is_falling_knife_ssl": is_falling_knife_ssl,
        "is_early_one_way_profile": is_early_one_way_profile,
        # Camarilla Breakout & Confluence
        "cam_r4_dist_pct": cam_r4_dist_pct,
        "cam_s4_dist_pct": cam_s4_dist_pct,
        "cam_r4_confluent": cam_r4_conf,
        "cam_s4_confluent": cam_s4_conf,
        "is_fresh_cam_cross": is_fresh_cam_cross,
        "cam_fresh_headroom_ok": cam_fresh_headroom_ok,
        # 5-Minute ADX, Supertrend, MFI, MACD
        "adx14": adx14,
        "adx_slope": adx_slope,
        "supertrend_dir": supertrend_dir,
        "mfi14": mfi14,
        "macd_hist_pct": macd_hist_pct,
        # Rich Metadata for Location, Archetype & Futures OI Badges
        "_meta_t1_state": loc_info.get("state", "UNKNOWN"),
        "_meta_t1_summary": loc_info.get("summary", ""),
        "_meta_headroom_pct": round(float(loc_info.get("headroom_pct", 0.0)), 2),
        "_meta_m5_archetype": m5_info.get("archetype_name", "NORMAL_ROTATION"),
        "_meta_m5_archetype_score": round(float(m5_info.get("archetype_score", 0.0)), 1),
        "_meta_oi_badge": oi_info.get("oi_badge", "⚪ Neutral OI"),
        "_meta_oi_driver": oi_info.get("oi_driver", ""),
        "_meta_bar_buildup": bar_buildup,
    }


def train_confluence_model(db_path: str | None = None, lookback_days: int = 500) -> dict[str, Any]:
    """
    Train LightGBM multi-factor confluence model on recent 2-year historical sessions (~500 days) in trading_setup.db.
    Optimized for high-precision sniper setups and chop filtering.
    """
    print("==================================================")
    print("[AI] TRAINING 360° AI CONFLUENCE MODEL ON F&O DATA")
    print("==================================================")
    tz_ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

    with db.connect() as conn:
        # Fast query for distinct dates: prefer 1D candles (instant lookup), fallback to 5m
        try:
            dates = [
                r[0]
                for r in conn.execute(
                    """
                    SELECT DISTINCT date(datetime(ts, 'unixepoch', '+05:30')) as d 
                    FROM candles WHERE timeframe='1D' 
                    ORDER BY d ASC
                    """
                ).fetchall()
                if r[0]
            ]
        except Exception:
            dates = []
        if not dates or len(dates) < 5:
            dates = [
                r[0]
                for r in conn.execute(
                    """
                    SELECT DISTINCT date(datetime(ts, 'unixepoch', '+05:30')) as d 
                    FROM candles WHERE timeframe='5m' 
                    GROUP BY d HAVING count(*) >= 150
                    ORDER BY d ASC
                    """
                ).fetchall()
                if r[0]
            ]

def _process_single_date_confluence(d_str: str) -> list[dict[str, Any]]:
    """Extract confluence features for a single historical date. Designed for parallel execution."""
    tz_ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    trade_date = datetime.date.fromisoformat(d_str)
    start_dt = datetime.datetime(trade_date.year, trade_date.month, trade_date.day, 9, 15, tzinfo=tz_ist)
    end_dt = datetime.datetime(trade_date.year, trade_date.month, trade_date.day, 15, 30, tzinfo=tz_ist)
    start_epoch = int(start_dt.timestamp())
    end_epoch = int(end_dt.timestamp())

    with db.connect() as conn:
        candles = conn.execute(
            """
            SELECT symbol, ts, open, high, low, close, volume 
            FROM candles 
            WHERE timeframe = '5m' AND ts >= ? AND ts <= ?
            ORDER BY symbol, ts ASC
            """,
            (start_epoch, end_epoch),
        ).fetchall()

    if not candles:
        return []

    df_day = pd.DataFrame([dict(r) for r in candles])
    sym_dfs = {s: g.sort_values("ts").reset_index(drop=True) for s, g in df_day.groupby("symbol") if is_valid_fno_symbol(s)}

    b_map: dict[str, Any] = {"abv_vwap_pct": 50.0, "green_open_pct": 50.0}
    try:
        first_bars = df_day.groupby("symbol").first()
        if len(first_bars) > 10:
            green_pct = (first_bars["close"] >= first_bars["open"]).mean() * 100
            b_map["green_open_pct"] = round(green_pct, 1)
    except Exception:
        pass

    rows: list[dict[str, Any]] = []

    for sym, sym_df in sym_dfs.items():
        if len(sym_df) < 25:
            continue

        cum_vol = sym_df["volume"].cumsum()
        cum_vol_px = (sym_df["volume"] * (sym_df["high"] + sym_df["low"] + sym_df["close"]) / 3.0).cumsum()
        sym_df["vwap"] = (cum_vol_px / cum_vol.replace(0, 1.0)).round(2)

        from app.liquidity_engine import get_htf_liquidity_levels
        levels = get_htf_liquidity_levels(sym, trade_date)
        if not levels:
            continue

        for b_idx in range(1, min(27, len(sym_df) - 10)):
            b = sym_df.iloc[b_idx]
            prev_b = sym_df.iloc[b_idx - 1]
            entry_px = float(b["close"])
            b_rng = max(0.05, float(b["high"]) - float(b["low"]))
            b_body = abs(float(b["close"]) - float(b["open"]))

            is_open_drive_candidate = (b_idx == 1) and (
                (float(b["high"]) - float(b["open"]) <= 0.15 * b_rng and float(b["close"]) < float(b["open"])) or
                (float(b["open"]) - float(b["low"]) <= 0.15 * b_rng and float(b["close"]) > float(b["open"]))
            )
            is_level_interaction = (
                float(b["high"]) >= float(levels.get("daily_bsl", 999999)) or
                float(b["low"]) <= float(levels.get("daily_ssl", 0)) or
                float(b["high"]) >= float(levels.get("weekly_bsl", 999999)) or
                float(b["low"]) <= float(levels.get("weekly_ssl", 0)) or
                (levels.get("max_call_oi") and float(b["high"]) >= float(levels["max_call_oi"]) * 0.998) or
                (levels.get("max_put_oi") and float(b["low"]) <= float(levels["max_put_oi"]) * 1.002) or
                (levels.get("round_bsl") and float(b["high"]) >= float(levels["round_bsl"]) * 0.998) or
                (levels.get("round_ssl") and float(b["low"]) <= float(levels["round_ssl"]) * 1.002) or
                (levels.get("camarilla_r4") and float(b["high"]) >= float(levels["camarilla_r4"]) * 0.998) or
                (levels.get("camarilla_s4") and float(b["low"]) <= float(levels["camarilla_s4"]) * 1.002)
            )
            rvol_here = float(b["volume"]) / max(1.0, float(sym_df["volume"].iloc[:b_idx+1].rolling(10, min_periods=1).median().iloc[-1]))
            prev_v = float(prev_b["volume"]) if b_idx > 0 else 1.0
            vol_prev_surge = float(b["volume"]) / max(1.0, prev_v)
            is_rvol_expansion = (rvol_here >= 1.3 and b_body / b_rng >= 0.50) or (vol_prev_surge >= 2.0 and b_body / b_rng >= 0.40)

            if not (is_open_drive_candidate or is_level_interaction or is_rvol_expansion):
                continue

            directions_to_test = []
            if float(b["close"]) < float(b["open"]) or is_open_drive_candidate:
                directions_to_test.append("SHORT")
            if float(b["close"]) > float(b["open"]) or is_open_drive_candidate:
                directions_to_test.append("LONG")

            for direction in directions_to_test:
                feats = extract_360_features(sym_df, b_idx, levels, direction, b_map)

                post_df = sym_df.iloc[b_idx + 1 :].reset_index(drop=True)
                if len(post_df) < 10:
                    continue

                eod_px = float(post_df.iloc[-1]["close"])

                if direction == "LONG":
                    mfe_px = float(post_df["high"].max())
                    mfe_pct = (mfe_px - entry_px) / entry_px * 100
                    mae_px = float(post_df["low"].min())
                    mae_pct = (entry_px - mae_px) / entry_px * 100
                    eod_pnl_pct = (eod_px - entry_px) / entry_px * 100
                    vwap_holds = (post_df["close"] >= post_df["vwap"]).mean() * 100
                else:
                    mfe_px = float(post_df["low"].min())
                    mfe_pct = (entry_px - mfe_px) / entry_px * 100
                    mae_px = float(post_df["high"].max())
                    mae_pct = (mae_px - entry_px) / entry_px * 100
                    eod_pnl_pct = (entry_px - eod_px) / entry_px * 100
                    vwap_holds = (post_df["close"] <= post_df["vwap"]).mean() * 100

                is_winner = 1 if (
                    eod_pnl_pct >= 0.5
                    and mfe_pct >= 1.4
                    and (mae_pct <= 0.40 or (mfe_pct / max(0.1, mae_pct)) >= 2.5)
                    and vwap_holds >= 65.0
                ) else 0

                feats["target"] = is_winner
                rows.append(feats)

    return rows


def train_confluence_model(db_path: str | None = None, lookback_days: int = 500) -> dict[str, Any]:
    """
    Train LightGBM multi-factor confluence model on recent 2-year historical sessions (~500 days) in trading_setup.db.
    Optimized for high-precision sniper setups and chop filtering.
    """
    print("==================================================")
    print("[AI] TRAINING 360° AI CONFLUENCE MODEL ON F&O DATA")
    print("==================================================")
    tz_ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

    with db.connect() as conn:
        try:
            dates = [
                r[0]
                for r in conn.execute(
                    """
                    SELECT DISTINCT date(datetime(ts, 'unixepoch', '+05:30')) as d 
                    FROM candles WHERE timeframe='1D' 
                    ORDER BY d ASC
                    """
                ).fetchall()
                if r[0]
            ]
        except Exception:
            dates = []
        if not dates or len(dates) < 5:
            dates = [
                r[0]
                for r in conn.execute(
                    """
                    SELECT DISTINCT date(datetime(ts, 'unixepoch', '+05:30')) as d 
                    FROM candles WHERE timeframe='5m' 
                    GROUP BY d HAVING count(*) >= 150
                    ORDER BY d ASC
                    """
                ).fetchall()
                if r[0]
            ]

    if lookback_days and lookback_days > 0 and len(dates) > lookback_days:
        dates = dates[-lookback_days:]

    print(f"Historical Sessions for Training ({len(dates)} days): {dates[0]} -> {dates[-1]}")
    dataset_rows: list[dict[str, Any]] = []
    results_by_date: dict[str, list[dict[str, Any]]] = {}

    # Parallel Multi-Core Extraction across available CPUs
    import concurrent.futures
    max_workers = min(16, os.cpu_count() or 4)
    print(f"Executing parallel multi-core feature extraction with {max_workers} workers...", flush=True)

    try:
        with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as executor:
            futures = {executor.submit(_process_single_date_confluence, d_str): d_str for d_str in dates}
            completed = 0
            for fut in concurrent.futures.as_completed(futures):
                d_key = futures[fut]
                completed += 1
                if completed % 50 == 0 or completed == len(dates):
                    print(f"  [{completed:4d}/{len(dates):4d}] Historical sessions processed...", flush=True)
                res = fut.result()
                if res:
                    results_by_date[d_key] = res
        for d_str in dates:
            if d_str in results_by_date:
                dataset_rows.extend(results_by_date[d_str])
    except Exception as exc:
        print(f"ProcessPool error ({exc}), falling back to linear extraction...", flush=True)
        for idx, d_str in enumerate(dates):
            if (idx + 1) % 50 == 0 or idx == 0:
                print(f"  [{idx+1:4d}/{len(dates):4d}] Processing session {d_str}...", flush=True)
            res = _process_single_date_confluence(d_str)
            if res:
                dataset_rows.extend(res)

    df_dataset = pd.DataFrame(dataset_rows)
    print(f"Total Feature Samples Generated: {len(df_dataset)}")
    pos_samples = (df_dataset["target"] == 1).sum()
    neg_samples = (df_dataset["target"] == 0).sum()
    print(f"Positive Samples (Winners): {pos_samples} ({(pos_samples/len(df_dataset))*100:.1f}%)")
    print(f"Negative Samples (Chop/Loss): {neg_samples}")
    print(f"Positive Samples (Winners): {pos_samples} ({(pos_samples/len(df_dataset))*100:.1f}%)")
    print(f"Negative Samples (Chop/Loss): {neg_samples}")

    X = df_dataset[FEATURE_NAMES]
    y = df_dataset["target"]

    # TimeSeries / Chronological Split (Train 75%, Test 25%)
    split_idx = int(len(X) * 0.75)
    X_train, X_test = X.iloc[:split_idx], X.iloc[split_idx:]
    y_train, y_test = y.iloc[:split_idx], y.iloc[split_idx:]

    print(f"Training set: {len(X_train)} | Test set (Out-Of-Sample): {len(X_test)}")

    model = LGBMClassifier(
        n_estimators=250,
        learning_rate=0.035,
        num_leaves=31,
        max_depth=6,
        min_child_samples=50,
        subsample=0.8,
        colsample_bytree=0.8,
        class_weight="balanced",
        random_state=42,
        verbosity=-1,
    )
    model.fit(X_train, y_train)

    # Evaluate on Unseen Out-of-Sample Test Set
    preds_proba = model.predict_proba(X_test)[:, 1]
    preds_bin = (preds_proba >= 0.55).astype(int)
    auc = roc_auc_score(y_test, preds_proba)
    acc = accuracy_score(y_test, preds_bin)
    prec = precision_score(y_test, preds_bin, zero_division=0)

    print("\n--------------------------------------------------")
    print("🏆 OUT-OF-SAMPLE TEST EVALUATION METRICS (2-YEAR SNIPER):")
    print("--------------------------------------------------")
    print(f"ROC-AUC Score: {auc:.4f}")
    print(f"Test Accuracy: {acc*100:.2f}%")
    print(f"Model Precision (@0.55): {prec*100:.2f}% (n={int(preds_bin.sum())})")
    for thr in (0.60, 0.65, 0.70, 0.75):
        pb = (preds_proba >= thr).astype(int)
        if pb.sum() > 0:
            p_thr = precision_score(y_test, pb, zero_division=0)
            print(f"  Precision (@{thr:.2f}): {p_thr*100:.2f}% (n={int(pb.sum())})")

    # Feature Importance Top 10
    imp = pd.Series(model.feature_importances_, index=FEATURE_NAMES).sort_values(ascending=False)
    print("\n--- TOP 10 MOST IMPACTFUL CONFLUENCE FEATURES ---")
    for fname, val in imp.head(10).items():
        print(f"  ⭐ {fname:<25}: {val}")

    # Save trained model bundle
    bundle = {
        "model": model,
        "feature_names": FEATURE_NAMES,
        "trained_at": datetime.datetime.now().isoformat(),
        "metrics": {"auc": round(auc, 4), "accuracy": round(acc, 4), "precision": round(prec, 4)},
        "top_features": imp.head(10).to_dict(),
    }
    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(bundle, MODEL_PATH)
    print(f"\nModel successfully saved to: {MODEL_PATH}")

    return bundle


# Cache loaded model in memory
_LOADED_MODEL_BUNDLE: dict[str, Any] | None = None


def get_confluence_model() -> dict[str, Any] | None:
    global _LOADED_MODEL_BUNDLE
    if _LOADED_MODEL_BUNDLE is not None:
        return _LOADED_MODEL_BUNDLE
    if os.path.exists(MODEL_PATH):
        try:
            _LOADED_MODEL_BUNDLE = joblib.load(MODEL_PATH)
            return _LOADED_MODEL_BUNDLE
        except Exception:
            return None
    return None


def reload_confluence_model() -> dict[str, Any] | None:
    global _LOADED_MODEL_BUNDLE
    _LOADED_MODEL_BUNDLE = None
    return get_confluence_model()


def score_setup_confluence(
    df5: pd.DataFrame,
    bar_idx: int,
    levels: dict[str, Any],
    direction: str,
    market_breadth: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Score incoming setup using the trained 360° AI Confluence Model.
    Returns:
      - confluence_score: 0 to 100%
      - confidence_grade: "A+", "A", "B", "C"
      - verdict: "HIGH_CONVICTION_EXECUTE" / "MODERATE_WAIT" / "LOW_CONVICTION_SUPPRESS"
      - key_drivers: list of top confluence observations
    """
    bundle = get_confluence_model()
    feats = extract_360_features(df5, bar_idx, levels, direction, market_breadth)

    if bundle is None:
        # Rule-based fallback if model is not yet trained
        score = 65
        drivers = ["Rule-based Engine (Model not trained yet)"]
        return {
            "confluence_score": score,
            "confidence_grade": "B",
            "verdict": "MODERATE_WAIT",
            "ml_prob": 0.0,
            "key_drivers": drivers,
            "raw_features": feats,
        }

    model: LGBMClassifier = bundle["model"]
    feat_names: list[str] = bundle["feature_names"]

    X_in = pd.DataFrame([[feats.get(fn, 0.0) for fn in feat_names]], columns=feat_names)
    prob = float(model.predict_proba(X_in)[0, 1])
    ml_prob = round(prob * 100.0, 1)
    score = int(round(prob * 100))

    # Apply Futures Open Interest Institutional Adjustment
    oi_bonus = int(feats.get("oi_confluence_bonus", 0))

    # Apply Dead-Cat Bounce Penalty (Counter-trend spike after opposing force)
    dead_cat_penalty = 0
    if feats.get("bar0_bar1_concurrence", 0.0) == -1.0:
        dead_cat_penalty = -25

    # Apply Falling Knife SSL Support Penalty (Counter-trend long at support without breadth/OI)
    falling_knife_penalty = 0
    if feats.get("is_falling_knife_ssl", 0.0) == 1.0:
        falling_knife_penalty = -30

    # Apply Early-Stage One-Way Velocity Bonus (09:20 - 09:45 AM)
    early_runner_bonus = 0
    if feats.get("is_early_one_way_profile", 0.0) == 1.0:
        early_runner_bonus = 10

    # 4b. Pre-Entry Quality Gate Penalties (Weak Doji Body, Low RVOL/Range, Extreme Gap Exhaustion, PDH/PDL Fakeout)
    quality_gate_penalty = 0
    if feats.get("body_pct", 1.0) < 0.50:
        quality_gate_penalty -= 12
    if feats.get("rvol_10", 1.0) < 1.15 and feats.get("range_atr_ratio", 1.0) < 0.90:
        quality_gate_penalty -= (12 if bar_idx <= 12 else 5)
    if abs(feats.get("gap_pct", 0.0)) > 2.5:
        quality_gate_penalty -= 15
    if bar_idx > 0:
        _prev_c = float(df5["close"].iloc[bar_idx - 1])
        _pdh_g = float(levels.get("daily_bsl") or 0.0)
        _pdl_g = float(levels.get("daily_ssl") or 0.0)
        _r4_g = float(levels.get("camarilla_r4") or 0.0)
        _s4_g = float(levels.get("camarilla_s4") or 0.0)
        _cur_c = float(df5["close"].iloc[bar_idx])
        if direction == "LONG" and _pdh_g > 0 and _prev_c <= _pdh_g < _cur_c:
            if float(feats.get("rvol_10", 1.0)) < 1.20 or (_r4_g > _cur_c and (_r4_g - _cur_c) / _cur_c * 100.0 < 0.35):
                quality_gate_penalty -= 12
        elif direction == "SHORT" and _pdl_g > 0 and _prev_c >= _pdl_g > _cur_c:
            if float(feats.get("rvol_10", 1.0)) < 1.20 or (_s4_g < _cur_c and (_cur_c - _s4_g) / _cur_c * 100.0 < 0.35):
                quality_gate_penalty -= 12

    # 5. Institutional Option Wall Defense & Short-Squeeze Breakout
    opt_wall_bonus = 0
    is_call_wall_defense = False
    is_put_wall_defense = False
    is_call_wall_squeeze = False
    is_put_wall_squeeze = False
    max_ce = float(levels.get("max_call_oi") or 0.0)
    max_pe = float(levels.get("max_put_oi") or 0.0)
    bar = df5.iloc[bar_idx]
    bar_o = float(bar["open"])
    bar_h = float(bar["high"])
    bar_l = float(bar["low"])
    bar_c = float(bar["close"])
    curr_vwap = float(bar.get("vwap", bar_c))

    if direction == "SHORT":
        # Defense: must show bearish close or upper rejection wick near Max Call OI AND close below/at VWAP (never short strong VWAP uptrends)
        is_bearish_or_wick = (bar_c < bar_o) or (feats.get("upper_wick_pct", 0.0) >= 0.40)
        if is_bearish_or_wick and bar_c <= curr_vwap * 1.001 and ((max_ce > 0 and abs(bar_h - max_ce) / max_ce <= 0.006) or feats.get("is_near_call_wall", 0.0) == 1.0):
            is_call_wall_defense = True
            opt_wall_bonus = 15
        # Put Wall Breakdown Squeeze: breaking cleanly below Max Put OI
        elif max_pe > 0 and bar_c < max_pe and (max_pe - bar_c) / max_pe <= 0.015 and bar_c < bar_o and bar_c < curr_vwap:
            is_put_wall_squeeze = True
            opt_wall_bonus = 12
    elif direction == "LONG":
        # Defense: must show bullish close or lower rejection wick near Max Put OI AND close above/at VWAP
        is_bullish_or_wick = (bar_c > bar_o) or (feats.get("lower_wick_pct", 0.0) >= 0.40)
        if is_bullish_or_wick and bar_c >= curr_vwap * 0.999 and ((max_pe > 0 and abs(bar_l - max_pe) / max_pe <= 0.006) or feats.get("is_near_put_wall", 0.0) == 1.0):
            is_put_wall_defense = True
            opt_wall_bonus = 15
        # Call Wall Breakout Short-Squeeze: cracking & closing above Max Call OI with bullish body & VWAP hold
        elif max_ce > 0 and bar_c >= max_ce and (bar_c - max_ce) / max_ce <= 0.015 and bar_c > bar_o and bar_c > curr_vwap:
            is_call_wall_squeeze = True
            opt_wall_bonus = 12

    # 6. Institutional Camarilla R4/S4 Fresh Crossover Additive Confirmation (Rank Booster)
    cam_r4 = float(levels.get("camarilla_r4") or 0.0)
    cam_s4 = float(levels.get("camarilla_s4") or 0.0)
    is_r4_conf = bool(levels.get("is_r4_confluent", False))
    is_s4_conf = bool(levels.get("is_s4_confluent", False))
    r4_anchor = str(levels.get("r4_confluence_anchor", ""))
    s4_anchor = str(levels.get("s4_confluence_anchor", ""))

    bar_c = float(bar["close"])
    curr_vwap = float(bar.get("vwap", bar_c))
    prev_vwap = float(df5["vwap"].iloc[bar_idx - 1]) if ("vwap" in df5.columns and bar_idx > 0) else curr_vwap

    # Fresh Headroom Check: Only boost if stock is NOT already excessively overstretched
    sub_df = df5.iloc[: bar_idx + 1]
    day_low_so_far = float(sub_df["low"].min())
    day_high_so_far = float(sub_df["high"].max())
    atr_val = (float(feats.get("atr14_pct", 1.5)) / 100.0) * bar_c
    # Reversal (Call/Put Wall Defense) fails when intraday ATR > 100% is already stretched (trend day suicide)
    if (is_call_wall_defense or is_put_wall_defense) and atr_val > 0 and (day_high_so_far - day_low_so_far) > atr_val * 1.05:
        quality_gate_penalty -= 15

    has_fresh_headroom_long = bool((bar_c - day_low_so_far) <= max(1.5 * atr_val, bar_c * 0.035))
    has_fresh_headroom_short = bool((day_high_so_far - bar_c) <= max(1.5 * atr_val, bar_c * 0.035))

    pivot_cross_bonus = 0
    is_fresh_r4_ignition = False
    is_fresh_s4_ignition = False
    is_r4_vwap_hold = False
    is_s4_vwap_hold = False
    std_pivot_tag = ""

    # Standard Floor Pivots (P, R2, S2) derived from PDH, PDL, and PDC (= (cam_r3 + cam_s3)/2)
    pdh_p = float(levels.get("daily_bsl") or 0.0)
    pdl_p = float(levels.get("daily_ssl") or 0.0)
    cam_r3 = float(levels.get("camarilla_r3") or 0.0)
    cam_s3 = float(levels.get("camarilla_s3") or 0.0)
    pdc_p = ((cam_r3 + cam_s3) / 2.0) if (cam_r3 > 0 and cam_s3 > 0) else ((pdh_p + pdl_p) / 2.0)
    std_p = (pdh_p + pdl_p + pdc_p) / 3.0 if (pdh_p > 0 and pdl_p > 0) else 0.0
    std_r2 = std_p + (pdh_p - pdl_p) if std_p > 0 else 0.0
    std_s2 = std_p - (pdh_p - pdl_p) if std_p > 0 else 0.0
    cam_r2 = pdc_p + (pdh_p - pdl_p) * 1.1 / 6.0 if (pdh_p > 0 and pdl_p > 0) else 0.0
    cam_s2 = pdc_p - (pdh_p - pdl_p) * 1.1 / 6.0 if (pdh_p > 0 and pdl_p > 0) else 0.0

    gap_pr2 = abs(cam_r2 - std_p) / std_p * 100.0 if (std_p > 0 and cam_r2 > 0) else 99.0
    gap_ps2 = abs(std_p - cam_s2) / std_p * 100.0 if (std_p > 0 and cam_s2 > 0) else 99.0
    room_r2_r4 = (cam_r4 - cam_r2) / cam_r2 * 100.0 if (cam_r4 > 0 and cam_r2 > 0) else 0.0
    room_s2_s4 = (cam_s2 - cam_s4) / cam_s2 * 100.0 if (cam_s4 > 0 and cam_s2 > 0) else 0.0
    span_l = (cam_r4 - min(std_p, cam_r2)) / std_p * 100.0 if (std_p > 0 and cam_r4 > 0 and cam_r2 > 0) else 99.0
    span_s = (max(std_p, cam_s2) - cam_s4) / std_p * 100.0 if (std_p > 0 and cam_s4 > 0 and cam_s2 > 0) else 99.0

    # Check whether session VWAP touched/visited Pivot P earlier in the day before crossing R2/S2
    vwap_series_so_far = sub_df["vwap"].astype(float) if "vwap" in sub_df.columns else pd.Series([curr_vwap])
    vwap_touched_p_from_below = bool(std_p > 0 and float(vwap_series_so_far.min()) <= std_p * 1.003)
    vwap_touched_p_from_above = bool(std_p > 0 and float(vwap_series_so_far.max()) >= std_p * 0.997)

    rf_val = float((market_breadth or {}).get("r_factor", 0.0))
    has_hold_vol = (rf_val >= 1.25) or (float(feats.get("rvol_10", 1.0)) >= 1.50)

    if direction == "LONG":
        top_l, bot_l = max(std_p, cam_r2), min(std_p, cam_r2)
        # 1. Fresh Camarilla R4 Crossover
        if is_r4_conf and cam_r4 > 0 and prev_vwap <= cam_r4 and curr_vwap > cam_r4 and bar_c >= cam_r4:
            if has_fresh_headroom_long:
                is_fresh_r4_ignition = True
                pivot_cross_bonus = 10
        # 1b. Pivot Launchpad (Tight P <-> Cam R2 <= 0.25% + Room to Cam R4 >= 0.70%)
        elif std_p > 0 and cam_r2 > 0 and gap_pr2 <= 0.25 and room_r2_r4 >= 0.70 and float(vwap_series_so_far.min()) <= bot_l * 1.001 and prev_vwap <= top_l < curr_vwap and bar_c >= top_l and bar_c > bar_o:
            if has_fresh_headroom_long and float(feats.get("upper_wick_pct", 0.0)) < 0.38:
                pivot_cross_bonus = 10
                std_pivot_tag = f"Pivot Launchpad P↔R2 ({gap_pr2:.2f}% | Room {room_r2_r4:.2f}%)"
        # 1c. All-3 Tight Cluster Breakout (P, Cam R2, Cam R4 <= 1.25%)
        elif std_p > 0 and cam_r4 > 0 and span_l <= 1.25 and prev_vwap <= cam_r4 < curr_vwap and bar_c >= cam_r4 and bar_c > bar_o:
            if has_fresh_headroom_long and float(feats.get("upper_wick_pct", 0.0)) < 0.38:
                is_fresh_r4_ignition = True
                pivot_cross_bonus = 10
                std_pivot_tag = f"Tight Cluster P-R2-R4 ({span_l:.2f}%)"
        # 2. Magic Sequence: VWAP touched/came from Pivot P and now crosses Standard Pivot R2
        elif std_p > 0 and vwap_touched_p_from_below and prev_vwap <= std_r2 < curr_vwap and bar_c >= std_r2 and bar_c > bar_o:
            if has_fresh_headroom_long:
                pivot_cross_bonus = 10
                std_pivot_tag = f"Pivot P->R2 (₹{std_r2:,.1f})"
        # 3. VWAP Holding Ahead of R4 with Fresh Headroom + Volume/Wick/OI Blocker Gates
        capped_ce = bool(max_ce > 0 and max_ce * 0.990 <= bar_c <= max_ce * 1.003)
        if pivot_cross_bonus == 0 and is_r4_conf and cam_r4 > 0 and curr_vwap > cam_r4 and bar_c >= cam_r4 and bar_c > bar_o:
            if has_fresh_headroom_long and has_hold_vol and dead_cat_penalty == 0 and float(feats.get("upper_wick_pct", 0.0)) < 0.40 and not capped_ce:
                is_r4_vwap_hold = True
                pivot_cross_bonus = 8
    elif direction == "SHORT":
        top_s, bot_s = max(std_p, cam_s2), min(std_p, cam_s2)
        # 1. Fresh Camarilla S4 Crossover
        if is_s4_conf and cam_s4 > 0 and prev_vwap >= cam_s4 and curr_vwap < cam_s4 and bar_c <= cam_s4:
            if has_fresh_headroom_short:
                is_fresh_s4_ignition = True
                pivot_cross_bonus = 10
        # 1b. Pivot Launchpad (Tight P <-> Cam S2 <= 0.25% + Room to Cam S4 >= 0.70%)
        elif std_p > 0 and cam_s2 > 0 and gap_ps2 <= 0.25 and room_s2_s4 >= 0.70 and float(vwap_series_so_far.max()) >= top_s * 0.999 and prev_vwap >= bot_s > curr_vwap and bar_c <= bot_s and bar_c < bar_o:
            if has_fresh_headroom_short and float(feats.get("lower_wick_pct", 0.0)) < 0.38:
                pivot_cross_bonus = 10
                std_pivot_tag = f"Pivot Launchpad P↔S2 ({gap_ps2:.2f}% | Room {room_s2_s4:.2f}%)"
        # 1c. All-3 Tight Cluster Breakdown (P, Cam S2, Cam S4 <= 1.25%)
        elif std_p > 0 and cam_s4 > 0 and span_s <= 1.25 and prev_vwap >= cam_s4 > curr_vwap and bar_c <= cam_s4 and bar_c < bar_o:
            if has_fresh_headroom_short and float(feats.get("lower_wick_pct", 0.0)) < 0.38:
                is_fresh_s4_ignition = True
                pivot_cross_bonus = 10
                std_pivot_tag = f"Tight Cluster P-S2-S4 ({span_s:.2f}%)"
        # 2. Magic Sequence: VWAP touched/came from Pivot P and now crosses Standard Pivot S2
        elif std_p > 0 and vwap_touched_p_from_above and prev_vwap >= std_s2 > curr_vwap and bar_c <= std_s2 and bar_c < bar_o:
            if has_fresh_headroom_short:
                pivot_cross_bonus = 10
                std_pivot_tag = f"Pivot P->S2 (₹{std_s2:,.1f})"
        # 3. VWAP Holding Below S4 with Fresh Headroom + Volume/Wick/OI Blocker Gates
        capped_pe = bool(max_pe > 0 and max_pe * 0.997 <= bar_c <= max_pe * 1.010)
        if pivot_cross_bonus == 0 and is_s4_conf and cam_s4 > 0 and curr_vwap < cam_s4 and bar_c <= cam_s4 and bar_c < bar_o:
            if has_fresh_headroom_short and has_hold_vol and dead_cat_penalty == 0 and float(feats.get("lower_wick_pct", 0.0)) < 0.40 and not capped_pe:
                is_s4_vwap_hold = True
                pivot_cross_bonus = 8

    # 6b. 5-Minute ADX + Supertrend Momentum Confirmation
    adx_st_bonus = 0
    st_dir_val = float(feats.get("supertrend_dir", 0.0))
    adx_sl_val = float(feats.get("adx_slope", 0.0))
    adx_val_cur = float(feats.get("adx14", 20.0))
    is_st_aligned = (st_dir_val > 0) if direction == "LONG" else (st_dir_val < 0)
    if is_st_aligned and adx_sl_val > 0.5 and adx_val_cur >= 18.0:
        adx_st_bonus = 5
    elif adx_val_cur < 16.0 and adx_sl_val <= 0.0:
        adx_st_bonus = -5

    # Apply Higher Timeframe (Weekly & Daily) Trend Alignment & Guard
    htf_bonus = 0
    daily_tr = int(levels.get("daily_trend", 0))
    weekly_tr = int(levels.get("weekly_trend", 0))
    fut_buildup = feats.get("_meta_bar_buildup", "NEUTRAL")
    session_oi_chg = float(feats.get("session_delta_oi_pct", 0.0))

    if direction == "LONG":
        if daily_tr == 1 and weekly_tr == 1:
            htf_bonus = 10
        elif daily_tr == -1 and weekly_tr == -1:
            # Counter-HTF long permitted if at Put Wall Defense or institutional Long Buildup or Fresh R4 Breakout
            if is_put_wall_defense or is_fresh_r4_ignition or (fut_buildup == "LONG_BUILDUP" and session_oi_chg >= 0.0):
                htf_bonus = 0
            else:
                htf_bonus = -15
    else:  # SHORT
        if daily_tr == -1 and weekly_tr == -1:
            htf_bonus = 10
        elif daily_tr == 1 and weekly_tr == 1:
            # Shorting a strong HTF bull trend is a trap, EXCEPT at Call Wall Defense or institutional Short Buildup/Unwinding or Fresh S4 Breakdown
            if is_call_wall_defense or is_fresh_s4_ignition or fut_buildup in ("SHORT_BUILDUP", "LONG_UNWINDING"):
                htf_bonus = 0
            else:
                htf_bonus = -20

    # 7. Historical Conditional Pattern Memory Match (Zero-Leakage Walk-Forward Empirical Match)
    pattern_bonus = 0
    pattern_driver_msg = ""
    pattern_trap_cap = False
    try:
        from app.walk_forward_learning_engine import query_live_pattern_match
        d_res = min(abs(float(feats.get("dist_pdh_pct", 5.0))), abs(float(feats.get("dist_pwh_pct", 5.0))))
        d_sup = min(abs(float(feats.get("dist_pdl_pct", 5.0))), abs(float(feats.get("dist_pwl_pct", 5.0))))
        mkt_g = float(feats.get("mkt_breadth_green_open", 50.0))
        reg_str = "BULL_FAVORABLE" if mkt_g >= 55.0 else ("BEAR_PRESSURE" if mkt_g <= 45.0 else "SIDEWAYS_CHOP")
        pat_mem = query_live_pattern_match(
            dist_res_pct=d_res,
            dist_sup_pct=d_sup,
            rvol=float(feats.get("rvol_10", 1.0)),
            adx_slope=0.6 if float(feats.get("ema_alignment", 0.0)) != 0 else 0.0,
            supertrend_bull=(float(feats.get("vwap_dist_pct", 0.0)) >= 0),
            market_regime=reg_str,
        )
        if pat_mem and int(pat_mem.get("sample_count", 0)) >= 5:
            n_m = int(pat_mem["sample_count"])
            dir_pct = float(pat_mem["bullish_pct"]) if direction == "LONG" else float(pat_mem["bearish_pct"])
            if dir_pct >= 62.0:
                pattern_bonus = 6
                pattern_driver_msg = f"📚 Pattern Memory ({n_m} similar cases): {dir_pct:.0f}% {direction} | Avg {pat_mem['avg_move_pct']:+.2f}% (+6)"
            elif dir_pct < 40.0:
                pattern_bonus = -6
                pattern_trap_cap = True
                pattern_driver_msg = f"⚠️ Pattern Memory Trap ({n_m} cases): Only {dir_pct:.0f}% {direction} — Capped at Grade B / WATCH_ONLY (-6)"
    except Exception:
        pass

    # 8. TradeFinder Sector Scope + Sentimental Dial Gate
    mb_ctx = market_breadth or {}
    sentimental_dial = float(mb_ctx.get("sentimental_dial", mb_ctx.get("green_open_pct", 50.0)))
    stock_sector = str(mb_ctx.get("stock_sector") or levels.get("sector") or "")
    top2_bullish = list(mb_ctx.get("top2_bullish_sectors") or [])
    bearish_sectors = set(mb_ctx.get("bearish_sectors") or [])
    top2_bearish = list(mb_ctx.get("top2_bearish_sectors") or [])
    r_factor = float(mb_ctx.get("r_factor", 0.0))
    rfactor_streak = int(mb_ctx.get("rfactor_streak", 0))

    sector_sentiment_bonus = 0
    sector_sentiment_driver = ""
    is_leading_sector = False
    is_lagging_sector = False
    if stock_sector:
        if direction == "LONG":
            if stock_sector in top2_bullish:
                sector_sentiment_bonus = 12
                is_leading_sector = True
                sector_sentiment_driver = f"🏆 Leading Sector ({stock_sector} in Top 2 Bullish) (+12)"
            elif top2_bullish and sentimental_dial < 45.0:
                sector_sentiment_bonus = -15
                sector_sentiment_driver = f"⚠️ Counter-Sentiment Trap (Dial {sentimental_dial:.1f}% < 45% & {stock_sector} Non-Leading) (-15)"
        elif direction == "SHORT":
            is_lagging_sector = (stock_sector in top2_bearish) or (stock_sector in bearish_sectors)
            if sentimental_dial < 45.0 and stock_sector in bearish_sectors:
                sector_sentiment_bonus = 12
                sector_sentiment_driver = f"📉 Bearish Sector + Dial Alignment ({stock_sector}, Dial {sentimental_dial:.1f}%) (+12)"

    # 9. Early One-Way Staircase, Contraction BO, 09:15 Base Hold & Top-10 R-Factor Streak
    tf_momentum_bonus = 0
    tf_drivers: list[str] = []
    o0 = float(df5.iloc[0]["open"]) if len(df5) > 0 else bar_o
    cum_hi = float(sub_df["high"].max())
    cum_lo = float(sub_df["low"].min())
    staircase = round(abs(bar_c - o0) / max(0.1, cum_hi - cum_lo), 2) if o0 > 0 else 0.0
    dir_open_ok = (bar_c > o0) if direction == "LONG" else (bar_c < o0)
    if staircase >= 0.85 and dir_open_ok:
        tf_momentum_bonus += 8
        tf_drivers.append(f"🪜 Smooth Staircase Linearity ({staircase:.2f} ≥ 0.85) (+8)")

    is_contraction_bo = False
    if bar_idx >= 3:
        prior_rng = float((df5["high"].iloc[bar_idx - 3 : bar_idx] - df5["low"].iloc[bar_idx - 3 : bar_idx]).mean())
        cur_rng = max(0.05, bar_h - bar_l)
        dir_bar_ok = (bar_c > bar_o) if direction == "LONG" else (bar_c < bar_o)
        if cur_rng >= 1.6 * max(0.05, prior_rng) and dir_bar_ok:
            is_contraction_bo = True
            tf_momentum_bonus += 6
            tf_drivers.append(f"💥 Contraction Breakout ({cur_rng / max(0.05, prior_rng):.1f}x Prior Range) (+6)")

    base_hold = False
    if bar_idx >= 2:
        base_lo = float(df5["low"].iloc[:3].min())
        base_hi = float(df5["high"].iloc[:3].max())
        if direction == "LONG":
            base_hold = bool(cum_lo >= base_lo * 0.999 and bar_c > o0)
        else:
            base_hold = bool(cum_hi <= base_hi * 1.001 and bar_c < o0)
        if base_hold:
            tf_momentum_bonus += 5
            tf_drivers.append("🛡️ 09:15 Base Hold Intact (+5)")

    if rfactor_streak >= 2:
        tf_momentum_bonus += 6
        tf_drivers.append(f"🔥 Top-10 R-Factor Streak ({rfactor_streak}x | RF {r_factor:.2f}) (+6)")

    score = max(
        5,
        min(
            98,
            score
            + oi_bonus
            + dead_cat_penalty
            + falling_knife_penalty
            + early_runner_bonus
            + quality_gate_penalty
            + htf_bonus
            + opt_wall_bonus
            + pivot_cross_bonus
            + adx_st_bonus
            + pattern_bonus
            + sector_sentiment_bonus
            + tf_momentum_bonus,
        ),
    )

    # Strict High-Conviction Thresholds to Filter Market Noise & Overtrading
    if score >= 80:
        grade = "A+"
        verdict = "HIGH_CONVICTION_EXECUTE"
    elif score >= 70:
        grade = "A"
        verdict = "HIGH_CONVICTION_EXECUTE"
    elif score >= 50:
        grade = "B"
        verdict = "MODERATE_WAIT"
    else:
        grade = "C"
        verdict = "LOW_CONVICTION_SUPPRESS"

    # Hard Cap when Pattern Memory win-rate < 40%
    if pattern_trap_cap and score >= 50:
        score = min(score, 69)
        grade = "B"
        verdict = "WATCH_ONLY"

    sector_ok_for_best = is_leading_sector if direction == "LONG" else is_lagging_sector
    is_best_of_day = bool(
        score >= 75
        and sector_ok_for_best
        and staircase >= 0.85
        and r_factor >= 2.0
        and not pattern_trap_cap
    )

    # Extract rich dual-location context & 5M behavioral archetype
    t1_state = feats.get("_meta_t1_state", "UNKNOWN")
    t1_summary = feats.get("_meta_t1_summary", "")
    headroom_pct = round(float(feats.get("_meta_headroom_pct", 0.0)), 2)
    m5_arch = feats.get("_meta_m5_archetype", "NORMAL_ROTATION")
    m5_arch_score = round(float(feats.get("_meta_m5_archetype_score", 0.0)), 1)

    # Identify key positive and negative drivers
    drivers: list[str] = []

    # 1. Location State Driver
    if t1_state == "AIR_POCKET_VACUUM":
        drivers.append(f"Air Pocket Runway ({headroom_pct}% Headroom to Barrier) 🚀")
    elif t1_state == "GATE_S&R_TEST":
        drivers.append("At-The-Gate S&R Reaction Zone 🎯")
    elif t1_state == "DAY2_FOLLOW_THROUGH":
        drivers.append("Day-2 Continuation Momentum Sprint ⚡")

    # 2. 5-Minute Behavioral Archetype Driver
    if m5_arch == "OPEN_DRIVE":
        drivers.append(f"5M Open-Drive ({m5_arch_score}% Conviction) 🏎️")
    elif m5_arch == "SPRING_ABSORPTION":
        drivers.append("5M Institutional Spring Sweep 🌊")
    elif m5_arch == "VWAP_HOLD_BOUNCE":
        drivers.append("5M VWAP Hold & Anchor ⚓")
    elif m5_arch == "BREAKOUT_DRY_SHELF":
        drivers.append("5M Dry Shelf Breakout 📦")

    if feats.get("is_oi_wall_spring", 0) == 1.0:
        drivers.append(f"Major Milestone/OI Wall Spring ({feats.get('vol_spike_prev_ratio', 1.0)}x Volume Surge) 🔥")
    if feats.get("rvol_10", 0) >= 1.8:
        drivers.append(f"RVOL {feats['rvol_10']}x (Displacement Surge)")
    elif feats.get("vol_spike_prev_ratio", 0) >= 2.2:
        drivers.append(f"Volume Surge {feats['vol_spike_prev_ratio']}x vs Prev Bar")
    if feats.get("open_drive_ratio", 0) <= 0.15:
        drivers.append("Open ~= Extreme (Open-Drive)")
    if feats.get("dist_nearest_barrier_pct", 0) >= 1.5:
        drivers.append(f"Clear Air-Pocket Headroom ({feats['dist_nearest_barrier_pct']}%)")
    if feats.get("is_near_call_wall", 0) == 1.0 and direction == "LONG":
        drivers.append("⚠️ Capped by Max Call OI Strike")
    if feats.get("is_near_put_wall", 0) == 1.0 and direction == "SHORT":
        drivers.append("⚠️ Capped by Max Put OI Strike")
    if abs(feats.get("vwap_dist_pct", 0)) <= 0.5:
        drivers.append("Respecting VWAP Anchor")

    # 3. Futures Open Interest Institutional Driver
    oi_driver = feats.get("_meta_oi_driver", "")
    if oi_driver:
        drivers.append(oi_driver)
    elif feats.get("oi_confirmed", 1.0) == 0.0:
        drivers.append("⚠️ Counter-Institutional Flow (OI Divergence)")

    # 4. Trap Warnings & Momentum Alerts
    if feats.get("bar0_bar1_concurrence", 0.0) == -1.0:
        drivers.append("⚠️ Dead-Cat Bounce Alert (Bar 0 opposing institutional force)")
    if feats.get("is_falling_knife_ssl", 0.0) == 1.0:
        drivers.append("⚠️ Falling Knife Trap (Support sweep without breadth/OI confirmation)")
    if feats.get("is_early_one_way_profile", 0.0) == 1.0:
        drivers.append("🏎️ Early-Stage One-Way Velocity & RVOL Expansion")

    # 5. Institutional Option Wall Defense & Short-Squeeze Driver
    if is_call_wall_defense:
        drivers.append("🛡️ Institutional Call Wall Defense (Max Call OI Strike Rejection) (+15)")
    elif is_put_wall_defense:
        drivers.append("🛡️ Institutional Put Wall Defense (Max Put OI Strike Rejection) (+15)")
    elif is_call_wall_squeeze:
        drivers.append(f"🔥 Call Wall Short-Squeeze Breakout (Above Max Call OI ₹{max_ce:,.0f}) (+12)")
    elif is_put_wall_squeeze:
        drivers.append(f"🔥 Put Wall Breakdown Squeeze (Below Max Put OI ₹{max_pe:,.0f}) (+12)")

    # 5b. Camarilla R4/S4 Fresh Crossover & VWAP-Hold Additive Confirmation Driver
    if is_fresh_r4_ignition:
        drivers.append(f"🚀 Camarilla R4 Breakout Confluence ({r4_anchor}) (+10)")
    elif is_fresh_s4_ignition:
        drivers.append(f"⚡ Camarilla S4 Breakdown Confluence ({s4_anchor}) (+10)")
    elif is_r4_vwap_hold:
        drivers.append(f"🚀 Camarilla R4 VWAP Hold Confluence ({r4_anchor}) (+8)")
    elif is_s4_vwap_hold:
        drivers.append(f"⚡ Camarilla S4 VWAP Hold Confluence ({s4_anchor}) (+8)")
    elif std_pivot_tag:
        drivers.append(f"🎯 Standard {std_pivot_tag} Fresh VWAP Cross (+10)")

    if adx_st_bonus > 0:
        drivers.append(f"📈 5M ADX Rising ({adx_val_cur:.0f}) + Supertrend Aligned (+5)")

    if pattern_driver_msg:
        drivers.append(pattern_driver_msg)

    if sector_sentiment_driver:
        drivers.append(sector_sentiment_driver)

    for td in tf_drivers:
        drivers.append(td)

    # 6. Higher Timeframe (Weekly & Daily) Trend Alignment Driver
    if direction == "LONG":
        if daily_tr == 1 and weekly_tr == 1:
            drivers.append("🌊 Weekly & Daily HTF Bullish Trend Alignment (+10)")
        elif daily_tr == -1 and weekly_tr == -1:
            if is_put_wall_defense:
                drivers.append("🛡️ Counter-HTF Long Overridden by Institutional Put Wall Defense")
            elif fut_buildup == "LONG_BUILDUP" and session_oi_chg >= 0.0:
                drivers.append("🎯 HTF Counter-Trend Long Validated by Institutional Long Buildup")
            else:
                drivers.append("⚠️ Counter-HTF Trend Long (Stock in Strong Daily/Weekly Downtrend) (-15)")
    else:
        if daily_tr == -1 and weekly_tr == -1:
            drivers.append("🌊 Weekly & Daily HTF Bearish Trend Alignment (+10)")
        elif daily_tr == 1 and weekly_tr == 1:
            if is_call_wall_defense:
                drivers.append("🛡️ Counter-HTF Short Overridden by Institutional Call Wall Defense")
            elif fut_buildup in ("SHORT_BUILDUP", "LONG_UNWINDING"):
                drivers.append("🎯 HTF Counter-Trend Short Validated by Institutional OI Flow")
            else:
                drivers.append("⚠️ Counter-HTF Trend Short (Stock in Strong Daily/Weekly Uptrend) (-20)")

    return {
        "confluence_score": score,
        "ml_prob": ml_prob,
        "confidence_grade": grade,
        "verdict": verdict,
        "key_drivers": drivers,
        "raw_features": feats,
        "t1_location_state": t1_state,
        "t1_location_summary": t1_summary,
        "air_pocket_headroom_pct": headroom_pct,
        "m5_archetype": m5_arch,
        "m5_archetype_score": m5_arch_score,
        "fut_buildup": feats.get("_meta_bar_buildup", "NEUTRAL"),
        "fut_oi_change_pct": round(float(feats.get("bar_delta_oi_pct", 0.0)), 2),
        "session_oi_change_pct": round(float(feats.get("session_delta_oi_pct", 0.0)), 2),
        "oi_badge": feats.get("_meta_oi_badge", "⚪ Neutral OI"),
        "oi_confirmed": bool(feats.get("oi_confirmed", 1.0)),
        "daily_trend": daily_tr,
        "weekly_trend": weekly_tr,
        "htf_trend_label": levels.get("htf_trend_label", "NEUTRAL"),
        "sector": stock_sector,
        "staircase": staircase,
        "r_factor": round(r_factor, 2),
        "rfactor_streak": rfactor_streak,
        "sentimental_dial": round(sentimental_dial, 1),
        "is_leading_sector": is_leading_sector,
        "is_lagging_sector": is_lagging_sector,
        "is_contraction_bo": is_contraction_bo,
        "base_hold": base_hold,
        "is_best_of_day": is_best_of_day,
    }


def _is_option_buyer_sniper(
    ml_prob: float,
    stack: list[str],
    direction: str = "",
    htf_trend_label: str = "",
) -> bool:
    """Option-Buyer Sniper (20-day PF 4.37): Pure ML >= 65% + 2x/3x Stacked, or Lowest-Vol Pullback (ML >= 60%)."""
    if not stack:
        return False
    if direction == "LONG" and htf_trend_label == "STRONG_BEARISH":
        return False
    if direction == "SHORT" and htf_trend_label == "STRONG_BULLISH":
        return False
    non_rev = [x for x in stack if x not in ("Call Wall Defense", "Put Wall Defense")]
    if not non_rev:
        return False
    if "Lowest-Vol Pullback" in stack and ml_prob >= 60.0:
        return True
    return ml_prob >= 65.0 and len(stack) >= 2


def _has_htf_wall_ahead(levels: dict[str, Any], direction: str, entry_px: float, min_room_pct: float = 0.80) -> bool:
    """Return True if an unbroken HTF S&R or Option OI Wall sits within (0.05%, min_room_pct) ahead of entry."""
    if not levels or entry_px <= 0:
        return False
    if direction == "LONG":
        keys = ("daily_bsl", "weekly_bsl", "swing_bsl_20d", "major_bsl_px", "max_call_oi")
        for k in keys:
            lvl = float(levels.get(k) or 0.0)
            if lvl > entry_px * 1.0005 and ((lvl - entry_px) / entry_px * 100.0) < min_room_pct:
                return True
    else:
        keys = ("daily_ssl", "weekly_ssl", "swing_ssl_20d", "major_ssl_px", "max_put_oi")
        for k in keys:
            lvl = float(levels.get(k) or 0.0)
            if 0 < lvl < entry_px * 0.9995 and ((entry_px - lvl) / entry_px * 100.0) < min_room_pct:
                return True
    return False


def rank_early_morning_runners(setups: list[dict[str, Any]], top_n: int = 5) -> list[dict[str, Any]]:
    """
    Rank candidate setups for the morning session and return only the top N high-conviction one-way runners.
    Strictly filters out low-conviction market noise, dead-cat bounces, and falling knife traps.
    """
    valid_runners = []
    for s in setups:
        score = s.get("ai_score") or s.get("confluence_score", 0)
        grade = s.get("ai_grade") or s.get("confidence_grade", "C")
        oi_conf = s.get("oi_confirmed", False)

        # Gating: Must be Grade A/A+ with verified OI confirmation
        if grade not in ("A+", "A") or not oi_conf:
            continue

        # Must not be flagged as a falling knife or dead cat bounce
        drivers = s.get("drivers") or s.get("key_drivers", [])
        if any("Falling Knife" in d or "Dead-Cat" in d for d in drivers):
            continue

        valid_runners.append(s)

    # Sort strictly by:
    # 1. AI Score (descending)
    # 2. RVOL or R-Multiple (descending)
    # 3. Absolute Session Delta OI (descending)
    valid_runners.sort(key=lambda x: (
        -(x.get("ai_score") or x.get("confluence_score", 0)),
        -abs(float(x.get("session_delta_oi_pct", 0.0) or x.get("session_oi_change_pct", 0.0)))
    ))

    return valid_runners[:top_n]


import threading as _threading
_AI_SNIPER_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_AI_SNIPER_LOCK = _threading.Lock()


def scan_ai_sniper_setups(
    trade_date_str: str | None = None,
    min_score: int = 70,
    min_ltp: float = 100.0,
    force_recompute: bool = False,
) -> list[dict[str, Any]]:
    """
    Scan 5m candles for the given date using the 69-feature AI Confluence Model:
    Open-Drive, Call/Put Wall Squeeze, Call/Put Wall Defense, Camarilla R4/S4, and Pivot P->R2/S2.
    Returns UI-ready setup rows sorted by AI Score descending.
    """
    import time
    from app.liquidity_engine import get_htf_liquidity_levels, identify_candle_pattern
    from app.tradefinder_orderblock_engine import _SECTOR_MAP, _load_20d_time_matched_and_pdhl

    tz_ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    now_ist = datetime.datetime.now(tz_ist)
    now_ts = int(now_ist.timestamp())
    if not trade_date_str:
        trade_date_str = now_ist.date().isoformat()
    is_live_today = (trade_date_str == now_ist.date().isoformat())
    d_obj = datetime.date.fromisoformat(trade_date_str)
    use_db_cache = (min_score == 70 and min_ltp == 100.0)

    if not force_recompute:
        cached = _AI_SNIPER_CACHE.get(trade_date_str)
        _ttl = 10.0 if (cached and len(cached[1]) == 0 and is_live_today) else 75.0
        if cached and (time.time() - cached[0]) < _ttl:
            return cached[1]
        if use_db_cache:
            db_c = db.get_radar_cache(f"ai_sniper:{trade_date_str}")
            if db_c and isinstance(db_c.get("payload"), list):
                _AI_SNIPER_CACHE[trade_date_str] = (time.time(), db_c["payload"])
                return db_c["payload"]

    with _AI_SNIPER_LOCK:
        if not force_recompute:
            cached = _AI_SNIPER_CACHE.get(trade_date_str)
            _ttl = 10.0 if (cached and len(cached[1]) == 0 and is_live_today) else 75.0
            if cached and (time.time() - cached[0]) < _ttl:
                return cached[1]
        res = _scan_ai_sniper_setups_impl(trade_date_str, min_score, min_ltp)
        if use_db_cache:
            try:
                db.set_radar_cache(f"ai_sniper:{trade_date_str}", trade_date_str, res, source_max_ts=db.get_max_candle_ts("5m"))
            except Exception:
                pass
        return res


def _eval_ai_forward_outcome(
    full_df: pd.DataFrame | None,
    bar_ts: int,
    direction: str,
    entry_px: float,
    sl_px: float,
) -> tuple[str, str]:
    """Evaluate forward outcome (+0.80% BE trail) after bar_ts on 5m candles."""
    if full_df is None or full_df.empty or entry_px <= 0:
        return "⚡ Running", "badge-retest"
    post = full_df[full_df["ts"] > bar_ts].reset_index(drop=True)
    hit_sl, be_armed, mfe, exit_px = False, False, 0.0, entry_px
    if not post.empty:
        exit_px = float(post.iloc[-1]["close"])
        cur_sl = sl_px
        for _, r in post.iterrows():
            fh, fl = float(r["high"]), float(r["low"])
            if direction == "LONG":
                if fl <= cur_sl:
                    hit_sl = True
                    exit_px = cur_sl
                    break
                cm = (fh - entry_px) / entry_px * 100.0
                mfe = max(mfe, cm)
                if cm >= 0.80 and not be_armed:
                    cur_sl = entry_px
                    be_armed = True
            else:
                if fh >= cur_sl:
                    hit_sl = True
                    exit_px = cur_sl
                    break
                cm = (entry_px - fl) / entry_px * 100.0
                mfe = max(mfe, cm)
                if cm >= 0.80 and not be_armed:
                    cur_sl = entry_px
                    be_armed = True
    pnl = round(((exit_px - entry_px) / entry_px * 100.0) if direction == "LONG" else ((entry_px - exit_px) / entry_px * 100.0), 2)
    if mfe >= 2.5 and pnl >= 1.0 and not (hit_sl and pnl < 0):
        return f"🚀 Jackpot ({pnl:+.2f}%)", "badge-breakout"
    if mfe >= 1.4 and pnl >= 0.3 and not (hit_sl and pnl < 0):
        return f"✅ Target ({pnl:+.2f}%)", "badge-breakout"
    if hit_sl and pnl == 0.0:
        return "🛡️ Breakeven (0.00%)", "badge-retest"
    if hit_sl:
        return f"❌ SL Hit ({pnl:+.2f}%)", "badge-approaching"
    return f"⚡ Running ({pnl:+.2f}% | CMP ₹{exit_px:,.1f})", "badge-retest"


def _scan_ai_sniper_setups_impl(
    trade_date_str: str,
    min_score: int,
    min_ltp: float,
    allow_gap_over_3pct: bool = True,
) -> list[dict[str, Any]]:
    import time
    from app.liquidity_engine import get_htf_liquidity_levels, identify_candle_pattern
    from app.tradefinder_orderblock_engine import _SECTOR_MAP, _load_20d_time_matched_and_pdhl
    tz_ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    now_ist = datetime.datetime.now(tz_ist)
    now_ts = int(now_ist.timestamp())
    is_live_today = (trade_date_str == now_ist.date().isoformat())
    d_obj = datetime.date.fromisoformat(trade_date_str)

    s_ep = int(datetime.datetime(d_obj.year, d_obj.month, d_obj.day, 9, 15, tzinfo=tz_ist).timestamp())
    e_ep = int(datetime.datetime(d_obj.year, d_obj.month, d_obj.day, 15, 30, tzinfo=tz_ist).timestamp())

    first_seen_map: dict[tuple[str, str], tuple[int, str]] = {}
    persisted_map: dict[tuple[str, str], tuple[int, dict[str, Any]]] = {}
    with db.connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ai_first_seen (
                trade_date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                direction TEXT NOT NULL,
                first_seen_ts INTEGER NOT NULL,
                first_seen_str TEXT NOT NULL,
                PRIMARY KEY (trade_date, symbol, direction)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ai_triggered_setups (
                trade_date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                direction TEXT NOT NULL,
                bar_ts INTEGER NOT NULL,
                payload_json TEXT NOT NULL,
                PRIMARY KEY (trade_date, symbol, direction)
            )
            """
        )
        if is_live_today:
            fs_rows = conn.execute(
                "SELECT symbol, direction, first_seen_ts, first_seen_str FROM ai_first_seen WHERE trade_date = ?",
                (trade_date_str,),
            ).fetchall()
            for r in fs_rows:
                first_seen_map[(r["symbol"], r["direction"])] = (int(r["first_seen_ts"]), str(r["first_seen_str"]))
        p_rows = conn.execute(
            "SELECT symbol, direction, bar_ts, payload_json FROM ai_triggered_setups WHERE trade_date = ?",
            (trade_date_str,),
        ).fetchall()
        for r in p_rows:
            try:
                persisted_map[(r["symbol"], r["direction"])] = (int(r["bar_ts"]), json.loads(r["payload_json"]))
            except Exception:
                pass
        candles = conn.execute(
            """
            SELECT symbol, ts, open, high, low, close, volume
            FROM candles
            WHERE timeframe = '5m' AND ts >= ? AND ts <= ?
            ORDER BY symbol, ts ASC
            """,
            (s_ep, e_ep),
        ).fetchall()

    if not candles:
        return []

    df_day = pd.DataFrame([dict(r) for r in candles])
    symbols = sorted([s for s in df_day["symbol"].unique() if is_valid_fno_symbol(s)])
    sym_dfs = {s: g.sort_values("ts").reset_index(drop=True) for s, g in df_day.groupby("symbol") if s in symbols}

    first_bars = df_day.groupby("symbol").first()
    mb_green_open = round(float((first_bars["close"] >= first_bars["open"]).mean() * 100.0), 1) if len(first_bars) > 0 else 50.0

    # Precompute point-in-time TradeFinder R-Factor, Sector Scope, Sentimental Dial & Top-10 Streak
    _, tm_map = _load_20d_time_matched_and_pdhl(trade_date_str)
    max_scan_bar = min(13, max((len(g) for g in sym_dfs.values()), default=0))
    bar_tf_ctx: dict[int, dict[str, Any]] = {}
    streak_counts: dict[str, int] = {}

    for t in range(1, max_scan_bar):
        bull_cnt, bear_cnt = 0, 0
        sec_stats: dict[str, dict[str, Any]] = {}
        bar_rf_map: dict[str, float] = {}
        bar_scores: list[tuple[str, float]] = []

        for sym, g in sym_dfs.items():
            if len(g) <= t:
                continue
            o0 = float(g.iloc[0]["open"])
            if o0 <= 0:
                continue
            r_t = g.iloc[t]
            c_t = float(r_t["close"])
            if c_t > o0:
                bull_cnt += 1
            elif c_t < o0:
                bear_cnt += 1

            cum_vol = float(g["volume"].iloc[: t + 1].sum())
            cum_hi = float(g["high"].iloc[: t + 1].max())
            cum_lo = float(g["low"].iloc[: t + 1].min())
            cum_rng_pct = (cum_hi - cum_lo) / o0 * 100.0
            av, ar = tm_map.get((sym, t), (0.0, 0.0))
            if av <= 0 or ar <= 0:
                av, ar = tm_map.get((sym, min(27, t)), (0.0, 0.0))

            rf_t = 0.0
            if av > 0 and ar > 0:
                rel_vol = cum_vol / av
                rel_rng = cum_rng_pct / max(0.25, ar)
                stair_t = abs(c_t - o0) / max(0.1, cum_hi - cum_lo)
                rf_t = round(rel_vol * rel_rng * stair_t, 2)
                bar_rf_map[sym] = rf_t
                bar_scores.append((sym, rf_t))

                sec = _SECTOR_MAP.get(sym, "OTHERS")
                s_ret = (c_t - o0) / o0 * 100.0
                signed_rf = rf_t if s_ret >= 0 else -rf_t
                st = sec_stats.setdefault(sec, {"sector": sec, "rf_sum": 0.0, "cnt": 0})
                st["rf_sum"] += signed_rf
                st["cnt"] += 1

        bar_scores.sort(key=lambda x: x[1], reverse=True)
        for sym, _ in bar_scores[:10]:
            streak_counts[sym] = streak_counts.get(sym, 0) + 1

        sent_dial = round(bull_cnt / max(1, bull_cnt + bear_cnt) * 100.0, 1)
        sec_scope = [
            {"sector": st["sector"], "r_factor": round(st["rf_sum"] / max(1, st["cnt"]), 2)}
            for st in sec_stats.values()
            if st["cnt"] >= 2
        ]
        bullish_secs = sorted([s for s in sec_scope if s["r_factor"] >= 0], key=lambda x: x["r_factor"], reverse=True)
        bearish_secs = sorted([s for s in sec_scope if s["r_factor"] < 0], key=lambda x: x["r_factor"])

        bar_tf_ctx[t] = {
            "sentimental_dial": sent_dial,
            "top2_bullish_sectors": [s["sector"] for s in bullish_secs[:2]],
            "top2_bearish_sectors": [s["sector"] for s in bearish_secs[:2]],
            "bearish_sectors": [s["sector"] for s in bearish_secs],
            "rf_map": bar_rf_map,
            "streak_snapshot": dict(streak_counts),
        }

    def _eval_opt_liquidity_badge(oc_payload: dict[str, Any] | None, direction: str) -> tuple[bool, str]:
        """Evaluate ATM option OI & Bid-Ask spread % from cached live Dhan option chain snapshot."""
        if not oc_payload or oc_payload.get("source") not in ("DHAN_LIVE", "ANGEL_LIVE"):
            return True, ""
        is_long = direction == "LONG"
        oi = int(oc_payload.get("atm_ce_oi" if is_long else "atm_pe_oi") or 0)
        spr = oc_payload.get("atm_ce_spread_pct" if is_long else "atm_pe_spread_pct")
        if oi >= 100_000:
            oi_str = f"{oi / 100_000:.1f}L"
        elif oi >= 1_000:
            oi_str = f"{oi // 1_000}k"
        else:
            oi_str = str(oi)

        if oi < 50_000:
            return False, f"⚠️ Thin OI ({oi_str})"
        if spr is not None and float(spr) > 1.2:
            return False, f"⚠️ Wide Spread ({float(spr):.1f}%)"
        spr_part = f" | Spr {float(spr):.1f}%" if spr is not None else ""
        return True, f"✅ Liquid (OI {oi_str}{spr_part})"


    # Load cached live option chain liquidity & bid-ask spread snapshots for today (zero API latency)
    oc_liq_map: dict[str, dict[str, Any]] = {}
    try:
        with db.connect() as conn_oc:
            rows_oc = conn_oc.execute(
                "SELECT symbol, payload_json FROM option_chain_snapshots WHERE trade_date = ?",
                (trade_date_str,),
            ).fetchall()
        for r_oc in rows_oc:
            try:
                oc_liq_map[str(r_oc["symbol"]).upper()] = json.loads(r_oc["payload_json"] or "{}")
            except Exception:
                pass
    except Exception:
        pass

    taken: dict[str, dict[str, Any]] = {}
    for sym in symbols:
        full_df = sym_dfs.get(sym)
        if full_df is None or len(full_df) < 2:
            continue
        levels = get_htf_liquidity_levels(sym, d_obj)
        if not levels:
            continue

        cam_r4 = float(levels.get("camarilla_r4") or 0.0)
        cam_s4 = float(levels.get("camarilla_s4") or 0.0)
        is_r4_conf = bool(levels.get("is_r4_confluent", False))
        is_s4_conf = bool(levels.get("is_s4_confluent", False))
        max_ce = float(levels.get("max_call_oi") or 0.0)
        max_pe = float(levels.get("max_put_oi") or 0.0)

        pdh_p = float(levels.get("daily_bsl") or 0.0)
        pdl_p = float(levels.get("daily_ssl") or 0.0)
        cam_r3 = float(levels.get("camarilla_r3") or 0.0)
        cam_s3 = float(levels.get("camarilla_s3") or 0.0)
        pdc_p = ((cam_r3 + cam_s3) / 2.0) if (cam_r3 > 0 and cam_s3 > 0) else ((pdh_p + pdl_p) / 2.0)
        std_p = (pdh_p + pdl_p + pdc_p) / 3.0 if (pdh_p > 0 and pdl_p > 0) else 0.0
        std_r2 = std_p + (pdh_p - pdl_p) if std_p > 0 else 0.0
        std_s2 = std_p - (pdh_p - pdl_p) if std_p > 0 else 0.0
        cam_r2 = pdc_p + (pdh_p - pdl_p) * 1.1 / 6.0 if (pdh_p > 0 and pdl_p > 0) else 0.0
        cam_s2 = pdc_p - (pdh_p - pdl_p) * 1.1 / 6.0 if (pdh_p > 0 and pdl_p > 0) else 0.0
        gap_pr2 = abs(cam_r2 - std_p) / std_p * 100.0 if (std_p > 0 and cam_r2 > 0) else 99.0
        gap_ps2 = abs(std_p - cam_s2) / std_p * 100.0 if (std_p > 0 and cam_s2 > 0) else 99.0
        room_r2_r4 = (cam_r4 - cam_r2) / cam_r2 * 100.0 if (cam_r4 > 0 and cam_r2 > 0) else 0.0
        room_s2_s4 = (cam_s2 - cam_s4) / cam_s2 * 100.0 if (cam_s4 > 0 and cam_s2 > 0) else 0.0
        span_l = (cam_r4 - min(std_p, cam_r2)) / std_p * 100.0 if (std_p > 0 and cam_r4 > 0 and cam_r2 > 0) else 99.0
        span_s = (max(std_p, cam_s2) - cam_s4) / std_p * 100.0 if (std_p > 0 and cam_s4 > 0 and cam_s2 > 0) else 99.0

        b0_hi = float(full_df.iloc[0]["high"])
        b0_lo = float(full_df.iloc[0]["low"])
        min_day_vol = float(full_df["volume"].iloc[:3].min()) if len(full_df) >= 3 else float("inf")
        pct_930 = ((float(full_df.iloc[2]["close"]) - pdc_p) / pdc_p * 100.0) if (len(full_df) >= 3 and pdc_p > 0) else 0.0
        o0_lvp = float(full_df.iloc[0]["open"])
        pct_open_930 = ((float(full_df.iloc[2]["close"]) - o0_lvp) / o0_lvp * 100.0) if (len(full_df) >= 3 and o0_lvp > 0) else 0.0
        max_l_930 = max(pct_930, pct_open_930)
        min_s_930 = min(pct_930, pct_open_930)
        d_ema20 = float(levels.get("daily_ema20") or 0.0)
        d_trend = int(levels.get("daily_trend") or 0)
        t1_pos = ((pdc_p - pdl_p) / max(0.01, pdh_p - pdl_p)) if (pdh_p > pdl_p and pdc_p > 0) else 0.5
        lvp_daily_long_ok = (d_trend >= 0) and (d_ema20 <= 0 or pdc_p > d_ema20) and (t1_pos >= 0.40)
        lvp_daily_short_ok = (d_trend <= 0) and (d_ema20 <= 0 or pdc_p < d_ema20) and (t1_pos <= 0.60)
        lvp_bias = (
            "LONG" if (lvp_daily_long_ok and 0.80 <= max_l_930 < 2.5 and abs(pct_open_930) < 2.5)
            else ("SHORT" if (lvp_daily_short_ok and -2.5 < min_s_930 <= -0.80 and abs(pct_open_930) < 2.5) else None)
        )
        pending_lvp = None  # (entry, sl, vwap_ok)
        if lvp_bias and len(full_df) >= 3:
            b2 = full_df.iloc[2]
            c2_, o2_, h2_, l2_, v2_ = float(b2["close"]), float(b2["open"]), float(b2["high"]), float(b2["low"]), float(b2["volume"])
            df3 = full_df.iloc[:3]
            cv3 = df3["volume"].cumsum()
            cvp3 = (df3["volume"] * (df3["high"] + df3["low"] + df3["close"]) / 3.0).cumsum()
            cw2_ = float((cvp3 / cv3.replace(0, 1.0)).iloc[2])
            is_opp2 = (c2_ < o2_) if lvp_bias == "LONG" else (c2_ > o2_)
            qr2 = (h2_ - l2_) / max(0.01, c2_) * 100.0
            if 0 < v2_ <= min_day_vol and is_opp2 and qr2 <= 1.0:
                pending_lvp = (
                    h2_ if lvp_bias == "LONG" else l2_,
                    l2_ if lvp_bias == "LONG" else h2_,
                    (c2_ >= cw2_ * 0.998) if lvp_bias == "LONG" else (c2_ <= cw2_ * 1.002),
                    v2_,
                )
        cand_setups_seen: dict[str, list[str]] = {}

        max_bar = min(16, len(full_df))
        for t in range(1, max_bar):
            sub_df = full_df.iloc[: t + 1].copy()
            cv = sub_df["volume"].cumsum()
            cvp = (sub_df["volume"] * (sub_df["high"] + sub_df["low"] + sub_df["close"]) / 3.0).cumsum()
            sub_df["vwap"] = (cvp / cv.replace(0, 1.0)).round(2)
            bar, prev = sub_df.iloc[t], sub_df.iloc[t - 1]
            c, o, h, l = float(bar["close"]), float(bar["open"]), float(bar["high"]), float(bar["low"])
            if c < 100.0:
                continue

            cw, pw = float(bar["vwap"]), float(prev["vwap"])
            atr14 = max(0.1, float((sub_df["high"].iloc[max(0, t - 14) : t + 1] - sub_df["low"].iloc[max(0, t - 14) : t + 1]).mean()))
            rng = max(0.05, h - l)
            tf_t = bar_tf_ctx.get(t, {})
            sym_rf = float(tf_t.get("rf_map", {}).get(sym, 0.0))

            # Bar-0 & VWAP Trend-Reversion Guard: if 3-bar morning drive fails (breaks Bar-0 extreme OR closes across VWAP), cancel LVP bias
            if lvp_bias == "LONG" and t >= 3 and (l < b0_lo or c < cw):
                lvp_bias = None
                pending_lvp = None
            elif lvp_bias == "SHORT" and t >= 3 and (h > b0_hi or c > cw):
                lvp_bias = None
                pending_lvp = None

            # Check Lowest-Vol Pullback (09:30 - 09:45 IST, t = 3..6)
            lvp_hit: tuple[str, str, float, float] | None = None
            if lvp_bias and 3 <= t <= 6:
                if pending_lvp is not None:
                    pe, psl, p_vwap_ok, pb_vol = pending_lvp
                    risk_p = abs(pe - psl) / pe * 100.0 if pe > 0 else 0.0
                    lvp_ext_open = abs(pe - o0_lvp) / o0_lvp * 100.0 if o0_lvp > 0 else 0.0
                    lvp_ext_pdc = abs(pe - pdc_p) / pdc_p * 100.0 if pdc_p > 0 else 0.0
                    vol_expand_ok = float(bar["volume"]) >= pb_vol * 1.15
                    trig_lvp = ((c > pe and l > psl and c > cw and c > o) if lvp_bias == "LONG" else (c < pe and h < psl and c < cw and c < o))
                    pdc_ok_lvp = True if allow_gap_over_3pct else (lvp_ext_pdc < 3.0)
                    if trig_lvp and vol_expand_ok and p_vwap_ok and (0.12 <= risk_p <= 1.00) and lvp_ext_open < 2.8 and pdc_ok_lvp:
                        oi_block = (
                            (max_ce > 0 and pe < max_ce and (max_ce - pe) / pe < 0.004)
                            if lvp_bias == "LONG"
                            else (max_pe > 0 and pe > max_pe and (pe - max_pe) / pe < 0.004)
                        )
                        if not oi_block:
                            lvp_hit = (lvp_bias, "Lowest-Vol Pullback", round(c, 2), round(psl, 2))
                        pending_lvp = None
                bar_v = float(bar["volume"])
                if 0 < bar_v < min_day_vol:
                    min_day_vol = bar_v
                    is_opp = (c < o) if lvp_bias == "LONG" else (c > o)
                    if is_opp and ((h - l) / max(0.01, c) * 100.0 <= 0.70):
                        ent_lvp = h if lvp_bias == "LONG" else l
                        sl_lvp = l if lvp_bias == "LONG" else h
                        vw_ok_lvp = (c > cw) if lvp_bias == "LONG" else (c < cw)
                        pending_lvp = (ent_lvp, sl_lvp, vw_ok_lvp, bar_v)

            # Standard pivot/OI/staircase setups remain strictly <= 10:15 IST (t <= 12) and c >= min_ltp
            if (t > 12 or c < min_ltp) and lvp_hit is None:
                continue
            ov_l = (c - float(sub_df["low"].min())) > max(1.5 * atr14, c * 0.035)
            ov_s = (float(sub_df["high"].max()) - c) > max(1.5 * atr14, c * 0.035)
            ov_pivot_l = ((c - float(sub_df["low"].min())) / max(0.01, c)) >= 0.022
            ov_pivot_s = ((float(sub_df["high"].max()) - c) / max(0.01, c)) >= 0.022

            vwap_s = sub_df["vwap"].astype(float)
            p_from_below = bool(std_p > 0 and float(vwap_s.min()) <= std_p * 1.003)
            p_from_above = bool(std_p > 0 and float(vwap_s.max()) >= std_p * 0.997)

            o0 = float(sub_df.iloc[0]["open"])
            c0 = float(sub_df.iloc[0]["close"])
            up_wick = (h - max(o, c)) / rng
            dn_wick = (min(o, c) - l) / rng
            avg_bar_v = max(1.0, float(sub_df["volume"].iloc[:t].mean()))
            bar_vol_r = float(bar["volume"]) / avg_bar_v
            dead_cat_l = bool(c0 < o0 * 0.995)
            dead_cat_s = bool(c0 > o0 * 1.005)
            hold_vol_ok = bool(sym_rf >= 1.25 or bar_vol_r >= 1.5)
            capped_ce = bool(max_ce > 0 and max_ce * 0.990 <= c <= max_ce * 1.003)
            capped_pe = bool(max_pe > 0 and max_pe * 0.997 <= c <= max_pe * 1.010)

            fresh_r4 = bool(t >= 2 and is_r4_conf and cam_r4 > 0 and pw <= cam_r4 < cw and c >= cam_r4 and up_wick < 0.45 and not ov_pivot_l)
            fresh_s4 = bool(t >= 2 and is_s4_conf and cam_s4 > 0 and pw >= cam_s4 > cw and c <= cam_s4 and dn_wick < 0.45 and not ov_pivot_s)
            top_l, bot_l = max(std_p, cam_r2), min(std_p, cam_r2)
            top_s, bot_s = max(std_p, cam_s2), min(std_p, cam_s2)
            pivot_lp_l = bool(t >= 2 and std_p > 0 and cam_r2 > 0 and gap_pr2 <= 0.25 and room_r2_r4 >= 0.70 and float(vwap_s.min()) <= bot_l * 1.001 and pw <= top_l < cw and c >= top_l and c > o and not ov_pivot_l and up_wick < 0.35 and (sym_rf >= 1.5 or bar_vol_r >= 2.0))
            pivot_lp_s = bool(t >= 2 and std_p > 0 and cam_s2 > 0 and gap_ps2 <= 0.25 and room_s2_s4 >= 0.70 and float(vwap_s.max()) >= top_s * 0.999 and pw >= bot_s > cw and c <= bot_s and c < o and not ov_pivot_s and dn_wick < 0.35 and (sym_rf >= 1.5 or bar_vol_r >= 2.0))
            cluster_bo_l = bool(t >= 2 and std_p > 0 and cam_r4 > 0 and span_l <= 1.25 and pw <= cam_r4 < cw and c >= cam_r4 and c > o and not ov_pivot_l and up_wick < 0.35 and (sym_rf >= 1.5 or bar_vol_r >= 2.0))
            cluster_bo_s = bool(t >= 2 and std_p > 0 and cam_s4 > 0 and span_s <= 1.25 and pw >= cam_s4 > cw and c <= cam_s4 and c < o and not ov_pivot_s and dn_wick < 0.35 and (sym_rf >= 1.5 or bar_vol_r >= 2.0))
            p_to_r2 = bool(t >= 2 and std_p > 0 and cam_r2 > std_p and p_from_below and pw <= cam_r2 < cw and c >= cam_r2 and c > o and not ov_pivot_l)
            p_to_s2 = bool(t >= 2 and std_p > 0 and cam_s2 < std_p and p_from_above and pw >= cam_s2 > cw and c <= cam_s2 and c < o and not ov_pivot_s)
            hold_r4 = bool(is_r4_conf and cam_r4 > 0 and cw > cam_r4 and c >= cam_r4 and c > o and not ov_l and hold_vol_ok and up_wick < 0.38 and not dead_cat_l and not capped_ce)
            hold_s4 = bool(is_s4_conf and cam_s4 > 0 and cw < cam_s4 and c <= cam_s4 and c < o and not ov_s and hold_vol_ok and dn_wick < 0.38 and not dead_cat_s and not capped_pe)
            ce_def = bool(max_ce > 0 and abs(h - max_ce) / max_ce <= 0.006 and (c < o or (h - max(o, c)) / rng >= 0.40) and c <= cw * 1.001)
            pe_def = bool(max_pe > 0 and abs(l - max_pe) / max_pe <= 0.006 and (c > o or (min(o, c) - l) / rng >= 0.40) and c >= cw * 0.999)
            ce_sqz = bool(max_ce > 0 and c >= max_ce and (c - max_ce) / max_ce <= 0.015 and c > o and c > cw)
            pe_sqz = bool(max_pe > 0 and c <= max_pe and (max_pe - c) / max_pe <= 0.015 and c < o and c < cw)

            # Early One-Way Staircase & Contraction BO triggers (09:25 - 10:00 IST)
            cum_hi = float(sub_df["high"].max())
            cum_lo = float(sub_df["low"].min())
            stair_val = abs(c - o0) / max(0.1, cum_hi - cum_lo) if o0 > 0 else 0.0
            od_l = bool(t == 1 and (o - l) <= 0.15 * rng and c > o and sym_rf >= 2.0 and stair_val >= 0.85 and bar_vol_r >= 1.5)
            od_s = bool(t == 1 and (h - o) <= 0.15 * rng and c < o and sym_rf >= 2.0 and stair_val >= 0.85 and bar_vol_r >= 1.5)
            base_lo = float(sub_df["low"].iloc[:3].min()) if t >= 2 else cum_lo
            base_hi = float(sub_df["high"].iloc[:3].max()) if t >= 2 else cum_hi
            base_hold_l = bool(t >= 2 and cum_lo >= base_lo * 0.999 and c > o0)
            base_hold_s = bool(t >= 2 and cum_hi <= base_hi * 1.001 and c < o0)
            contr_bo_l = False
            contr_bo_s = False
            if t >= 3:
                pr_rng = float((sub_df["high"].iloc[t - 3 : t] - sub_df["low"].iloc[t - 3 : t]).mean())
                contr_bo_l = bool(rng >= 1.6 * max(0.05, pr_rng) and c > o and c > cw)
                contr_bo_s = bool(rng >= 1.6 * max(0.05, pr_rng) and c < o and c < cw)
            stair_l = bool(t >= 2 and stair_val >= 0.85 and sym_rf >= 2.0 and base_hold_l and c > cw and c > o and not ov_l)
            stair_s = bool(t >= 2 and stair_val >= 0.85 and sym_rf >= 2.0 and base_hold_s and c < cw and c < o and not ov_s)

            bar_rng_pct = (h - l) / max(0.01, o) * 100.0
            move_open_pct = abs(c - o0) / max(0.01, o0) * 100.0
            move_pdc_pct = (abs(c - pdc_p) / max(0.01, pdc_p) * 100.0) if pdc_p > 0 else 0.0
            chasing_extended = bool(bar_rng_pct >= 1.5 or move_open_pct >= 2.5 or (not allow_gap_over_3pct and move_pdc_pct >= 3.0))

            cands: list[tuple[str, str, float | None, float | None]] = []
            if c >= min_ltp and not chasing_extended and t <= 12 and (ce_sqz or pe_def or od_l or stair_l or (contr_bo_l and base_hold_l and sym_rf >= 1.5)):
                tt = (
                    "Call Wall Squeeze" if ce_sqz
                    else ("Put Wall Defense" if pe_def
                    else ("5M Open-Drive" if od_l
                    else ("Early Staircase Momentum" if stair_l
                    else "Contraction Breakout")))
                )
                cands.append(("LONG", tt, None, None))
            if c >= min_ltp and not chasing_extended and t <= 12 and (pe_sqz or ce_def or od_s or stair_s or (contr_bo_s and base_hold_s and sym_rf >= 1.5)):
                tt = (
                    "Put Wall Squeeze" if pe_sqz
                    else ("Call Wall Defense" if ce_def
                    else ("5M Open-Drive" if od_s
                    else ("Early Staircase Momentum" if stair_s
                    else "Contraction Breakout")))
                )
                cands.append(("SHORT", tt, None, None))
            if lvp_hit is not None:
                cands.append((lvp_hit[0], lvp_hit[1], lvp_hit[2], lvp_hit[3]))

            mb = {
                "green_open_pct": mb_green_open,
                "sentimental_dial": tf_t.get("sentimental_dial", mb_green_open),
                "stock_sector": _SECTOR_MAP.get(sym, "OTHERS"),
                "top2_bullish_sectors": tf_t.get("top2_bullish_sectors", []),
                "top2_bearish_sectors": tf_t.get("top2_bearish_sectors", []),
                "bearish_sectors": tf_t.get("bearish_sectors", []),
                "r_factor": sym_rf,
                "rfactor_streak": int(tf_t.get("streak_snapshot", {}).get(sym, 0)),
            }

            for direction, tt, ov_entry, ov_sl in cands:
                key = f"{sym}_{direction}"
                stack = cand_setups_seen.setdefault(key, [])
                is_new_stack_item = tt not in stack
                if is_new_stack_item:
                    stack.append(tt)

                if key in taken:
                    if is_new_stack_item and len(stack) >= 2:
                        ex = taken[key]
                        base_sc = int(ex.get("_base_score", ex.get("ai_score", 70)))
                        stack_bonus = 12 if len(stack) >= 3 else 8
                        new_sc = min(99, base_sc + stack_bonus)
                        ex["ai_score"] = new_sc
                        ex["ai_grade"] = "A+" if new_sc >= 80 else ("A" if new_sc >= 70 else "B")
                        ex["setup_count"] = len(stack)
                        ex["setup_stack"] = list(stack)
                        ex["setup_name"] = f"{stack[0]} (+{len(stack)-1}x)"
                        ex["is_lvp"] = ("Lowest-Vol Pullback" in stack)
                        ex["is_option_buyer_sniper"] = _is_option_buyer_sniper(
                            float(ex.get("ml_prob", 0.0)), stack, direction, str(levels.get("htf_trend_label") or "")
                        )
                        drvs = [d for d in (ex.get("ai_drivers") or []) if not str(d).startswith("🔥 ") or "Multi-Setup Confluence" not in str(d)]
                        drvs.insert(0, f"🔥 {len(stack)}x Multi-Setup Confluence ({', '.join(stack)}) (+{stack_bonus})")
                        ex["ai_drivers"] = drvs
                    continue

                ent_px = ov_entry if ov_entry is not None else c
                wall_px = (h if direction == "LONG" else l) if tt == "Lowest-Vol Pullback" else ent_px
                room_req = 0.50 if tt == "Lowest-Vol Pullback" else 0.80
                if _has_htf_wall_ahead(levels, direction, wall_px, min_room_pct=room_req):
                    continue
                ai_res = score_setup_confluence(sub_df, t, levels, direction, mb)
                base_sc = int(ai_res["confluence_score"])
                stack_bonus = (12 if len(stack) >= 3 else (8 if len(stack) == 2 else 0))
                sc = min(99, base_sc + stack_bonus)
                if sc < min_score and tt != "Lowest-Vol Pullback":
                    continue
                drvs_list = list(ai_res["key_drivers"])
                if len(stack) >= 2:
                    drvs_list.insert(0, f"🔥 {len(stack)}x Multi-Setup Confluence ({', '.join(stack)}) (+{stack_bonus})")
                grade_eff = "A+" if sc >= 80 else ("A" if sc >= 70 else ai_res["confidence_grade"])

                bar_ts = int(bar["ts"])
                t_str = datetime.datetime.fromtimestamp(bar_ts, tz=tz_ist).strftime("%H:%M IST")
                if ov_sl is not None:
                    sl_px = ov_sl
                else:
                    sl_px = round(min(c * 0.992, l * 0.998), 2) if direction == "LONG" else round(max(c * 1.008, h * 1.002), 2)
                risk_pts = round(abs(ent_px - sl_px), 2)
                if ov_entry is not None and ov_sl is not None:
                    tp_px = round(ent_px + 2.0 * risk_pts, 2) if direction == "LONG" else round(ent_px - 2.0 * risk_pts, 2)
                else:
                    tp_px = round(ent_px * 1.020, 2) if direction == "LONG" else round(ent_px * 0.980, 2)
                reward_pts = round(abs(tp_px - ent_px), 2)
                rr_str = f"1:{round(reward_pts / max(0.1, risk_pts), 1)}"

                out_lbl, out_bdg = _eval_ai_forward_outcome(full_df, bar_ts, direction, ent_px, sl_px)

                disp_time, disp_ts = t_str, bar_ts
                seen_time_str = ""
                if is_live_today:
                    fs_key = (sym, direction)
                    if fs_key in first_seen_map:
                        fs_ts, fs_str = first_seen_map[fs_key]
                    else:
                        fs_ts = bar_ts if (now_ts - bar_ts <= 360) else now_ts
                        fs_str = datetime.datetime.fromtimestamp(fs_ts, tz=tz_ist).strftime("%H:%M IST")
                        first_seen_map[fs_key] = (fs_ts, fs_str)
                        try:
                            with db.connect() as conn_fs:
                                conn_fs.execute(
                                    "INSERT OR IGNORE INTO ai_first_seen (trade_date, symbol, direction, first_seen_ts, first_seen_str) VALUES (?, ?, ?, ?, ?)",
                                    (trade_date_str, sym, direction, fs_ts, fs_str),
                                )
                                conn_fs.commit()
                        except Exception:
                            pass
                    if abs(fs_ts - bar_ts) > 360:
                        seen_time_str = fs_str

                opt_liq_ok, opt_liq_badge = _eval_opt_liquidity_badge(oc_liq_map.get(sym), direction)

                taken[key] = {
                    "symbol": sym,
                    "direction": direction,
                    "setup_name": f"{stack[0]} (+{len(stack)-1}x)" if len(stack) >= 2 else tt,
                    "setup_count": len(stack),
                    "setup_stack": list(stack),
                    "trigger_time": disp_time,
                    "seen_time": seen_time_str,
                    "epoch_ts": disp_ts,
                    "entry_price": round(ent_px, 2),
                    "level_price": round(ent_px, 2),
                    "stop_loss": sl_px,
                    "risk_pts": risk_pts,
                    "target_price": tp_px,
                    "reward_pts": reward_pts,
                    "rr_ratio": rr_str,
                    "ai_score": sc,
                    "ml_prob": float(ai_res.get("ml_prob", 0.0)),
                    "_base_score": base_sc,
                    "ai_grade": grade_eff,
                    "is_lvp": ("Lowest-Vol Pullback" in stack),
                    "is_option_buyer_sniper": _is_option_buyer_sniper(
                        float(ai_res.get("ml_prob", 0.0)), stack, direction, str(levels.get("htf_trend_label") or "")
                    ),
                    "ai_verdict": ai_res["verdict"],
                    "ai_drivers": drvs_list,
                    "t1_location_state": ai_res.get("t1_location_state", ""),
                    "t1_location_summary": ai_res.get("t1_location_summary", ""),
                    "air_pocket_headroom_pct": ai_res.get("air_pocket_headroom_pct", 0.0),
                    "m5_archetype": ai_res.get("m5_archetype", ""),
                    "oi_badge": ai_res.get("oi_badge", ""),
                    "opt_liquidity_ok": opt_liq_ok,
                    "opt_liquidity_badge": opt_liq_badge,
                    "candle_pattern": identify_candle_pattern(bar, prev),
                    "outcome_label": out_lbl,
                    "outcome_badge": out_bdg,
                    "sector": ai_res.get("sector", _SECTOR_MAP.get(sym, "OTHERS")),
                    "staircase": ai_res.get("staircase", 0.0),
                    "r_factor": ai_res.get("r_factor", 0.0),
                    "rfactor_streak": ai_res.get("rfactor_streak", 0),
                    "sentimental_dial": ai_res.get("sentimental_dial", 50.0),
                    "is_leading_sector": ai_res.get("is_leading_sector", False),
                    "is_lagging_sector": ai_res.get("is_lagging_sector", False),
                    "is_best_of_day": ai_res.get("is_best_of_day", False),
                }
                if (sym, direction) not in persisted_map:
                    persisted_map[(sym, direction)] = (bar_ts, dict(taken[key]))
                    try:
                        with db.connect() as conn_p:
                            conn_p.execute(
                                "INSERT OR IGNORE INTO ai_triggered_setups (trade_date, symbol, direction, bar_ts, payload_json) VALUES (?, ?, ?, ?, ?)",
                                (trade_date_str, sym, direction, bar_ts, json.dumps(taken[key])),
                            )
                            conn_p.commit()
                    except Exception:
                        pass

    # Preserve all previously triggered entries for audit trail & refresh their live outcome
    for (p_sym, p_dir), (p_bar_ts, p_item) in persisted_map.items():
        p_key = f"{p_sym}_{p_dir}"
        if p_key not in taken:
            item_copy = dict(p_item)
            ol, ob = _eval_ai_forward_outcome(sym_dfs.get(p_sym), p_bar_ts, p_dir, float(item_copy.get("entry_price", 0)), float(item_copy.get("stop_loss", 0)))
            item_copy["outcome_label"] = ol
            item_copy["outcome_badge"] = ob
            p_liq_ok, p_liq_bdg = _eval_opt_liquidity_badge(oc_liq_map.get(p_sym), p_dir)
            if p_liq_bdg:
                item_copy["opt_liquidity_ok"] = p_liq_ok
                item_copy["opt_liquidity_badge"] = p_liq_bdg
            taken[p_key] = item_copy

    # All setups (including WATCH_ONLY / LOW_CONVICTION_SUPPRESS) are persisted in ai_triggered_setups DB;
    # return ONLY confirmed, non-OI-conflicting setups to the UI.
    from app.market_recorder import filter_oi_conflicts
    res = sorted(
        filter_oi_conflicts(
            [x for x in taken.values() if x.get("ai_verdict") not in ("WATCH_ONLY", "LOW_CONVICTION_SUPPRESS")],
            trade_date_str,
        ),
        key=lambda x: (-int(x.get("is_best_of_day", False)), -x["ai_score"], -x["epoch_ts"]),
    )
    _AI_SNIPER_CACHE[trade_date_str] = (time.time(), res)
    return res
