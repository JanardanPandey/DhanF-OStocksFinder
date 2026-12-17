from __future__ import annotations

import concurrent.futures
import datetime
import os
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from lightgbm import LGBMClassifier
from sklearn.metrics import accuracy_score, precision_score, roc_auc_score

from app.database import db
from app.playbook_engine import is_valid_fno_symbol
from app.tradefinder_orderblock_engine import _SECTOR_MAP

TZ_IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
CHAR_MODEL_PATH = Path("data/full_day_character_model.joblib")

FULL_DAY_FEATURES = [
    "time_of_day_min",
    "dir_code",
    "body_pct",
    "upper_wick_pct",
    "lower_wick_pct",
    "range_atr_ratio",
    "vwap_dist_pct",
    "vwap_slope_pct",
    "ema9_dist_pct",
    "ema21_dist_pct",
    "rsi14",
    "bar_rvol_20",
    "cum_rvol_day",
    "vol_accel_3",
    "dist_pdh_pct",
    "dist_pdl_pct",
    "gap_pct",
    "coil_days",
    "dna_trend_cont_pct",
    "dna_rev_spring_pct",
    "dna_avg_wick_ratio",
    "dna_gap_fill_pct",
    "dna_morning_vol_share",
    "dna_afternoon_vol_share",
    "dna_vol_spike_cont_pct",
    "dna_coil_wr",
    "dna_avg_daily_range",
]


