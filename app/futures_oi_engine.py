"""
Futures Open Interest & 4-Quadrant Institutional Buildup Engine.
Tracks 5-minute candle-by-candle Futures Open Interest (FUTSTK) across the 216 F&O universe.
Classifies institutional activity into:
  1. LONG_BUILDUP   (Price UP, OI UP)   -> Fresh institutional buying/accumulation
  2. SHORT_COVERING (Price UP, OI DOWN) -> Trapped bears panic covering / short squeeze
  3. SHORT_BUILDUP  (Price DOWN, OI UP) -> Fresh institutional shorting/distribution
  4. LONG_UNWINDING (Price DOWN, OI DOWN)-> Longs cutting positions / liquidation
"""

import os
import sys
import json
import logging
import sqlite3
from pathlib import Path
from typing import Any
import pandas as pd
import numpy as np

logger = logging.getLogger("futures_oi_engine")

MAPPING_FILE = Path(__file__).resolve().parent.parent / "data" / "futstk_mapping.json"

_MAPPING_CACHE: dict[str, dict[str, Any]] | None = None


def get_futstk_mapping() -> dict[str, dict[str, Any]]:
    """Return dictionary mapping F&O underlying symbol to near-month FUTSTK contract details."""
    global _MAPPING_CACHE
    if _MAPPING_CACHE is not None:
        return _MAPPING_CACHE

    if MAPPING_FILE.exists():
        try:
            with open(MAPPING_FILE, "r", encoding="utf-8") as f:
                _MAPPING_CACHE = json.load(f)
                return _MAPPING_CACHE
        except Exception as e:
            logger.warning(f"Error loading {MAPPING_FILE}: {e}")

    _MAPPING_CACHE = {}
    return _MAPPING_CACHE


def classify_buildup(delta_price: float, delta_oi: float, min_oi_change: float = 100.0) -> str:
    """
    Classify 4-Quadrant Institutional Buildup based on Price & Open Interest changes.
    """
    if abs(delta_oi) < min_oi_change:
        return "NEUTRAL"

    if delta_price > 0:
        if delta_oi > 0:
            return "LONG_BUILDUP"
        else:
            return "SHORT_COVERING"
    elif delta_price < 0:
        if delta_oi > 0:
            return "SHORT_BUILDUP"
        else:
            return "LONG_UNWINDING"
    else:
        # Price unchanged
        return "LONG_BUILDUP" if delta_oi > 0 else "LONG_UNWINDING"


