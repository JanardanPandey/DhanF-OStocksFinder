from __future__ import annotations

import math
from typing import Any
import pandas as pd
import numpy as np

def classify_daily_closing_state(
    prev_close: float,
    prev_high: float,
    prev_low: float,
    prev_open: float,
    prev_volume: float,
    vol_avg20: float,
    atr14: float,
    levels: dict[str, float],
    direction: str = "BULL"
) -> dict[str, Any]:
    """
    Classify T-1 Daily Closing Location and Market Regime:
    State 1: GATE_S&R_TEST - Interacting directly with a structural boundary (PDH, PDL, S20, S50, Milestone) <= 0.6%
    State 2: AIR_POCKET_VACUUM - In No-Man's Land with >= 2.5% clear runway to next target
    State 3: DAY2_FOLLOW_THROUGH - T-1 was an explosive expansion day (> 1.5x ATR, strong volume)
    State 4: CONSOLIDATION_MID - Inside range, waiting for catalyst
    """
    if atr14 <= 0 or prev_close <= 0:
        return {
            "state": "CONSOLIDATION_MID",
            "state_code": 0,
            "dist_nearest_gate_pct": 99.0,
            "air_pocket_headroom_pct": 0.0,
            "is_at_gate": False,
            "is_air_pocket": False,
            "is_follow_through": False,
        }

    # Extract reference barriers
    pdh = levels.get("pdh", prev_high)
    pdl = levels.get("pdl", prev_low)
    pwh = levels.get("pwh", prev_high * 1.05)
    pwl = levels.get("pwl", prev_low * 0.95)
    s20 = levels.get("sma20", prev_close)
    round_mile = levels.get("round_milestone", prev_close)
    
    # Measure distances in %
    dist_pdh = (pdh - prev_close) / prev_close * 100.0
    dist_pdl = (prev_close - pdl) / prev_close * 100.0
    dist_pwh = (pwh - prev_close) / prev_close * 100.0
    dist_pwl = (prev_close - pwl) / prev_close * 100.0
    dist_s20 = abs(prev_close - s20) / prev_close * 100.0
    dist_mile = abs(prev_close - round_mile) / prev_close * 100.0

    # Nearest gate distance
    gate_candidates = [abs(dist_pdh), abs(dist_pdl), abs(dist_s20), dist_mile]
    dist_nearest_gate = min(gate_candidates) if gate_candidates else 99.0

    # Calculate headroom (distance to next obstacle in direction of trade)
    if direction == "BULL":
        headroom = min([d for d in [dist_pdh, dist_pwh, dist_mile] if d > 0.2] or [5.0])
    else:
        headroom = min([d for d in [dist_pdl, dist_pwl, dist_mile] if d > 0.2] or [5.0])

    # Check Day-2 Follow-Through condition
    t1_ret = (prev_close - prev_open) / prev_open * 100.0
    t1_rng = prev_high - prev_low
    t1_vol_surge = (prev_volume / vol_avg20) if vol_avg20 > 0 else 1.0
    
    is_follow_through = False
    if direction == "BULL" and t1_ret >= 1.5 and t1_rng >= 1.3 * atr14 and t1_vol_surge >= 1.3:
        is_follow_through = True
    elif direction == "BEAR" and t1_ret <= -1.5 and t1_rng >= 1.3 * atr14 and t1_vol_surge >= 1.3:
        is_follow_through = True

    # State decision tree
    is_at_gate = dist_nearest_gate <= 0.65
    is_air_pocket = (headroom >= 2.5) and (not is_at_gate)

    if is_follow_through:
        state = "DAY2_FOLLOW_THROUGH"
        state_code = 3
    elif is_at_gate:
        state = "GATE_S&R_TEST"
        state_code = 1
    elif is_air_pocket:
        state = "AIR_POCKET_VACUUM"
        state_code = 2
    else:
        state = "CONSOLIDATION_MID"
        state_code = 0

    return {
        "state": state,
        "state_code": state_code,
        "dist_nearest_gate_pct": round(dist_nearest_gate, 2),
        "air_pocket_headroom_pct": round(headroom, 2),
        "is_at_gate": is_at_gate,
        "is_air_pocket": is_air_pocket,
        "is_follow_through": is_follow_through,
    }