def _analyze_symbol_dna(sym: str) -> dict[str, Any] | None:
    """Compute deep multi-year Character & Volume Behavior DNA for one F&O symbol."""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT ts, open, high, low, close, volume FROM candles "
            "WHERE symbol=? AND timeframe='5m' ORDER BY ts ASC",
            (sym,),
        ).fetchall()
    if len(rows) < 500:
        return None

    df = pd.DataFrame([dict(r) for r in rows])
    dt = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert(TZ_IST)
    df["td"] = dt.dt.strftime("%Y-%m-%d")
    df["minute_of_day"] = dt.dt.hour * 60 + dt.dt.minute - (9 * 60 + 15)

    rng = (df["high"] - df["low"]).clip(lower=1e-6)
    df["wick_ratio"] = (rng - (df["close"] - df["open"]).abs()) / rng

    daily = (
        df.groupby("td", as_index=False)
        .agg(
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
            volume=("volume", "sum"),
        )
        .sort_values("td")
        .reset_index(drop=True)
    )
    if len(daily) < 25:
        return None

    daily["rng_pct"] = (daily["high"] - daily["low"]) / daily["close"].clip(lower=0.01) * 100.0
    by_day = {d: g.reset_index(drop=True) for d, g in df.groupby("td")}

    trend_bo_tot = trend_bo_wins = 0
    rev_tot = rev_wins = 0
    gap_tot = gap_fills = 0
    spike_tot = spike_cont = 0
    coil_tot = coil_wins = 0
    morn_vols, mid_vols, aft_vols = [], [], []

    for idx in range(12, len(daily)):
        d_cur = daily.iloc[idx]
        d_prev = daily.iloc[idx - 1]
        td = str(d_cur["td"])
        g = by_day.get(td)
        if g is None or len(g) < 20:
            continue

        pdh, pdl, pdc = float(d_prev["high"]), float(d_prev["low"]), float(d_prev["close"])
        if pdc <= 0:
            continue

        # Volume distribution across session windows
        tot_v = float(g["volume"].sum()) or 1.0
        mv = float(g[g["minute_of_day"] <= 105]["volume"].sum()) / tot_v * 100.0  # 09:15-11:00
        mdv = float(g[(g["minute_of_day"] > 105) & (g["minute_of_day"] <= 255)]["volume"].sum()) / tot_v * 100.0  # 11:00-13:30
        av = float(g[g["minute_of_day"] > 255]["volume"].sum()) / tot_v * 100.0  # 13:30-15:30
        morn_vols.append(mv)
        mid_vols.append(mdv)
        aft_vols.append(av)

        # Gap-fill behavior
        gap_pct = (float(d_cur["open"]) - pdc) / pdc * 100.0
        if abs(gap_pct) >= 0.4:
            gap_tot += 1
            if (gap_pct > 0 and float(d_cur["low"]) <= pdc) or (gap_pct < 0 and float(d_cur["high"]) >= pdc):
                gap_fills += 1

        # PDH/PDL breakout vs sweep-reversal
        eod_c = float(d_cur["close"])
        if float(d_cur["high"]) > pdh:
            trend_bo_tot += 1
            if eod_c > pdh:
                trend_bo_wins += 1
            rev_tot += 1
            if eod_c < pdh:
                rev_wins += 1
        elif float(d_cur["low"]) < pdl:
            trend_bo_tot += 1
            if eod_c < pdl:
                trend_bo_wins += 1
            rev_tot += 1
            if eod_c > pdl:
                rev_wins += 1

        # 2D Coil check
        def _c_at(off: int) -> bool:
            r = daily.iloc[idx - off]
            p10 = daily.iloc[idx - off - 10 : idx - off]
            nr = float(r["rng_pct"]) / (float(p10["rng_pct"].mean()) or 1.0)
            vr = float(r["volume"]) / (float(p10["volume"].mean()) or 1.0)
            return nr <= 0.85 and vr <= 0.85

        if _c_at(1) and _c_at(2):
            if float(d_cur["high"]) > pdh or float(d_cur["low"]) < pdl:
                coil_tot += 1
                if (float(d_cur["high"]) > pdh and eod_c > pdh) or (float(d_cur["low"]) < pdl and eod_c < pdl):
                    coil_wins += 1

        # Volume spike (>=2x 20-bar median) continuation over next 6 bars
        med20 = g["volume"].rolling(20, min_periods=5).median().shift(1).fillna(1.0)
        rvol = g["volume"] / med20.clip(lower=1.0)
        for bi in range(5, len(g) - 6):
            if float(rvol.iloc[bi]) >= 2.0:
                bo = float(g["open"].iloc[bi])
                bc = float(g["close"].iloc[bi])
                if abs(bc - bo) < 1e-6:
                    continue
                fut_c = float(g["close"].iloc[bi + 6])
                spike_tot += 1
                if (bc > bo and fut_c > bc) or (bc < bo and fut_c < bc):
                    spike_cont += 1

    trend_pct = round(trend_bo_wins / max(1, trend_bo_tot) * 100.0, 1)
    rev_pct = round(rev_wins / max(1, rev_tot) * 100.0, 1)
    avg_wick = round(float(df["wick_ratio"].mean()), 3)
    gap_fill = round(gap_fills / max(1, gap_tot) * 100.0, 1)
    morn_sh = round(float(np.mean(morn_vols)), 1) if morn_vols else 35.0
    mid_sh = round(float(np.mean(mid_vols)), 1) if mid_vols else 25.0
    aft_sh = round(float(np.mean(aft_vols)), 1) if aft_vols else 40.0
    spike_pct = round(spike_cont / max(1, spike_tot) * 100.0, 1)
    coil_wr = round(coil_wins / max(1, coil_tot) * 100.0, 1)
    avg_rng = round(float(daily["rng_pct"].mean()), 2)

    if coil_wr >= 55.0 and coil_tot >= 15:
        ctype = "COIL_EXPLODER"
    elif trend_pct >= 54.0 and avg_wick <= 0.42:
        ctype = "CLEAN_TRENDER"
    elif rev_pct >= 56.0 or gap_fill >= 62.0:
        ctype = "SPRING_REVERSER"
    elif avg_wick >= 0.46:
        ctype = "WICKY_TRAP"
    else:
        ctype = "BALANCED"

    return {
        "symbol": sym,
        "sessions_analyzed": int(len(daily)),
        "trend_continuation_pct": trend_pct,
        "reversal_spring_pct": rev_pct,
        "avg_wick_ratio": avg_wick,
        "gap_fill_pct": gap_fill,
        "morning_vol_share": morn_sh,
        "midday_vol_share": mid_sh,
        "afternoon_vol_share": aft_sh,
        "vol_spike_continuation_pct": spike_pct,
        "coil_breakout_wr": coil_wr,
        "avg_daily_range_pct": avg_rng,
        "character_type": ctype,
        "updated_at": datetime.datetime.now(TZ_IST).isoformat(timespec="seconds"),
    }