def analyze_futures_oi_at_bar(
    df5: pd.DataFrame,
    bar_idx: int,
    direction: str,
) -> dict[str, Any]:
    """
    Extract candle-by-candle Open Interest analytics and institutional buildup at bar_idx.
    
    Returns:
      - fut_oi: current candle OI
      - bar_delta_oi: change in OI from prev candle
      - bar_delta_oi_pct: % change in OI from prev candle
      - bar_buildup: LONG_BUILDUP | SHORT_COVERING | SHORT_BUILDUP | LONG_UNWINDING | NEUTRAL
      - session_delta_oi: change in OI from session open
      - session_delta_oi_pct: % change in OI from session open
      - dominant_buildup: most prevalent buildup in session so far
      - institutional_conviction: -1.0 to +1.0 net institutional direction
      - oi_confirmation: boolean whether OI supports the setup direction
      - oi_confluence_bonus: score adjustment (+15 to -20)
      - oi_badge: user-facing pill badge
      - oi_driver: driver narrative description
    """
    if df5.empty or bar_idx < 0 or bar_idx >= len(df5):
        return _empty_oi_result()

    if "oi" not in df5.columns:
        return _empty_oi_result()

    sub = df5.iloc[: bar_idx + 1].copy()
    oi_series = sub["oi"].fillna(0.0).astype(float)

    # Check if OI data is actually available (> 0)
    if oi_series.max() <= 0:
        return _empty_oi_result()

    curr_bar = sub.iloc[-1]
    prev_bar = sub.iloc[-2] if len(sub) > 1 else curr_bar

    curr_oi = float(curr_bar["oi"])
    prev_oi = float(prev_bar["oi"]) if float(prev_bar["oi"]) > 0 else curr_oi
    open_oi = float(sub.iloc[0]["oi"]) if float(sub.iloc[0]["oi"]) > 0 else curr_oi

    # Candle price & OI changes
    curr_c = float(curr_bar["close"])
    prev_c = float(prev_bar["close"])
    bar_delta_p = curr_c - prev_c
    bar_delta_oi = curr_oi - prev_oi
    bar_delta_oi_pct = round((bar_delta_oi / prev_oi) * 100, 2) if prev_oi > 0 else 0.0

    # Session price & OI changes
    open_c = float(sub.iloc[0]["open"])
    session_delta_p = curr_c - open_c
    session_delta_oi = curr_oi - open_oi
    session_delta_oi_pct = round((session_delta_oi / open_oi) * 100, 2) if open_oi > 0 else 0.0

    # Classify current candle buildup
    bar_buildup = classify_buildup(bar_delta_p, bar_delta_oi)

    # Classify session dominant buildup and cumulative flows
    buildup_counts = {"LONG_BUILDUP": 0, "SHORT_COVERING": 0, "SHORT_BUILDUP": 0, "LONG_UNWINDING": 0, "NEUTRAL": 0}
    buildup_vols = {"LONG_BUILDUP": 0.0, "SHORT_COVERING": 0.0, "SHORT_BUILDUP": 0.0, "LONG_UNWINDING": 0.0}

    # Consecutive streak of same buildup leading to bar_idx
    streak = 1
    for i in range(1, len(sub)):
        p_c = float(sub["close"].iloc[i]) - float(sub["close"].iloc[i - 1])
        o_c = float(sub["oi"].iloc[i]) - float(sub["oi"].iloc[i - 1])
        b_type = classify_buildup(p_c, o_c)
        buildup_counts[b_type] = buildup_counts.get(b_type, 0) + 1
        vol = float(sub["volume"].iloc[i]) if "volume" in sub.columns else 1.0
        if b_type in buildup_vols:
            buildup_vols[b_type] += vol

    # Consecutive streak at end
    for i in range(len(sub) - 1, 0, -1):
        p_c = float(sub["close"].iloc[i]) - float(sub["close"].iloc[i - 1])
        o_c = float(sub["oi"].iloc[i]) - float(sub["oi"].iloc[i - 1])
        if classify_buildup(p_c, o_c) == bar_buildup:
            streak += 1
        else:
            break

    # Dominant buildup by volume
    dominant_buildup = max(buildup_vols, key=lambda k: buildup_vols[k]) if any(buildup_vols.values()) else "NEUTRAL"

    # Institutional conviction: (Bullish Flow - Bearish Flow) / Total Flow
    bullish_vol = buildup_vols["LONG_BUILDUP"] + buildup_vols["SHORT_COVERING"]
    bearish_vol = buildup_vols["SHORT_BUILDUP"] + buildup_vols["LONG_UNWINDING"]
    total_flow_vol = max(1.0, bullish_vol + bearish_vol)
    institutional_conviction = round((bullish_vol - bearish_vol) / total_flow_vol, 2)

    # Alignment with setup direction
    is_long = (direction == "LONG")
    oi_confirmed = False
    oi_bonus = 0

    # Minimum threshold to qualify as institutional commitment rather than retail chop
    has_significant_oi = (abs(bar_delta_oi_pct) >= 0.20) or (abs(session_delta_oi_pct) >= 0.40)

    if is_long:
        if bar_buildup == "LONG_BUILDUP":
            if has_significant_oi:
                oi_confirmed = True
                oi_bonus = 15 if (bar_delta_oi_pct >= 0.5 or session_delta_oi_pct >= 1.0) else 10
            else:
                oi_confirmed = False
                oi_bonus = 2  # Sub-threshold / noise
        elif bar_buildup == "SHORT_COVERING":
            if has_significant_oi:
                oi_confirmed = True
                oi_bonus = 12 if (bar_delta_oi_pct <= -0.5 or session_delta_oi_pct <= -1.0) else 8
            else:
                oi_confirmed = False
                oi_bonus = 2
        elif bar_buildup == "SHORT_BUILDUP":
            # Institutional shorting into retail long
            oi_confirmed = False
            oi_bonus = -20
        elif bar_buildup == "LONG_UNWINDING":
            # Bulls abandoning ship
            oi_confirmed = False
            oi_bonus = -15
        else: # NEUTRAL
            if session_delta_oi_pct >= 0.8 and session_delta_p > 0:
                oi_confirmed = True
                oi_bonus = 6
    else:  # SHORT
        if bar_buildup == "SHORT_BUILDUP":
            if has_significant_oi:
                oi_confirmed = True
                oi_bonus = 15 if (bar_delta_oi_pct >= 0.5 or session_delta_oi_pct >= 1.0) else 10
            else:
                oi_confirmed = False
                oi_bonus = 2
        elif bar_buildup == "LONG_UNWINDING":
            if has_significant_oi:
                oi_confirmed = True
                oi_bonus = 12 if (bar_delta_oi_pct <= -0.5 or session_delta_oi_pct <= -1.0) else 8
            else:
                oi_confirmed = False
                oi_bonus = 2
        elif bar_buildup == "LONG_BUILDUP":
            # Institutions buying the dip; trapped short risk
            oi_confirmed = False
            oi_bonus = -20
        elif bar_buildup == "SHORT_COVERING":
            # Shorts panic covering
            oi_confirmed = False
            oi_bonus = -15
        else: # NEUTRAL
            if session_delta_oi_pct >= 0.8 and session_delta_p < 0:
                oi_confirmed = True
                oi_bonus = 6

    # UI Badges
    badge_map = {
        "LONG_BUILDUP": f"🟢 Long Buildup ({session_delta_oi_pct:+.1f}% OI)",
        "SHORT_COVERING": f"⚡ Short Squeeze ({session_delta_oi_pct:+.1f}% OI)",
        "SHORT_BUILDUP": f"🔴 Short Buildup ({session_delta_oi_pct:+.1f}% OI)",
        "LONG_UNWINDING": f"🔻 Long Unwinding ({session_delta_oi_pct:+.1f}% OI)",
        "NEUTRAL": "⚪ Neutral OI",
    }
    oi_badge = badge_map.get(bar_buildup, "⚪ Neutral OI")

    # Driver narrative
    driver_text = ""
    if bar_buildup == "LONG_BUILDUP":
        driver_text = f"Institutional Long Buildup (ΔOI {bar_delta_oi_pct:+.2f}%, Session {session_delta_oi_pct:+.1f}%) 🟢"
    elif bar_buildup == "SHORT_COVERING":
        driver_text = f"Aggressive Short Covering Squeeze (ΔOI {bar_delta_oi_pct:+.2f}%) ⚡"
    elif bar_buildup == "SHORT_BUILDUP":
        driver_text = f"Institutional Short Buildup (ΔOI {bar_delta_oi_pct:+.2f}%, Session {session_delta_oi_pct:+.1f}%) 🔴"
    elif bar_buildup == "LONG_UNWINDING":
        driver_text = f"Heavy Long Liquidation Unwinding (ΔOI {bar_delta_oi_pct:+.2f}%) 🔻"

    return {
        "fut_oi": curr_oi,
        "bar_delta_oi": bar_delta_oi,
        "bar_delta_oi_pct": bar_delta_oi_pct,
        "bar_buildup": bar_buildup,
        "session_delta_oi": session_delta_oi,
        "session_delta_oi_pct": session_delta_oi_pct,
        "dominant_buildup": dominant_buildup,
        "buildup_streak": streak,
        "institutional_conviction": institutional_conviction,
        "oi_confirmation": oi_confirmed,
        "oi_confluence_bonus": oi_bonus,
        "oi_badge": oi_badge,
        "oi_driver": driver_text,
    }


def _empty_oi_result() -> dict[str, Any]:
    return {
        "fut_oi": 0.0,
        "bar_delta_oi": 0.0,
        "bar_delta_oi_pct": 0.0,
        "bar_buildup": "NEUTRAL",
        "session_delta_oi": 0.0,
        "session_delta_oi_pct": 0.0,
        "dominant_buildup": "NEUTRAL",
        "buildup_streak": 0,
        "institutional_conviction": 0.0,
        "oi_confirmation": True,  # Neutral don't penalize
        "oi_confluence_bonus": 0,
        "oi_badge": "⚪ Neutral OI",
        "oi_driver": "",
    }
