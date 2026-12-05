from __future__ import annotations

import pandas as pd
import pytest

from app import ai_confluence_engine as ace


def _make_staircase_df(direction: str = "LONG", bars: int = 5, contraction_last: bool = True) -> pd.DataFrame:
    rows = []
    base_ts = 1764733500  # 09:15 IST approx
    px = 1000.0
    for i in range(bars):
        if direction == "LONG":
            step = 1.5 if i < bars - 1 else (5.0 if contraction_last else 1.5)
            o = px
            c = px + step
            h = c + 0.1
            l = o - 0.05
            px = c
        else:
            step = 1.5 if i < bars - 1 else (5.0 if contraction_last else 1.5)
            o = px
            c = px - step
            h = o + 0.05
            l = c - 0.1
            px = c
        rows.append(
            {
                "ts": base_ts + i * 300,
                "open": round(o, 2),
                "high": round(h, 2),
                "low": round(l, 2),
                "close": round(c, 2),
                "volume": 100000 if i < bars - 1 else 250000,
                "vwap": round((o + c) / 2.0, 2),
            }
        )
    return pd.DataFrame(rows)


def _dummy_levels() -> dict:
    return {
        "symbol": "FORTIS",
        "daily_bsl": 1020.0,
        "daily_ssl": 990.0,
        "weekly_bsl": 1050.0,
        "weekly_ssl": 970.0,
        "daily_trend": 1,
        "weekly_trend": 1,
        "camarilla_r4": 1005.0,
        "camarilla_s4": 995.0,
        "camarilla_r3": 1002.0,
        "camarilla_s3": 998.0,
    }


class _DummyModel:
    def predict_proba(self, X):
        import numpy as np
        return np.array([[0.35, 0.65]])


def test_sector_sentimental_gate_and_best_of_day(monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = {"model": _DummyModel(), "feature_names": list(ace.FEATURE_NAMES)}
    monkeypatch.setattr(ace, "get_confluence_model", lambda: bundle)

    df5 = _make_staircase_df("LONG", bars=5, contraction_last=True)
    levels = _dummy_levels()

    # 1. Leading sector LONG (PHARMA in top2) + Staircase >= 0.85 + RF >= 2.0
    res_lead = ace.score_setup_confluence(
        df5,
        4,
        levels,
        "LONG",
        {
            "green_open_pct": 38.0,
            "sentimental_dial": 38.0,
            "stock_sector": "PHARMA",
            "top2_bullish_sectors": ["PHARMA", "REALTY_CEM"],
            "bearish_sectors": ["CAP_GOODS", "IT"],
            "top2_bearish_sectors": ["CAP_GOODS", "IT"],
            "r_factor": 3.2,
            "rfactor_streak": 3,
        },
    )
    assert res_lead["is_leading_sector"] is True
    assert res_lead["staircase"] >= 0.85
    assert res_lead["is_contraction_bo"] is True
    assert res_lead["base_hold"] is True
    assert res_lead["confluence_score"] >= 75
    assert res_lead["is_best_of_day"] is True
    assert any("Leading Sector (PHARMA in Top 2 Bullish) (+12)" in d for d in res_lead["key_drivers"])

    # 2. Non-leading sector LONG when Sentimental Dial < 45% (e.g. VOLTAS in CAP_GOODS) -> -15 penalty
    res_trap = ace.score_setup_confluence(
        df5,
        4,
        levels,
        "LONG",
        {
            "green_open_pct": 38.0,
            "sentimental_dial": 38.0,
            "stock_sector": "CAP_GOODS",
            "top2_bullish_sectors": ["PHARMA", "REALTY_CEM"],
            "bearish_sectors": ["CAP_GOODS", "IT"],
            "top2_bearish_sectors": ["CAP_GOODS", "IT"],
            "r_factor": 1.2,
            "rfactor_streak": 0,
        },
    )
    assert res_trap["is_leading_sector"] is False
    assert res_trap["is_best_of_day"] is False
    assert any("Counter-Sentiment Trap" in d and "(-15)" in d for d in res_trap["key_drivers"])
    assert res_lead["confluence_score"] > res_trap["confluence_score"]


def test_short_bearish_sector_bonus_and_pattern_memory_hard_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    bundle = {"model": _DummyModel(), "feature_names": list(ace.FEATURE_NAMES)}
    monkeypatch.setattr(ace, "get_confluence_model", lambda: bundle)

    import app.walk_forward_learning_engine as wf
    monkeypatch.setattr(
        wf,
        "query_live_pattern_match",
        lambda **kwargs: {"sample_count": 25, "bullish_pct": 68.0, "bearish_pct": 32.0, "avg_move_pct": 0.8},
    )

    df5 = _make_staircase_df("SHORT", bars=5, contraction_last=True)
    levels = _dummy_levels()
    levels["daily_trend"] = -1
    levels["weekly_trend"] = -1

    res_short = ace.score_setup_confluence(
        df5,
        4,
        levels,
        "SHORT",
        {
            "green_open_pct": 35.0,
            "sentimental_dial": 35.0,
            "stock_sector": "CAP_GOODS",
            "top2_bullish_sectors": ["PHARMA", "REALTY_CEM"],
            "bearish_sectors": ["CAP_GOODS", "IT"],
            "top2_bearish_sectors": ["CAP_GOODS", "IT"],
            "r_factor": 2.5,
            "rfactor_streak": 2,
        },
    )
    # Bearish Sector + Dial < 45% bonus applied, but Pattern Memory 32% < 40% hard-caps at Grade B / WATCH_ONLY
    assert any("Bearish Sector + Dial Alignment" in d and "(+12)" in d for d in res_short["key_drivers"])
    assert any("Pattern Memory Trap" in d and "WATCH_ONLY" in d for d in res_short["key_drivers"])
    assert res_short["confidence_grade"] == "B"
    assert res_short["verdict"] == "WATCH_ONLY"
    assert res_short["confluence_score"] <= 69
    assert res_short["is_best_of_day"] is False