def compute_and_save_stock_behavior_dna() -> list[dict[str, Any]]:
    insts = [str(i["symbol"]).upper() for i in db.get_instruments() if is_valid_fno_symbol(str(i.get("symbol") or ""))]
    max_workers = min(16, os.cpu_count() or 4)
    results: list[dict[str, Any]] = []
    with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as ex:
        for res in ex.map(_analyze_symbol_dna, insts):
            if res:
                results.append(res)

    if results:
        with db.connect() as conn:
            conn.executemany(
                """
                INSERT OR REPLACE INTO stock_behavior_dna (
                    symbol, sessions_analyzed, trend_continuation_pct, reversal_spring_pct,
                    avg_wick_ratio, gap_fill_pct, morning_vol_share, midday_vol_share,
                    afternoon_vol_share, vol_spike_continuation_pct, coil_breakout_wr,
                    avg_daily_range_pct, character_type, updated_at
                ) VALUES (
                    :symbol, :sessions_analyzed, :trend_continuation_pct, :reversal_spring_pct,
                    :avg_wick_ratio, :gap_fill_pct, :morning_vol_share, :midday_vol_share,
                    :afternoon_vol_share, :vol_spike_continuation_pct, :coil_breakout_wr,
                    :avg_daily_range_pct, :character_type, :updated_at
                )
                """,
                results,
            )
            conn.commit()
    return results


