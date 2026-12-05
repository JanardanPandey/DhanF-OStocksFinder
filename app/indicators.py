from __future__ import annotations

import numpy as np
import pandas as pd


def add_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """Compute EMA(9/20/21/50/200), ATR(14), RSI(14), ADX(14), CCI(20), MFI(14), MACD, Supertrend(10,3), relative volume, and session VWAP."""
    if df.empty:
        return df.copy()

    out = df.copy()
    close = out["close"].astype(float)
    high = out["high"].astype(float)
    low = out["low"].astype(float)
    vol = out["volume"].astype(float)

    out["ema9"] = close.ewm(span=9, adjust=False).mean()
    out["ema20"] = close.ewm(span=20, adjust=False).mean()
    out["ema21"] = close.ewm(span=21, adjust=False).mean()
    out["ema50"] = close.ewm(span=50, adjust=False).mean()
    out["ema200"] = close.ewm(span=200, adjust=False).mean()

    prev_close = close.shift(1)
    tr = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr14 = tr.ewm(alpha=1 / 14, adjust=False).mean().bfill()
    out["atr"] = atr14

    delta = close.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0.0)).ewm(alpha=1 / 14, adjust=False).mean()
    rs = gain / loss.replace(0.0, np.nan)
    out["rsi"] = (100.0 - (100.0 / (1.0 + rs))).fillna(50.0)

    # ADX(14) & +DI/-DI
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)
    atr_safe = atr14.replace(0.0, np.nan)
    plus_di = 100.0 * pd.Series(plus_dm, index=out.index).ewm(alpha=1 / 14, adjust=False).mean() / atr_safe
    minus_di = 100.0 * pd.Series(minus_dm, index=out.index).ewm(alpha=1 / 14, adjust=False).mean() / atr_safe
    dx = (100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0.0, np.nan)).fillna(0.0)
    out["plus_di"] = plus_di.fillna(0.0)
    out["minus_di"] = minus_di.fillna(0.0)
    out["adx"] = dx.ewm(alpha=1 / 14, adjust=False).mean().fillna(0.0)

    # CCI(20)
    typical = (high + low + close) / 3.0
    tp_sma20 = typical.rolling(20, min_periods=5).mean()
    tp_mad20 = (typical - tp_sma20).abs().rolling(20, min_periods=5).mean().replace(0.0, np.nan)
    out["cci"] = ((typical - tp_sma20) / (0.015 * tp_mad20)).fillna(0.0).clip(-400.0, 400.0)

    # MFI(14)
    raw_mf = typical * vol
    tp_diff = typical.diff()
    pos_mf = pd.Series(np.where(tp_diff > 0, raw_mf, 0.0), index=out.index).rolling(14, min_periods=3).sum()
    neg_mf = pd.Series(np.where(tp_diff < 0, raw_mf, 0.0), index=out.index).rolling(14, min_periods=3).sum().replace(0.0, np.nan)
    mfr = pos_mf / neg_mf
    out["mfi"] = (100.0 - (100.0 / (1.0 + mfr))).fillna(50.0)

    # MACD(12, 26, 9)
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    out["macd"] = ema12 - ema26
    out["macd_signal"] = out["macd"].ewm(span=9, adjust=False).mean()
    out["macd_hist"] = out["macd"] - out["macd_signal"]

    # Supertrend(10, 3)
    atr10 = tr.ewm(alpha=1 / 10, adjust=False).mean().bfill()
    hl2 = (high + low) / 2.0
    upper_band = (hl2 + 3.0 * atr10).to_numpy()
    lower_band = (hl2 - 3.0 * atr10).to_numpy()
    c_arr = close.to_numpy()
    n_rows = len(out)
    st_dir = np.ones(n_rows, dtype=float)
    st_val = np.zeros(n_rows, dtype=float)
    f_ub = upper_band.copy()
    f_lb = lower_band.copy()
    for i in range(1, n_rows):
        if lower_band[i] > f_lb[i - 1] or c_arr[i - 1] < f_lb[i - 1]:
            f_lb[i] = lower_band[i]
        else:
            f_lb[i] = f_lb[i - 1]
        if upper_band[i] < f_ub[i - 1] or c_arr[i - 1] > f_ub[i - 1]:
            f_ub[i] = upper_band[i]
        else:
            f_ub[i] = f_ub[i - 1]
        if st_dir[i - 1] == 1:
            if c_arr[i] < f_lb[i]:
                st_dir[i] = -1.0
                st_val[i] = f_ub[i]
            else:
                st_dir[i] = 1.0
                st_val[i] = f_lb[i]
        else:
            if c_arr[i] > f_ub[i]:
                st_dir[i] = 1.0
                st_val[i] = f_lb[i]
            else:
                st_dir[i] = -1.0
                st_val[i] = f_ub[i]
    out["supertrend"] = st_val
    out["supertrend_dir"] = st_dir

    vol_sma = vol.rolling(20, min_periods=1).mean().replace(0.0, 1.0)
    out["rel_vol"] = (vol / vol_sma).fillna(1.0)

    # Intraday session VWAP grouped by IST trading day
    ts_ist = pd.to_datetime(out["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata")
    out["trade_date"] = ts_ist.dt.date
    tp_vol = typical * vol
    out["vwap"] = (
        tp_vol.groupby(out["trade_date"]).cumsum()
        / vol.groupby(out["trade_date"]).cumsum().replace(0.0, np.nan)
    ).fillna(close)

    return out


def detect_swings(df: pd.DataFrame, left: int = 3, right: int = 3) -> tuple[list[dict], list[dict]]:
    """
    Detect confirmed fractal swing highs and swing lows without lookahead beyond `right` bars.
    Returns (swing_highs, swing_lows) sorted chronologically.
    """
    n = len(df)
    if n < left + right + 1:
        return [], []

    highs = df["high"].to_numpy()
    lows = df["low"].to_numpy()
    ts_arr = df["ts"].to_numpy()

    swing_highs: list[dict] = []
    swing_lows: list[dict] = []

    for i in range(left, n - right):
        win_h = highs[i - left : i + right + 1]
        win_l = lows[i - left : i + right + 1]
        if highs[i] == np.max(win_h) and np.sum(win_h == highs[i]) == 1:
            swing_highs.append({"idx": i, "ts": int(ts_arr[i]), "price": float(highs[i])})
        if lows[i] == np.min(win_l) and np.sum(win_l == lows[i]) == 1:
            swing_lows.append({"idx": i, "ts": int(ts_arr[i]), "price": float(lows[i])})

    return swing_highs, swing_lows
