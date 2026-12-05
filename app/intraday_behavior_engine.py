from __future__ import annotations

import math
from typing import Any
import pandas as pd
import numpy as np

def analyze_5m_morning_behavior(
    df_5m: pd.DataFrame,
    levels: dict[str, float],
    direction: str = "BULL"
) -> dict[str, Any]:
    """
    Analyze 5-minute intraday candle footprints from 09:15 to 10:30 IST.
    Returns quantitative scores for the 4 archetypes:
    1. archetype_open_drive (0 to 1)
    2. archetype_spring_absorption (0 to 1)
    3. archetype_vwap_hold (0 to 1)
    4. archetype_breakout_shelf (0 to 1)
    """
    if len(df_5m) == 0:
        return {
            "best_archetype": "NONE",
            "archetype_open_drive": 0.0,
            "archetype_spring_absorption": 0.0,
            "archetype_vwap_hold": 0.0,
            "archetype_breakout_shelf": 0.0,
            "morning_rvol": 1.0,
            "vwap_respect_pct": 50.0,
        }

    work = df_5m.copy().reset_index(drop=True)
    
    # Calculate intraday session VWAP
    work['cum_v'] = work['volume'].cumsum()
    work['cum_vp'] = (work['volume'] * ((work['high'] + work['low'] + work['close']) / 3.0)).cumsum()
    work['vwap'] = work['cum_vp'] / np.maximum(work['cum_v'], 1.0)
    
    # 20-period median volume
    vol_med = work['volume'].head(20).median()
    if vol_med <= 0:
        vol_med = 1.0

    pdh = levels.get("pdh", 0.0)
    pdl = levels.get("pdl", 0.0)
    pwh = levels.get("pwh", 0.0)
    pwl = levels.get("pwl", 0.0)
    round_mile = levels.get("round_milestone", 0.0)

    # 1. Evaluate Bar 1 (09:15 - 09:20 AM) for OPEN DRIVE
    b1 = work.iloc[0]
    b1_rng = b1['high'] - b1['low']
    od_score = 0.0
    if b1_rng > 0:
        b1_rvol = b1['volume'] / vol_med
        if direction == "BULL":
            lower_wick = (min(b1['open'], b1['close']) - b1['low']) / b1_rng
            is_green = b1['close'] > b1['open']
            body_ratio = abs(b1['close'] - b1['open']) / b1_rng
            if is_green and lower_wick <= 0.18 and body_ratio >= 0.60:
                od_score = min(1.0, 0.5 + 0.25 * min(b1_rvol / 2.0, 2.0))
        else: # BEAR
            upper_wick = (b1['high'] - max(b1['open'], b1['close'])) / b1_rng
            is_red = b1['close'] < b1['open']
            body_ratio = abs(b1['close'] - b1['open']) / b1_rng
            if is_red and upper_wick <= 0.18 and body_ratio >= 0.60:
                od_score = min(1.0, 0.5 + 0.25 * min(b1_rvol / 2.0, 2.0))

    # 2. Evaluate first 6 bars (09:15 - 09:45 AM) for SPRING / ABSORPTION AT KEY LEVEL
    spring_score = 0.0
    morning_bars = work.head(min(8, len(work)))
    for idx, row in morning_bars.iterrows():
        rng = row['high'] - row['low']
        if rng <= 0:
            continue
        bar_rvol = row['volume'] / vol_med
        
        if direction == "BULL":
            # Test PDL, PWL, or round milestone with bottom rejection wick (Hammer / Spring)
            wick_b = (min(row['open'], row['close']) - row['low']) / rng
            tested_level = (pdl > 0 and abs(row['low'] - pdl) / pdl <= 0.003) or \
                           (pwl > 0 and abs(row['low'] - pwl) / pwl <= 0.003) or \
                           (round_mile > 0 and abs(row['low'] - round_mile) / round_mile <= 0.003)
            if wick_b >= 0.35 and tested_level and row['close'] >= row['open'] * 0.999:
                s_calc = 0.5 + 0.25 * (wick_b / 0.5) + 0.25 * min(bar_rvol / 2.5, 1.0)
                spring_score = max(spring_score, min(1.0, s_calc))
        else: # BEAR
            # Test PDH, PWH, or round milestone with upper rejection wick (Shooting Star / Trap)
            wick_t = (row['high'] - max(row['open'], row['close'])) / rng
            tested_level = (pdh > 0 and abs(row['high'] - pdh) / pdh <= 0.003) or \
                           (pwh > 0 and abs(row['high'] - pwh) / pwh <= 0.003) or \
                           (round_mile > 0 and abs(row['high'] - round_mile) / round_mile <= 0.003)
            if wick_t >= 0.35 and tested_level and row['close'] <= row['open'] * 1.001:
                s_calc = 0.5 + 0.25 * (wick_t / 0.5) + 0.25 * min(bar_rvol / 2.5, 1.0)
                spring_score = max(spring_score, min(1.0, s_calc))

    # 3. Evaluate VWAP Hold & Respect
    if len(work) >= 3:
        bars_eval = work.iloc[2:min(12, len(work))]
        if direction == "BULL":
            vwap_holds = (bars_eval['close'] >= bars_eval['vwap'] * 0.998).sum()
        else:
            vwap_holds = (bars_eval['close'] <= bars_eval['vwap'] * 1.002).sum()
        vwap_respect_pct = round((vwap_holds / len(bars_eval)) * 100.0, 1)
        vwap_score = vwap_respect_pct / 100.0
    else:
        vwap_respect_pct = 50.0
        vwap_score = 0.5

    # 4. Breakout Shelf (Tightly compressed shelf, then displacement above PDH/PDL)
    breakout_score = 0.0
    if direction == "BULL" and pdh > 0:
        c_above = (work['close'] > pdh).sum()
        if c_above >= 2:
            breakout_score = min(1.0, 0.4 + 0.15 * c_above)
    elif direction == "BEAR" and pdl > 0:
        c_below = (work['close'] < pdl).sum()
        if c_below >= 2:
            breakout_score = min(1.0, 0.4 + 0.15 * c_below)

    # Determine best archetype
    scores = {
        "OPEN_DRIVE": od_score,
        "SPRING_ABSORPTION": spring_score,
        "VWAP_HOLD_BOUNCE": vwap_score,
        "BREAKOUT_SHELF": breakout_score,
    }
    best_arch = max(scores, key=scores.get)
    if scores[best_arch] < 0.45:
        best_arch = "CHOP_NO_CLEAR_TRIGGER"

    morning_rvol = round(work.head(6)['volume'].mean() / vol_med, 2)

    return {
        "best_archetype": best_arch,
        "archetype_open_drive": round(od_score, 2),
        "archetype_spring_absorption": round(spring_score, 2),
        "archetype_vwap_hold": round(vwap_score, 2),
        "archetype_breakout_shelf": round(breakout_score, 2),
        "morning_rvol": morning_rvol,
        "vwap_respect_pct": vwap_respect_pct,
    }