def _extract_full_day_symbol_samples(sym: str) -> list[dict[str, Any]]:
    """
    Extract every 5-minute candle across the full day (09:20-14:45) for a symbol,
    paired with strictly causal rolling 60-day Stock Character & Volume DNA.
    """
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT ts, open, high, low, close, volume FROM candles "
            "WHERE symbol=? AND timeframe='5m' ORDER BY ts ASC",
            (sym,),
        ).fetchall()
    if len(rows) < 1500:
        return []

    df = pd.DataFrame([dict(r) for r in rows])
    dt = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert(TZ_IST)
    df["td"] = dt.dt.strftime("%Y-%m-%d")
    df["minute_of_day"] = dt.dt.hour * 60 + dt.dt.minute - (9 * 60 + 15)

    daily = (
        df.groupby("td", as_index=False)
        .agg(
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
            volume=("volume", "sum"),
        )
        .sort_values("td")
        .reset_index(drop=True)
    )
    if len(daily) < 75:
        return []

    daily["rng_pct"] = (daily["high"] - daily["low"]) / daily["close"].clip(lower=0.01) * 100.0
    by_day = {d: g.reset_index(drop=True) for d, g in df.groupby("td")}

    # Precompute daily character flags for fast causal rolling 60-day DNA
    day_stats: list[dict[str, float]] = []
    for idx in range(len(daily)):
        d_cur = daily.iloc[idx]
        td = str(d_cur["td"])
        g = by_day.get(td)
        if idx == 0 or g is None or len(g) < 15:
            day_stats.append({
                "bo": 0, "bo_win": 0, "rev": 0, "rev_win": 0,
                "gap": 0, "gap_fill": 0, "wick": 0.35, "morn": 35.0, "aft": 40.0,
                "coil": 0, "coil_win": 0, "rng_pct": float(d_cur["rng_pct"]),
            })
            continue
        d_prev = daily.iloc[idx - 1]
        pdh, pdl, pdc = float(d_prev["high"]), float(d_prev["low"]), float(d_prev["close"])
        eod_c = float(d_cur["close"])
        bo = 1 if (float(d_cur["high"]) > pdh or float(d_cur["low"]) < pdl) else 0
        bo_win = 1 if ((float(d_cur["high"]) > pdh and eod_c > pdh) or (float(d_cur["low"]) < pdl and eod_c < pdl)) else 0
        rev_win = 1 if (bo and not bo_win) else 0
        gap_pct = (float(d_cur["open"]) - pdc) / max(0.01, pdc) * 100.0
        gap = 1 if abs(gap_pct) >= 0.4 else 0
        gap_fill = 1 if (gap and ((gap_pct > 0 and float(d_cur["low"]) <= pdc) or (gap_pct < 0 and float(d_cur["high"]) >= pdc))) else 0
        rng_g = (g["high"] - g["low"]).clip(lower=1e-6)
        wick = float(((rng_g - (g["close"] - g["open"]).abs()) / rng_g).mean())
        tot_v = float(g["volume"].sum()) or 1.0
        morn = float(g[g["minute_of_day"] <= 105]["volume"].sum()) / tot_v * 100.0
        aft = float(g[g["minute_of_day"] > 255]["volume"].sum()) / tot_v * 100.0
        day_stats.append({
            "bo": bo, "bo_win": bo_win, "rev": bo, "rev_win": rev_win,
            "gap": gap, "gap_fill": gap_fill, "wick": wick, "morn": morn, "aft": aft,
            "coil": 0, "coil_win": 0, "rng_pct": float(d_cur["rng_pct"]),
        })

    samples: list[dict[str, Any]] = []
    for idx in range(65, len(daily)):
        d_cur = daily.iloc[idx]
        d_prev = daily.iloc[idx - 1]
        td = str(d_cur["td"])
        g = by_day.get(td)
        if g is None or len(g) < 30:
            continue

        # Causal rolling 60-day DNA (idx-60 .. idx-1)
        win_ds = day_stats[idx - 60 : idx]
        bo_s = sum(x["bo"] for x in win_ds)
        gap_s = sum(x["gap"] for x in win_ds)
        dna_trend = round(sum(x["bo_win"] for x in win_ds) / max(1, bo_s) * 100.0, 1)
        dna_rev = round(sum(x["rev_win"] for x in win_ds) / max(1, bo_s) * 100.0, 1)
        dna_wick = round(float(np.mean([x["wick"] for x in win_ds])), 3)
        dna_gap_fill = round(sum(x["gap_fill"] for x in win_ds) / max(1, gap_s) * 100.0, 1)
        dna_morn = round(float(np.mean([x["morn"] for x in win_ds])), 1)
        dna_aft = round(float(np.mean([x["aft"] for x in win_ds])), 1)
        dna_rng = round(float(np.mean([x["rng_pct"] for x in win_ds])), 2)

        pdh, pdl, pdc = float(d_prev["high"]), float(d_prev["low"]), float(d_prev["close"])
        if pdc <= 0:
            continue
        p10_vol = float(daily.iloc[idx - 10 : idx]["volume"].mean()) or 1.0

        def _c_at(off: int) -> bool:
            r = daily.iloc[idx - off]
            p10 = daily.iloc[idx - off - 10 : idx - off]
            return (float(r["rng_pct"]) / (float(p10["rng_pct"].mean()) or 1.0) <= 0.85) and (
                float(r["volume"]) / (float(p10["volume"].mean()) or 1.0) <= 0.85
            )

        c1 = _c_at(1)
        c2 = _c_at(2)
        c3 = _c_at(3)
        coil_days = 3 if (c1 and c2 and c3) else (2 if (c1 and c2) else (1 if c1 else 0))

        g = g.copy()
        tp = (g["high"] + g["low"] + g["close"]) / 3.0
        g["vwap"] = (tp * g["volume"]).cumsum() / g["volume"].cumsum().replace(0, 1.0)
        g["ema9"] = g["close"].ewm(span=9, adjust=False).mean()
        g["ema21"] = g["close"].ewm(span=21, adjust=False).mean()
        delta = g["close"].diff()
        gain = delta.clip(lower=0.0).ewm(alpha=1 / 14, adjust=False).mean()
        loss = (-delta.clip(upper=0.0)).ewm(alpha=1 / 14, adjust=False).mean().replace(0.0, 1e-4)
        g["rsi14"] = 100.0 - (100.0 / (1.0 + gain / loss))
        g["atr14"] = (g["high"] - g["low"]).rolling(14, min_periods=1).mean().clip(lower=0.05)
        g["med_v20"] = g["volume"].rolling(20, min_periods=3).median().shift(1).fillna(g["volume"].iloc[0]).clip(lower=1.0)
        g["cum_vol"] = g["volume"].cumsum()

        gap_pct = round((float(g["open"].iloc[0]) - pdc) / pdc * 100.0, 2)

        # Every 5-minute candle from 09:20 (bar 1) to 14:45 (bar len-10)
        for i in range(1, len(g) - 10):
            b = g.iloc[i]
            o, h, l, cl, v = float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"]), float(b["volume"])
            if cl <= 0 or abs(cl - o) < 1e-6:
                continue
            rng = max(1e-6, h - l)
            body_pct = abs(cl - o) / rng
            if body_pct < 0.35:
                continue

            is_long = cl > o
            dir_code = 1.0 if is_long else -1.0
            vw = float(b["vwap"])
            vw_prev = float(g["vwap"].iloc[max(0, i - 3)])

            # Target: +1.2R before -0.8R within next 10 bars (50 min), risk = max(0.35% price, 0.8*atr)
            risk_pts = max(cl * 0.0035, float(b["atr14"]) * 0.8)
            sl_px = cl - 0.8 * risk_pts if is_long else cl + 0.8 * risk_pts
            tp_px = cl + 1.2 * risk_pts if is_long else cl - 1.2 * risk_pts
            fut = g.iloc[i + 1 : i + 11]
            target_hit = 0
            for _, fb in fut.iterrows():
                if (is_long and float(fb["low"]) <= sl_px) or (not is_long and float(fb["high"]) >= sl_px):
                    target_hit = 0
                    break
                if (is_long and float(fb["high"]) >= tp_px) or (not is_long and float(fb["low"]) <= tp_px):
                    target_hit = 1
                    break

            avg_v3 = float(g["volume"].iloc[max(0, i - 3) : i].mean()) or 1.0
            exp_cum = p10_vol * ((i + 1) / 75.0)
            samples.append({
                "td": td,
                "time_of_day_min": float(b["minute_of_day"]),
                "dir_code": dir_code,
                "body_pct": round(body_pct, 3),
                "upper_wick_pct": round((h - max(o, cl)) / rng, 3),
                "lower_wick_pct": round((min(o, cl) - l) / rng, 3),
                "range_atr_ratio": round(rng / float(b["atr14"]), 3),
                "vwap_dist_pct": round((cl - vw) / cl * 100.0, 3),
                "vwap_slope_pct": round((vw - vw_prev) / max(0.01, vw_prev) * 100.0, 3),
                "ema9_dist_pct": round((cl - float(b["ema9"])) / cl * 100.0, 3),
                "ema21_dist_pct": round((cl - float(b["ema21"])) / cl * 100.0, 3),
                "rsi14": round(float(b["rsi14"]), 1),
                "bar_rvol_20": round(v / float(b["med_v20"]), 2),
                "cum_rvol_day": round(float(b["cum_vol"]) / max(1.0, exp_cum), 2),
                "vol_accel_3": round(v / avg_v3, 2),
                "dist_pdh_pct": round((pdh - cl) / cl * 100.0, 2),
                "dist_pdl_pct": round((cl - pdl) / cl * 100.0, 2),
                "gap_pct": gap_pct,
                "coil_days": float(coil_days),
                "dna_trend_cont_pct": dna_trend,
                "dna_rev_spring_pct": dna_rev,
                "dna_avg_wick_ratio": dna_wick,
                "dna_gap_fill_pct": dna_gap_fill,
                "dna_morning_vol_share": dna_morn,
                "dna_afternoon_vol_share": dna_aft,
                "dna_vol_spike_cont_pct": 50.0,
                "dna_coil_wr": dna_trend,
                "dna_avg_daily_range": dna_rng,
                "target": target_hit,
            })
    return samples


