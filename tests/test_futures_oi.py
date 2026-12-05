import pytest
import pandas as pd
from app.futures_oi_engine import classify_buildup, analyze_futures_oi_at_bar
from app.ai_confluence_engine import extract_360_features, score_setup_confluence

def test_classify_buildup_matrix():
    # Long Buildup: Price UP, OI UP
    assert classify_buildup(delta_price=5.0, delta_oi=1500.0) == "LONG_BUILDUP"
    # Short Covering: Price UP, OI DOWN
    assert classify_buildup(delta_price=3.5, delta_oi=-2500.0) == "SHORT_COVERING"
    # Short Buildup: Price DOWN, OI UP
    assert classify_buildup(delta_price=-4.2, delta_oi=3000.0) == "SHORT_BUILDUP"
    # Long Unwinding: Price DOWN, OI DOWN
    assert classify_buildup(delta_price=-2.0, delta_oi=-1200.0) == "LONG_UNWINDING"
    # Negligible OI change -> NEUTRAL
    assert classify_buildup(delta_price=2.0, delta_oi=50.0, min_oi_change=100.0) == "NEUTRAL"

def test_analyze_futures_oi_at_bar():
    # Construct synthetic 5m candles with price and OI
    data = {
        "ts": [1795578300 + i * 300 for i in range(5)],
        "open": [100.0, 101.0, 102.5, 104.0, 106.0],
        "high": [101.5, 103.0, 104.5, 106.5, 108.0],
        "low": [99.5, 100.8, 102.0, 103.8, 105.5],
        "close": [101.0, 102.5, 104.0, 106.0, 107.5],
        "volume": [10000, 12000, 15000, 18000, 22000],
        "oi": [100000.0, 102000.0, 105000.0, 109000.0, 114000.0],  # Steadily expanding OI (+14%)
        "vwap": [100.5, 101.8, 103.0, 104.8, 106.2]
    }
    df5 = pd.DataFrame(data)

    # Test LONG setup confirmation
    res_long = analyze_futures_oi_at_bar(df5, bar_idx=4, direction="LONG")
    assert res_long["bar_buildup"] == "LONG_BUILDUP"
    assert res_long["oi_confirmation"] is True
    assert res_long["oi_confluence_bonus"] > 0
    assert "Long Buildup" in res_long["oi_badge"]
    assert res_long["session_delta_oi_pct"] > 0

    # Test SHORT setup on the same bullish accumulation bar -> should be penalized!
    res_short = analyze_futures_oi_at_bar(df5, bar_idx=4, direction="SHORT")
    assert res_short["oi_confirmation"] is False
    assert res_short["oi_confluence_bonus"] < 0  # Severe penalty for counter-institutional shorting

def test_extract_360_features_includes_oi():
    data = {
        "ts": [1795578300 + i * 300 for i in range(5)],
        "open": [100.0, 101.0, 102.5, 104.0, 106.0],
        "high": [101.5, 103.0, 104.5, 106.5, 108.0],
        "low": [99.5, 100.8, 102.0, 103.8, 105.5],
        "close": [101.0, 102.5, 104.0, 106.0, 107.5],
        "volume": [10000, 12000, 15000, 18000, 22000],
        "oi": [100000.0, 102000.0, 105000.0, 109000.0, 114000.0],
        "vwap": [100.5, 101.8, 103.0, 104.8, 106.2]
    }
    df5 = pd.DataFrame(data)
    levels = {"daily_bsl": 110.0, "daily_ssl": 95.0, "max_call_oi": 115.0, "max_put_oi": 90.0}

    feats = extract_360_features(df5, bar_idx=4, levels=levels, direction="LONG")
    
    # Verify all 8 OI features are present
    assert "bar_delta_oi_pct" in feats
    assert "session_delta_oi_pct" in feats
    assert "is_long_buildup" in feats
    assert "is_short_covering" in feats
    assert "is_short_buildup" in feats
    assert "is_long_unwinding" in feats
    assert "institutional_conviction" in feats
    assert "oi_confirmed" in feats
    assert feats["is_long_buildup"] == 1.0
    assert feats["oi_confirmed"] == 1.0