def train_full_day_character_model() -> dict[str, Any]:
    """Train LightGBM across every 5m candle of all days & stocks with Stock Character DNA."""
    print("=== 1. Building Per-Stock Character & Volume Behavior DNA ===", flush=True)
    dna_rows = compute_and_save_stock_behavior_dna()
    print(f"Saved Stock Character DNA for {len(dna_rows)} F&O symbols.", flush=True)

    insts = [str(i["symbol"]).upper() for i in db.get_instruments() if is_valid_fno_symbol(str(i.get("symbol") or ""))]
    max_workers = min(16, os.cpu_count() or 4)
    print(f"=== 2. Extracting Full-Day 5m Candle Samples ({len(insts)} symbols, {max_workers} workers) ===", flush=True)

    all_samples: list[dict[str, Any]] = []
    with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as ex:
        done = 0
        for res in ex.map(_extract_full_day_symbol_samples, insts):
            done += 1
            if res:
                all_samples.extend(res)
            if done % 25 == 0 or done == len(insts):
                print(f"  [{done:3d}/{len(insts):3d}] symbols extracted | total samples: {len(all_samples):,}", flush=True)

    df = pd.DataFrame(all_samples).sort_values("td").reset_index(drop=True)
    print(f"Total Full-Day 5m Samples: {len(df):,} | Date range: {df['td'].iloc[0]} -> {df['td'].iloc[-1]}", flush=True)

    X = df[FULL_DAY_FEATURES]
    y = df["target"]
    split_idx = int(len(df) * 0.75)
    X_train, X_test = X.iloc[:split_idx], X.iloc[split_idx:]
    y_train, y_test = y.iloc[:split_idx], y.iloc[split_idx:]

    print(f"Chronological Split -> Train: {len(X_train):,} ({df['td'].iloc[0]}..{df['td'].iloc[split_idx-1]}) | OOS Test: {len(X_test):,} ({df['td'].iloc[split_idx]}..{df['td'].iloc[-1]})", flush=True)
    base_rate = float(y_test.mean()) * 100.0

    model = LGBMClassifier(
        n_estimators=400,
        learning_rate=0.04,
        num_leaves=63,
        max_depth=7,
        min_child_samples=100,
        subsample=0.8,
        colsample_bytree=0.8,
        class_weight="balanced",
        n_jobs=-1,
        random_state=42,
        verbosity=-1,
    )
    model.fit(X_train, y_train)

    proba = model.predict_proba(X_test)[:, 1]
    auc = roc_auc_score(y_test, proba)
    acc = accuracy_score(y_test, (proba >= 0.55).astype(int))
    prec_55 = precision_score(y_test, (proba >= 0.55).astype(int), zero_division=0)
    print(f"\nOOS Base Win Rate: {base_rate:.2f}% | ROC-AUC: {auc:.4f} | Acc@0.55: {acc*100:.2f}% | Prec@0.55: {prec_55*100:.2f}%", flush=True)
    for thr in (0.55, 0.60, 0.65, 0.70):
        pb = (proba >= thr).astype(int)
        if pb.sum() > 0:
            print(f"  Prec (@{thr:.2f}): {precision_score(y_test, pb, zero_division=0)*100:.2f}% (n={int(pb.sum()):,})", flush=True)

    imp = pd.Series(model.feature_importances_, index=FULL_DAY_FEATURES).sort_values(ascending=False)
    print("\nTop 12 Full-Day + Stock Character Features:", flush=True)
    for fn, val in imp.head(12).items():
        print(f"  {fn:<26}: {val}", flush=True)

    bundle = {
        "model": model,
        "feature_names": FULL_DAY_FEATURES,
        "trained_at": datetime.datetime.now(TZ_IST).isoformat(),
        "date_range": f"{df['td'].iloc[0]} -> {df['td'].iloc[-1]}",
        "total_samples": len(df),
        "metrics": {"auc": round(auc, 4), "accuracy": round(acc, 4), "precision_55": round(prec_55, 4), "base_rate": round(base_rate, 2)},
        "top_features": imp.head(12).to_dict(),
    }
    CHAR_MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(bundle, CHAR_MODEL_PATH)
    print(f"Saved model to {CHAR_MODEL_PATH}", flush=True)
    return bundle


_CHAR_BUNDLE_CACHE: dict[str, Any] | None = None
_DNA_CACHE: tuple[float, dict[str, dict[str, Any]]] | None = None


def _get_char_bundle() -> dict[str, Any] | None:
    global _CHAR_BUNDLE_CACHE
    if _CHAR_BUNDLE_CACHE is not None:
        return _CHAR_BUNDLE_CACHE
    if CHAR_MODEL_PATH.exists():
        try:
            _CHAR_BUNDLE_CACHE = joblib.load(CHAR_MODEL_PATH)
            return _CHAR_BUNDLE_CACHE
        except Exception:
            return None
    return None


def get_stock_dna_map() -> dict[str, dict[str, Any]]:
    import time as _time
    global _DNA_CACHE
    now_m = _time.monotonic()
    if _DNA_CACHE and (now_m - _DNA_CACHE[0]) < 300.0:
        return _DNA_CACHE[1]
    out: dict[str, dict[str, Any]] = {}
    try:
        with db.connect() as conn:
            rows = conn.execute("SELECT * FROM stock_behavior_dna").fetchall()
        for r in rows:
            out[str(r["symbol"]).upper()] = dict(r)
        _DNA_CACHE = (now_m, out)
    except Exception:
        pass
    return out


def score_bar_character_ai(
    sym: str,
    g: pd.DataFrame,
    bar_idx: int,
    pdh: float,
    pdl: float,
    pdc: float,
    p10_vol: float,
    coil_days: int = 0,
) -> tuple[float, str]:
    """Return (char_ai_prob_pct 0..100, character_type) for a 5m bar using the 8-year model."""
    dna_map = get_stock_dna_map()
    dna = dna_map.get(sym.upper(), {})
    ctype = str(dna.get("character_type") or "BALANCED")
    bundle = _get_char_bundle()
    if bundle is None or g.empty or bar_idx < 0 or bar_idx >= len(g):
        return 0.0, ctype

    try:
        b = g.iloc[bar_idx]
        o, h, l, cl, v = float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"]), float(b["volume"])
        rng = max(1e-6, h - l)
        body_pct = abs(cl - o) / rng
        is_long = cl >= o
        vw = float(b["vwap"]) if "vwap" in g.columns else cl
        vw_prev = float(g["vwap"].iloc[max(0, bar_idx - 3)]) if "vwap" in g.columns else vw

        c_s = g["close"].iloc[: bar_idx + 1].astype(float)
        ema9 = float(c_s.ewm(span=9, adjust=False).mean().iloc[-1])
        ema21 = float(c_s.ewm(span=21, adjust=False).mean().iloc[-1])
        if len(c_s) >= 5:
            d_s = c_s.diff()
            gn = float(d_s.clip(lower=0.0).ewm(alpha=1 / 14, adjust=False).mean().iloc[-1])
            ls = float((-d_s.clip(upper=0.0)).ewm(alpha=1 / 14, adjust=False).mean().iloc[-1])
            rsi14 = 100.0 - (100.0 / (1.0 + gn / max(1e-4, ls)))
        else:
            rsi14 = 50.0

        atr14 = float((g["high"].iloc[max(0, bar_idx - 13) : bar_idx + 1] - g["low"].iloc[max(0, bar_idx - 13) : bar_idx + 1]).mean())
        atr14 = max(0.05, atr14)
        med_v20 = float(g["volume"].iloc[max(0, bar_idx - 20) : bar_idx].median()) if bar_idx > 0 else v
        med_v20 = max(1.0, med_v20)
        avg_v3 = float(g["volume"].iloc[max(0, bar_idx - 3) : bar_idx].mean()) if bar_idx > 0 else v
        avg_v3 = max(1.0, avg_v3)
        cum_v = float(g["volume"].iloc[: bar_idx + 1].sum())
        exp_cum = max(1.0, p10_vol * ((bar_idx + 1) / 75.0))
        gap_pct = round((float(g["open"].iloc[0]) - pdc) / max(0.01, pdc) * 100.0, 2)

        hhmm = str(b.get("hhmm") or "09:30")
        hh, mm = [int(x) for x in hhmm.split(":")[:2]]
        min_of_day = float(hh * 60 + mm - (9 * 60 + 15))

        row = {
            "time_of_day_min": min_of_day,
            "dir_code": 1.0 if is_long else -1.0,
            "body_pct": round(body_pct, 3),
            "upper_wick_pct": round((h - max(o, cl)) / rng, 3),
            "lower_wick_pct": round((min(o, cl) - l) / rng, 3),
            "range_atr_ratio": round(rng / atr14, 3),
            "vwap_dist_pct": round((cl - vw) / max(0.01, cl) * 100.0, 3),
            "vwap_slope_pct": round((vw - vw_prev) / max(0.01, vw_prev) * 100.0, 3),
            "ema9_dist_pct": round((cl - ema9) / max(0.01, cl) * 100.0, 3),
            "ema21_dist_pct": round((cl - ema21) / max(0.01, cl) * 100.0, 3),
            "rsi14": round(rsi14, 1),
            "bar_rvol_20": round(v / med_v20, 2),
            "cum_rvol_day": round(cum_v / exp_cum, 2),
            "vol_accel_3": round(v / avg_v3, 2),
            "dist_pdh_pct": round((pdh - cl) / max(0.01, cl) * 100.0, 2),
            "dist_pdl_pct": round((cl - pdl) / max(0.01, cl) * 100.0, 2),
            "gap_pct": gap_pct,
            "coil_days": float(coil_days),
            "dna_trend_cont_pct": float(dna.get("trend_continuation_pct", 50.0)),
            "dna_rev_spring_pct": float(dna.get("reversal_spring_pct", 50.0)),
            "dna_avg_wick_ratio": float(dna.get("avg_wick_ratio", 0.35)),
            "dna_gap_fill_pct": float(dna.get("gap_fill_pct", 50.0)),
            "dna_morning_vol_share": float(dna.get("morning_vol_share", 35.0)),
            "dna_afternoon_vol_share": float(dna.get("afternoon_vol_share", 40.0)),
            "dna_vol_spike_cont_pct": float(dna.get("vol_spike_continuation_pct", 50.0)),
            "dna_coil_wr": float(dna.get("coil_breakout_wr", 40.0)),
            "dna_avg_daily_range": float(dna.get("avg_daily_range_pct", 2.0)),
        }
        feat_names = bundle["feature_names"]
        X = pd.DataFrame([[row[fn] for fn in feat_names]], columns=feat_names)
        prob = float(bundle["model"].predict_proba(X)[0, 1]) * 100.0
        return round(prob, 1), ctype
    except Exception:
        return 0.0, ctype
