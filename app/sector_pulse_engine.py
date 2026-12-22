from __future__ import annotations

import asyncio
import datetime
import math
import time
from collections import defaultdict
from typing import Any

import numpy as np
import pandas as pd

from app.database import db
from app.market_recorder import TZ_IST, _compute_nifty_regime
from app.tradefinder_orderblock_engine import _SECTOR_MAP


_TRADING_DATES_CACHE: dict[str, Any] = {"ts": 0.0, "dates": []}


def _get_trading_dates_desc(limit: int = 30, force_recompute: bool = False) -> list[str]:
    now_t = time.time()
    if not force_recompute and _TRADING_DATES_CACHE["dates"] and (now_t - _TRADING_DATES_CACHE["ts"]) < 120.0:
        return _TRADING_DATES_CACHE["dates"][:limit]
    if not force_recompute:
        db_c = db.get_radar_cache("avail_dates_sp")
        if db_c and isinstance(db_c.get("payload"), list) and db_c["payload"]:
            _TRADING_DATES_CACHE["dates"] = db_c["payload"]
            _TRADING_DATES_CACHE["ts"] = now_t
            return db_c["payload"][:limit]
    cutoff_ts = int(now_t - 45 * 86400)
    with db.connect() as conn:
        rows = conn.execute(
            """
            SELECT date(ts, 'unixepoch', '+330 minutes') AS d, COUNT(DISTINCT symbol) AS syms
            FROM candles
            WHERE timeframe = '5m' AND ts >= ?
            GROUP BY d
            HAVING syms >= 20
            ORDER BY d DESC
            LIMIT ?
            """,
            (cutoff_ts, max(limit, 30)),
        ).fetchall()
    dates = [r["d"] for r in rows if r["d"]]
    if dates:
        _TRADING_DATES_CACHE["dates"] = dates
        _TRADING_DATES_CACHE["ts"] = now_t
        try:
            db.set_radar_cache("avail_dates_sp", "global", dates, source_max_ts=db.get_max_candle_ts("5m"))
        except Exception:
            pass
    return dates[:limit]


def _load_universe_5m_window(target_date: str, lookback_days: int = 22) -> pd.DataFrame:
    t_dt = datetime.date.fromisoformat(target_date)
    start_dt = t_dt - datetime.timedelta(days=lookback_days + 10)
    start_ts = int(datetime.datetime.combine(start_dt, datetime.time(0, 0), tzinfo=TZ_IST).timestamp())
    end_ts = int(datetime.datetime.combine(t_dt, datetime.time(23, 59), tzinfo=TZ_IST).timestamp())

    with db.connect() as conn:
        rows = conn.execute(
            """
            SELECT symbol, ts, open, high, low, close, volume
            FROM candles
            WHERE timeframe = '5m' AND ts BETWEEN ? AND ?
            """,
            (start_ts, end_ts),
        ).fetchall()
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame([dict(r) for r in rows])
    dt_ist = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert(TZ_IST)
    df["trade_date"] = dt_ist.dt.strftime("%Y-%m-%d")
    df["hhmm"] = dt_ist.dt.strftime("%H:%M")
    return df


def _load_futures_oi_map(target_date: str) -> dict[str, dict[str, Any]]:
    t_dt = datetime.date.fromisoformat(target_date)
    start_ts = int(datetime.datetime.combine(t_dt, datetime.time(9, 0), tzinfo=TZ_IST).timestamp())
    end_ts = int(datetime.datetime.combine(t_dt, datetime.time(15, 35), tzinfo=TZ_IST).timestamp())
    out: dict[str, dict[str, Any]] = {}
    try:
        with db.connect() as conn:
            rows = conn.execute(
                """
                SELECT symbol, ts, close, oi
                FROM futures_5m_oi
                WHERE ts BETWEEN ? AND ?
                ORDER BY symbol, ts
                """,
                (start_ts, end_ts),
            ).fetchall()
        if not rows:
            return out
        by_sym: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            by_sym[str(r["symbol"]).upper()].append(dict(r))
        for sym, bars in by_sym.items():
            if len(bars) < 2:
                continue
            first, last = bars[0], bars[-1]
            c0, c1 = float(first["close"] or 0), float(last["close"] or 0)
            oi0, oi1 = float(first["oi"] or 0), float(last["oi"] or 0)
            if c0 <= 0 or oi0 <= 0:
                continue
            px_chg = (c1 - c0) / c0 * 100.0
            oi_chg = (oi1 - oi0) / oi0 * 100.0
            if px_chg >= 0.15 and oi_chg >= 0.5:
                buildup = "LONG_BUILDUP"
            elif px_chg <= -0.15 and oi_chg >= 0.5:
                buildup = "SHORT_BUILDUP"
            elif px_chg >= 0.15 and oi_chg <= -0.5:
                buildup = "SHORT_COVERING"
            elif px_chg <= -0.15 and oi_chg <= -0.5:
                buildup = "LONG_UNWINDING"
            else:
                buildup = "NEUTRAL"
            out[sym] = {
                "buildup": buildup,
                "oi_change_pct": round(oi_chg, 2),
                "fut_px_chg_pct": round(px_chg, 2),
            }
    except Exception:
        pass

    from app.market_recorder import get_oi_spurts_map_sync
    spurt_map = get_oi_spurts_map_sync(target_date)
    return out


def _compute_sector_pulse_sync(target_date: str | None = None) -> dict[str, Any]:
    avail_dates = _get_trading_dates_desc(30)
    today_str = datetime.datetime.now(TZ_IST).date().isoformat()
    if not target_date:
        target_date = avail_dates[0] if avail_dates else today_str

    df_all = _load_universe_5m_window(target_date, lookback_days=22)
    if df_all.empty:
        return {
            "ok": False,
            "target_date": target_date,
            "available_dates": avail_dates,
            "nifty": {"regime": "SIDEWAYS", "ltp": 0, "ema20": 0, "ema50": 0, "vwap": 0, "nifty_pct": 0, "advances": 0, "declines": 0, "total": 0, "breadth_pct": 50.0},
            "timeline_chart": {"timestamps": [], "nifty_series": [], "sector_series": {}, "source": "empty"},
            "sectors": [],
            "top5_setups": [],
        }

    # Separate NIFTY50 if present vs all valid F&O stocks (unmapped sectors go to OTHERS)
    from app.playbook_engine import is_valid_fno_symbol
    df_nifty = df_all[df_all["symbol"] == "NIFTY50"].copy()
    valid_syms = {str(s) for s in df_all["symbol"].unique() if s != "NIFTY50" and is_valid_fno_symbol(str(s))}
    df_stocks = df_all[df_all["symbol"].isin(valid_syms)].copy()

    # Daily OHLCV per symbol for prior sessions
    daily_df = (
        df_stocks.groupby(["symbol", "trade_date"], as_index=False)
        .agg(
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
            volume=("volume", "sum"),
        )
        .sort_values(["symbol", "trade_date"])
    )

    today_bars = df_stocks[df_stocks["trade_date"] == target_date].copy()
    if today_bars.empty:
        # fallback to latest date in df_stocks
        latest_d = sorted(df_stocks["trade_date"].unique())[-1]
        target_date = latest_d
        today_bars = df_stocks[df_stocks["trade_date"] == target_date].copy()

    from app.market_recorder import get_oi_spurts_map_sync, get_latest_option_oi_map_sync
    fut_oi_map = _load_futures_oi_map(target_date)
    spurt_map = get_oi_spurts_map_sync(target_date)
    opt_oi_map = get_latest_option_oi_map_sync(target_date)

    # 1. Per-stock metrics (today intraday + multi-day box + R1/S2 + range volume)
    stock_rows: list[dict[str, Any]] = []
    sector_buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)

    # 15m bucket helper for today's timeline
    today_bars["min_of_day"] = (
        today_bars["hhmm"].str.slice(0, 2).astype(int) * 60 + today_bars["hhmm"].str.slice(3, 5).astype(int)
    )
    today_bars["bucket_15m"] = (today_bars["min_of_day"] // 15) * 15
    today_bars["b_hhmm"] = today_bars["bucket_15m"].apply(lambda m: f"{m // 60:02d}:{m % 60:02d}")

    prior_daily_all = daily_df[daily_df["trade_date"] < target_date]
    prior_by_sym = {sym: grp.tail(20) for sym, grp in prior_daily_all.groupby("symbol")}
    today_by_sym = {sym: grp.sort_values("ts") for sym, grp in today_bars.groupby("symbol")}

    for sym, grp in today_by_sym.items():
        if grp.empty:
            continue
        sec = _SECTOR_MAP.get(sym, "OTHERS")
        prior = prior_by_sym.get(sym)
        if prior is None or len(prior) < 4:
            continue

        prev_day = prior.iloc[-1]
        prev_close = float(prev_day["close"])
        if prev_close <= 0:
            continue

        t_open = float(grp["open"].iloc[0])
        t_close = float(grp["close"].iloc[-1])
        t_high = float(grp["high"].max())
        t_low = float(grp["low"].min())
        t_vol = float(grp["volume"].sum())
        tp = (grp["high"] + grp["low"] + grp["close"]) / 3.0
        vwap = float((tp * grp["volume"]).sum() / max(1.0, float(grp["volume"].sum())))
        if vwap <= 0:
            vwap = t_close

        chg_pct = (t_close - prev_close) / prev_close * 100.0
        gap_pct = (t_open - prev_close) / prev_close * 100.0
        avg_20d_vol = float(prior["volume"].mean()) if len(prior) > 0 else max(1.0, t_vol)
        rvol = t_vol / max(1.0, avg_20d_vol)

        # Floor Pivot R1 / S2 from previous day
        pp = (float(prev_day["high"]) + float(prev_day["low"]) + prev_close) / 3.0
        r1 = 2.0 * pp - float(prev_day["low"])
        s2 = pp - (float(prev_day["high"]) - float(prev_day["low"]))

        # Multi-day Consolidation Box (2 to 5 days prior): pick tightest 2D-5D box
        best_box = None
        for win in (2, 3, 4, 5):
            if len(prior) < win:
                continue
            sub = prior.tail(win)
            b_hi = float(sub["high"].max())
            b_lo = float(sub["low"].min())
            b_mid = (b_hi + b_lo) / 2.0
            rng_pct = (b_hi - b_lo) / max(0.01, b_mid) * 100.0
            b_vol_ratio = float(sub["volume"].mean()) / max(1.0, avg_20d_vol)
            if best_box is None or rng_pct < best_box["range_pct"]:
                best_box = {
                    "box_days": win,
                    "box_hi": round(b_hi, 2),
                    "box_lo": round(b_lo, 2),
                    "range_pct": round(rng_pct, 2),
                    "range_vol_ratio": round(b_vol_ratio, 2),
                }

        if best_box is None:
            continue

        if t_close > best_box["box_hi"]:
            range_status = "BREAKOUT"
        elif t_close < best_box["box_lo"]:
            range_status = "BREAKDOWN"
        else:
            range_status = "IN_RANGE"

        oi_info = fut_oi_map.get(sym, {"buildup": "NEUTRAL", "oi_change_pct": 0.0, "fut_px_chg_pct": 0.0})

        # Coil Watchlist Metrics (NR <= 0.85x & Vol <= 0.85x vs 10D avg) + 1D/2D/3D streak
        pdh = float(prev_day["high"])
        pdl = float(prev_day["low"])

        def _is_prior_coil(offset_from_end: int) -> tuple[bool, float, float]:
            # offset_from_end=1 -> D-1, 2 -> D-2, 3 -> D-3
            if len(prior) < offset_from_end + 2:
                return False, 1.0, 1.0
            row = prior.iloc[-offset_from_end]
            win10 = prior.iloc[max(0, len(prior) - offset_from_end - 10) : len(prior) - offset_from_end]
            if win10.empty:
                return False, 1.0, 1.0
            wv = float(win10["volume"].mean()) or 1.0
            wr = float(((win10["high"] - win10["low"]) / win10["close"].clip(lower=0.01)).mean() * 100.0) or 1.0
            r_pct = (float(row["high"]) - float(row["low"])) / max(0.01, float(row["close"])) * 100.0
            nr_r = round(r_pct / wr, 2)
            vr_r = round(float(row["volume"]) / wv, 2)
            return bool(nr_r <= 0.85 and vr_r <= 0.85), nr_r, vr_r

        c_d1, y_nr_ratio, y_vol_ratio = _is_prior_coil(1)
        c_d2, _, _ = _is_prior_coil(2)
        c_d3, _, _ = _is_prior_coil(3)
        prev_coil_days = 3 if (c_d1 and c_d2 and c_d3) else (2 if (c_d1 and c_d2) else (1 if c_d1 else 0))
        is_prev_coil = prev_coil_days >= 1

        p10_cur = prior.tail(10)
        p10_cur_vol = float(p10_cur["volume"].mean()) or 1.0
        p10_cur_rng = float(((p10_cur["high"] - p10_cur["low"]) / p10_cur["close"].clip(lower=0.01)).mean() * 100.0) or 1.0
        cur_rng_pct = (t_high - t_low) / max(0.01, t_close) * 100.0
        cur_nr_ratio = round(cur_rng_pct / p10_cur_rng, 2)
        cur_vol_ratio = round(t_vol / p10_cur_vol, 2)
        is_today_coil = bool(cur_nr_ratio <= 0.85 and cur_vol_ratio <= 0.85)
        cur_coil_days = (3 if (is_today_coil and c_d1 and c_d2) else (2 if (is_today_coil and c_d1) else (1 if is_today_coil else 0)))

        item = {
            "symbol": sym,
            "sector": sec,
            "ltp": round(t_close, 2),
            "open": round(t_open, 2),
            "prev_close": round(prev_close, 2),
            "pdh": round(pdh, 2),
            "pdl": round(pdl, 2),
            "y_nr_ratio": y_nr_ratio,
            "y_vol_ratio": y_vol_ratio,
            "prev_coil_days": prev_coil_days,
            "is_prev_coil": is_prev_coil,
            "cur_nr_ratio": cur_nr_ratio,
            "cur_vol_ratio": cur_vol_ratio,
            "cur_coil_days": cur_coil_days,
            "is_today_coil": is_today_coil,
            "high": round(t_high, 2),
            "low": round(t_low, 2),
            "vwap": round(vwap, 2),
            "above_vwap": bool(t_close >= vwap),
            "change_pct": round(chg_pct, 2),
            "gap_pct": round(gap_pct, 2),
            "rvol": round(rvol, 2),
            "r1": round(r1, 2),
            "s2": round(s2, 2),
            "box_days": best_box["box_days"],
            "box_hi": best_box["box_hi"],
            "box_lo": best_box["box_lo"],
            "range_pct": best_box["range_pct"],
            "range_vol_ratio": best_box["range_vol_ratio"],
            "range_status": range_status,
            "fut_buildup": oi_info["buildup"],
            "oi_change_pct": oi_info["oi_change_pct"],
            "open_eq_low": abs(t_open - t_low) / max(0.01, t_open) <= 0.002,
            "open_eq_high": abs(t_high - t_open) / max(0.01, t_open) <= 0.002,
            "prev_close_ref": prev_close,
            "grp_df": grp,
        }
        stock_rows.append(item)
        sector_buckets[sec].append(item)

    # 2. Nifty 50 Regime & Market Breadth
    advances = sum(1 for x in stock_rows if x["change_pct"] > 0)
    declines = sum(1 for x in stock_rows if x["change_pct"] < 0)
    total_st = max(1, len(stock_rows))
    breadth_pct = round(advances / total_st * 100.0, 1)
    market_avg_pct = round(float(np.mean([x["change_pct"] for x in stock_rows])) if stock_rows else 0.0, 2)

    nifty_info: dict[str, Any] = {
        "regime": "BULLISH" if breadth_pct >= 58.0 else ("BEARISH" if breadth_pct <= 42.0 else "SIDEWAYS"),
        "ltp": 0.0,
        "ema20": 0.0,
        "ema50": 0.0,
        "vwap": 0.0,
        "nifty_pct": market_avg_pct,
        "advances": advances,
        "declines": declines,
        "total": len(stock_rows),
        "breadth_pct": breadth_pct,
        "source": "F&O Breadth Proxy",
    }

    if target_date == today_str:
        n_reg = _compute_nifty_regime()
        if n_reg.get("nifty_ltp", 0) > 0:
            nifty_info.update({
                "regime": n_reg["nifty_regime"],
                "ltp": n_reg["nifty_ltp"],
                "ema20": n_reg["nifty_ema20"],
                "ema50": n_reg["nifty_ema50"],
                "vwap": n_reg["nifty_vwap"],
                "source": "NIFTY50 Live 5m",
            })
    if not df_nifty.empty:
        n_today = df_nifty[df_nifty["trade_date"] == target_date].sort_values("ts")
        n_prior = df_nifty[df_nifty["trade_date"] < target_date].sort_values("ts")
        if not n_today.empty:
            n_ltp = float(n_today["close"].iloc[-1])
            n_prev = float(n_prior["close"].iloc[-1]) if not n_prior.empty else float(n_today["open"].iloc[0])
            nifty_info["ltp"] = round(n_ltp, 2)
            nifty_info["nifty_pct"] = round((n_ltp - n_prev) / max(0.01, n_prev) * 100.0, 2)
            if len(df_nifty) >= 50:
                ema20 = float(df_nifty["close"].ewm(span=20, adjust=False).mean().iloc[-1])
                ema50 = float(df_nifty["close"].ewm(span=50, adjust=False).mean().iloc[-1])
                nifty_info["ema20"] = round(ema20, 2)
                nifty_info["ema50"] = round(ema50, 2)
                if n_ltp > ema20 and ema20 > ema50:
                    nifty_info["regime"] = "BULLISH"
                elif n_ltp < ema20 and ema20 < ema50:
                    nifty_info["regime"] = "BEARISH"
                else:
                    nifty_info["regime"] = "SIDEWAYS"
            nifty_info["source"] = "NIFTY50 5m"

    # 3. Sector Cards
    sectors_list: list[dict[str, Any]] = []
    for sec, items in sector_buckets.items():
        if len(items) < 2:
            continue
        adv = sum(1 for x in items if x["change_pct"] > 0)
        dec = sum(1 for x in items if x["change_pct"] < 0)
        bull_pct = round(adv / len(items) * 100.0, 1)
        avg_pct = round(float(np.mean([x["change_pct"] for x in items])), 2)
        vs_nifty = round(avg_pct - nifty_info["nifty_pct"], 2)
        direction = "BULLISH" if (bull_pct >= 55.0 and avg_pct > 0) else ("BEARISH" if (bull_pct <= 45.0 and avg_pct < 0) else "NEUTRAL")
        # Sort sector constituents: 2D/3D Coil first (3D -> 2D -> 1D -> 0) & Low-Gap first (<= 1.5%), then smallest |gap| & largest move
        clean_stocks = [
            {k: v for k, v in st.items() if k not in ("grp_df", "prev_close_ref")}
            for st in sorted(
                items,
                key=lambda z: (
                    1 if z.get("prev_coil_days", 0) >= 2 else 0,
                    z.get("prev_coil_days", 0),
                    1 if abs(z.get("gap_pct", 0.0)) <= 1.5 else 0,
                    -abs(z.get("gap_pct", 0.0)),
                    abs(z["change_pct"]),
                ),
                reverse=True,
            )
        ]
        sectors_list.append({
            "sector": sec,
            "bullish_pct": bull_pct,
            "advances": adv,
            "declines": dec,
            "total": len(items),
            "avg_pct": avg_pct,
            "vs_nifty": vs_nifty,
            "direction": direction,
            "stocks": clean_stocks,
        })
    # Sort sectors top-to-down by Bullish % and Avg % Move (strongest at top, weakest at bottom)
    sectors_list.sort(key=lambda s: (s["bullish_pct"], s["avg_pct"]), reverse=True)
    sector_dir_map = {s["sector"]: s for s in sectors_list}

    # 4. 15m Multi-Color Timeline Chart (Nifty50 + All Sectors on same canvas)
    timestamps = sorted(today_bars["b_hhmm"].unique())
    sector_series: dict[str, list[float]] = {}
    nifty_series: list[float] = []

    # Check if sector_trend_snapshots has >= 3 points for target_date
    snap_used = False
    try:
        with db.connect() as conn:
            s_rows = conn.execute(
                """
                SELECT hhmm, nifty_ltp, sector, sector_pct
                FROM sector_trend_snapshots
                WHERE trade_date = ?
                ORDER BY ts ASC
                """,
                (target_date,),
            ).fetchall()
        if len(s_rows) >= 15:
            ts_set = sorted({r["hhmm"] for r in s_rows})
            if len(ts_set) >= 3:
                snap_used = True
                timestamps = ts_set
                n_by_t = {r["hhmm"]: float(r["nifty_ltp"] or 0) for r in s_rows if r["nifty_ltp"]}
                n_base = n_by_t.get(timestamps[0], 0.0)
                nifty_series = [
                    round((n_by_t.get(t, n_base) - n_base) / max(1.0, n_base) * 100.0, 2) if n_base > 0 else 0.0
                    for t in timestamps
                ]
                sec_grid: dict[str, dict[str, float]] = defaultdict(dict)
                for r in s_rows:
                    sec_grid[r["sector"]][r["hhmm"]] = round(float(r["sector_pct"] or 0.0), 2)
                for sec, tmap in sec_grid.items():
                    last_v = 0.0
                    arr = []
                    for t in timestamps:
                        if t in tmap:
                            last_v = tmap[t]
                        arr.append(last_v)
                    sector_series[sec] = arr
    except Exception:
        pass

    from app.market_recorder import get_oi_spurts_map_sync
    spurt_map = get_oi_spurts_map_sync(target_date)

    if not snap_used and timestamps:
        # Build 15m series cleanly from 5m candles
        sym_15m: dict[str, dict[str, float]] = {}
        for st in stock_rows:
            g = st["grp_df"]
            prev_c = st["prev_close_ref"]
            b_last = g.groupby("b_hhmm")["close"].last()
            sym_15m[st["symbol"]] = {t: round((float(c) - prev_c) / prev_c * 100.0, 2) for t, c in b_last.items()}

        for sec, items in sector_buckets.items():
            if len(items) < 2:
                continue
            arr = []
            for t in timestamps:
                vals = [sym_15m[x["symbol"]].get(t) for x in items if t in sym_15m.get(x["symbol"], {})]
                arr.append(round(float(np.mean(vals)), 2) if vals else (arr[-1] if arr else 0.0))
            sector_series[sec] = arr

        # Nifty series
        if not df_nifty.empty:
            n_today = df_nifty[df_nifty["trade_date"] == target_date].copy()
            n_prior = df_nifty[df_nifty["trade_date"] < target_date].sort_values("ts")
            if not n_today.empty:
                n_prev = float(n_prior["close"].iloc[-1]) if not n_prior.empty else float(n_today["open"].iloc[0])
                n_today["min_of_day"] = n_today["hhmm"].str.slice(0, 2).astype(int) * 60 + n_today["hhmm"].str.slice(3, 5).astype(int)
                n_today["b_hhmm"] = ((n_today["min_of_day"] // 15) * 15).apply(lambda m: f"{m // 60:02d}:{m % 60:02d}")
                nb = n_today.groupby("b_hhmm")["close"].last()
                last_nv = 0.0
                for t in timestamps:
                    if t in nb.index:
                        last_nv = round((float(nb.loc[t]) - n_prev) / max(0.01, n_prev) * 100.0, 2)
                    nifty_series.append(last_nv)
        if not nifty_series:
            for i in range(len(timestamps)):
                vals = [arr[i] for arr in sector_series.values() if i < len(arr)]
                nifty_series.append(round(float(np.mean(vals)), 2) if vals else 0.0)

    # 5. Top-10 Stocks from the Most Aligned Top 2 Sectors (Low Gap prioritized, High Gap penalized to lower rank)
    regime = nifty_info["regime"]
    target_dir = "LONG" if regime == "BULLISH" else ("SHORT" if regime == "BEARISH" else "BOTH")

    if regime == "BULLISH":
        aligned_secs = sorted(sectors_list, key=lambda s: (s["bullish_pct"], s["avg_pct"]), reverse=True)[:2]
    elif regime == "BEARISH":
        aligned_secs = sorted(sectors_list, key=lambda s: (s["bullish_pct"], s["avg_pct"]))[:2]
    else:
        aligned_secs = sorted(
            sectors_list,
            key=lambda s: (abs(s["bullish_pct"] - 50.0), abs(s["avg_pct"])),
            reverse=True,
        )[:2]
    top2_sector_names = [s["sector"] for s in aligned_secs]
    top2_set = set(top2_sector_names)

    candidates: list[dict[str, Any]] = []
    for st in stock_rows:
        if st["sector"] not in top2_set:
            continue

        sec_info = sector_dir_map.get(st["sector"])
        if not sec_info:
            continue

        # Determine candidate direction aligned with sector & Nifty
        cand_dir = "LONG" if sec_info["avg_pct"] >= 0 else "SHORT"
        if target_dir != "BOTH" and cand_dir != target_dir:
            continue
        if (cand_dir == "LONG" and st["change_pct"] <= 0) or (cand_dir == "SHORT" and st["change_pct"] >= 0):
            continue

        is_high_gap = abs(st["gap_pct"]) > 1.5

        # Sector must support stock & Nifty direction
        if cand_dir == "LONG":
            r1_s2_hit = st["ltp"] > st["r1"]
            oi_ok = st["fut_buildup"] in ("LONG_BUILDUP", "SHORT_COVERING")
            oi_conflict = st["fut_buildup"] in ("SHORT_BUILDUP", "LONG_UNWINDING")
            entry_px = st["ltp"]
            sl_px = round(max(st["box_hi"] * 0.996, st["vwap"] * 0.995, entry_px * 0.988), 2)
            if sl_px >= entry_px:
                sl_px = round(entry_px * 0.99, 2)
            risk = max(0.5, entry_px - sl_px)
            t1_px = round(entry_px + 1.5 * risk, 2)
            t2_px = round(entry_px + 2.5 * risk, 2)
            signal_label = "BUY CE" if regime == "BULLISH" else "CE (SIDEWAYS)"
        else:
            r1_s2_hit = st["ltp"] < st["s2"]
            oi_ok = st["fut_buildup"] in ("SHORT_BUILDUP", "LONG_UNWINDING")
            oi_conflict = st["fut_buildup"] in ("LONG_BUILDUP", "SHORT_COVERING")
            entry_px = st["ltp"]
            sl_px = round(min(st["box_lo"] * 1.004, st["vwap"] * 1.005, entry_px * 1.012), 2)
            if sl_px <= entry_px:
                sl_px = round(entry_px * 1.01, 2)
            risk = max(0.5, sl_px - entry_px)
            t1_px = round(entry_px - 1.5 * risk, 2)
            t2_px = round(entry_px - 2.5 * risk, 2)
            signal_label = "BUY PE" if regime == "BEARISH" else "PE (SIDEWAYS)"

        # Rule-based quality score (NOT win probability)
        score = 40
        reasons: list[str] = [f"{st['sector']} aligned ({sec_info['avg_pct']:+.2f}%)"]
        if (cand_dir == "LONG" and st["range_status"] == "BREAKOUT") or (cand_dir == "SHORT" and st["range_status"] == "BREAKDOWN"):
            score += 18
            reasons.append(f"{st['box_days']}D Box {st['range_status'].title()}")
        if st["range_vol_ratio"] >= 1.15:
            score += 15
            reasons.append(f"Heavy Range Vol {st['range_vol_ratio']}x")
        if st["rvol"] >= 1.5:
            score += 10
            reasons.append(f"Intraday RVOL {st['rvol']}x")
        if r1_s2_hit:
            score += 8
            reasons.append("R1 Breakout" if cand_dir == "LONG" else "S2 Breakdown")
        if oi_ok:
            score += 9
            reasons.append(st["fut_buildup"].replace("_", " ").title())
        elif oi_conflict:
            score -= 10
            reasons.append(f"OI Conflict ({st['fut_buildup'].replace('_', ' ').title()})")

        if is_high_gap:
            score -= 25
            reasons.append(f"⚠️ High Gap ({st['gap_pct']:+.2f}%)")

        # 5m Candle Pattern & Exhaustion Spike Check (55-session backtest rules)
        g_df = st["grp_df"]
        last_b = g_df.iloc[-1]
        prev_b = g_df.iloc[-2] if len(g_df) >= 2 else last_b
        bo_o, bo_h, bo_l, bo_c = float(last_b["open"]), float(last_b["high"]), float(last_b["low"]), float(last_b["close"])
        bo_rng = max(1e-6, bo_h - bo_l)
        bo_body_pct = abs(bo_c - bo_o) / bo_rng
        bo_up_wick = (bo_h - max(bo_o, bo_c)) / bo_rng
        bo_lo_wick = (min(bo_o, bo_c) - bo_l) / bo_rng
        rej_w = bo_lo_wick if cand_dir == "LONG" else bo_up_wick
        opp_w = bo_up_wick if cand_dir == "LONG" else bo_lo_wick
        if rej_w >= 0.50 and bo_body_pct <= 0.35:
            candle_pat = "PIN_BAR_REJECTION"
        elif bo_body_pct >= 0.68 and opp_w <= 0.18:
            candle_pat = "STRONG_MARUBOZU"
        elif (
            (cand_dir == "LONG" and bo_c > bo_o and float(prev_b["close"]) < float(prev_b["open"]) and bo_c >= float(prev_b["open"]) and bo_o <= float(prev_b["close"]))
            or (cand_dir == "SHORT" and bo_c < bo_o and float(prev_b["close"]) > float(prev_b["open"]) and bo_c <= float(prev_b["open"]) and bo_o >= float(prev_b["close"]))
        ) and bo_body_pct >= 0.45:
            candle_pat = "ENGULFING"
        elif opp_w >= 0.40:
            candle_pat = "WICKY_WEAK"
        else:
            candle_pat = "STANDARD_CLOSE"

        avg_bar_vol = float(g_df["volume"].iloc[:12].mean()) or 1.0
        bar_rvol = round(float(last_b["volume"]) / avg_bar_vol, 2)
        exhaustion_spike = bar_rvol >= 1.8

        if candle_pat in ("PIN_BAR_REJECTION", "STRONG_MARUBOZU"):
            score += 8
            reasons.append(f"🔥 {candle_pat.replace('_', ' ').title()}")
        if exhaustion_spike:
            score -= 10
            reasons.append(f"⚠️ Exhaustion Bar Spike ({bar_rvol}x)")

        score = max(0, min(100, score))
        rupee_move = round(st["ltp"] - st["prev_close"], 2)

        candidates.append({
            "symbol": st["symbol"],
            "sector": st["sector"],
            "direction": cand_dir,
            "signal": signal_label,
            "ltp": st["ltp"],
            "change_pct": st["change_pct"],
            "rupee_move": rupee_move,
            "gap_pct": st["gap_pct"],
            "high_gap": is_high_gap,
            "candle_pattern": candle_pat,
            "bar_rvol": bar_rvol,
            "exhaustion_spike": exhaustion_spike,
            "rvol": st["rvol"],
            "vwap": st["vwap"],
            "above_vwap": st["above_vwap"],
            "box_days": st["box_days"],
            "box_hi": st["box_hi"],
            "box_lo": st["box_lo"],
            "range_pct": st["range_pct"],
            "range_vol_ratio": st["range_vol_ratio"],
            "range_status": st["range_status"],
            "r1": st["r1"],
            "s2": st["s2"],
            "r1_s2_hit": r1_s2_hit,
            "fut_buildup": st["fut_buildup"],
            "oi_change_pct": st["oi_change_pct"],
            "entry_price": entry_px,
            "stop_loss": sl_px,
            "target_1": t1_px,
            "target_2": t2_px,
            "rr_ratio": "1:1.5 / 1:2.5",
            "rule_score": score,
            "reasons": reasons,
            "sector_avg_pct": sec_info["avg_pct"],
            "sector_bullish_pct": sec_info["bullish_pct"],
            "option_contract": None,
        })

    # Prioritize Low-Gap stocks first, then by rule_score, % move, RVOL (High-Gap pushed to lower rank)
    candidates.sort(
        key=lambda x: (0 if x.get("high_gap") else 1, x["rule_score"], abs(x["change_pct"]), x["rvol"]),
        reverse=True,
    )
    top10 = candidates[:10]

    # 6. Coil Watchlist: (A) D-1 Coil stocks breaking out today & (B) Today's Coil stocks for tomorrow
    coil_today_breakouts: list[dict[str, Any]] = []
    coil_tomorrow_watchlist: list[dict[str, Any]] = []
    for st in stock_rows:
        if st.get("is_prev_coil") and abs(st["gap_pct"]) <= 1.5:
            bo_dir = None
            if st["ltp"] > st["pdh"] and st["above_vwap"]:
                bo_dir = "LONG"
            elif st["ltp"] < st["pdl"] and not st["above_vwap"]:
                bo_dir = "SHORT"
            if bo_dir:
                sec_i = sector_dir_map.get(st["sector"], {})
                coil_today_breakouts.append({
                    "symbol": st["symbol"],
                    "sector": st["sector"],
                    "direction": bo_dir,
                    "ltp": st["ltp"],
                    "change_pct": st["change_pct"],
                    "gap_pct": st["gap_pct"],
                    "rvol": st["rvol"],
                    "pdh": st["pdh"],
                    "pdl": st["pdl"],
                    "y_nr_ratio": st["y_nr_ratio"],
                    "y_vol_ratio": st["y_vol_ratio"],
                    "coil_days": st["prev_coil_days"],
                    "sector_avg_pct": sec_i.get("avg_pct", 0.0),
                    "fut_buildup": st["fut_buildup"],
                })
        if st.get("is_today_coil"):
            coil_tomorrow_watchlist.append({
                "symbol": st["symbol"],
                "sector": st["sector"],
                "ltp": st["ltp"],
                "change_pct": st["change_pct"],
                "cur_nr_ratio": st["cur_nr_ratio"],
                "cur_vol_ratio": st["cur_vol_ratio"],
                "coil_days": st["cur_coil_days"],
                "coil_tightness": round(st["cur_nr_ratio"] * st["cur_vol_ratio"], 3),
                "watch_above_pdh": st["high"],
                "watch_below_pdl": st["low"],
                "vwap": st["vwap"],
            })

    coil_today_breakouts.sort(key=lambda x: (x["coil_days"], abs(x["change_pct"])), reverse=True)
    coil_tomorrow_watchlist.sort(key=lambda x: (-x["coil_days"], x["coil_tightness"]))

    return {
        "ok": True,
        "target_date": target_date,
        "is_today": target_date == today_str,
        "available_dates": avail_dates,
        "nifty": nifty_info,
        "timeline_chart": {
            "timestamps": timestamps,
            "nifty_series": nifty_series,
            "sector_series": sector_series,
            "source": "snapshots" if snap_used else "5m_candles",
        },
        "sectors": sectors_list,
        "top2_aligned_sectors": top2_sector_names,
        "top10_setups": top10,
        "top5_setups": top10[:5],
        "coil_today_breakouts": coil_today_breakouts[:15],
        "coil_tomorrow_watchlist": coil_tomorrow_watchlist[:15],
    }


async def get_sector_pulse_radar(
    target_date: str | None = None,
    include_options: bool = True,
    force_recompute: bool = False,
) -> dict[str, Any]:
    cache_key = f"sector_pulse:{target_date or '__latest__'}"
    if not force_recompute:
        db_c = db.get_radar_cache(cache_key)
        if db_c and isinstance(db_c.get("payload"), dict) and db_c["payload"].get("ok"):
            return db_c["payload"]

    res = await asyncio.to_thread(_compute_sector_pulse_sync, target_date)
    if not res.get("ok"):
        return res

    # Enrich Top-10 with live ATM/ITM Option Contract only when viewing today
    if include_options and res.get("is_today") and res.get("top10_setups"):
        from app.dhan_client import dhan_client

        async def _fetch_opt(item: dict[str, Any]) -> None:
            try:
                oc = await asyncio.wait_for(dhan_client.get_option_chain(item["symbol"]), timeout=3.0)
                if not isinstance(oc, dict):
                    return
                opt_type = "CE" if item["direction"] == "LONG" else "PE"
                strikes = oc.get("strikes") or oc.get("chain") or []
                ltp = float(item["ltp"])
                best = None
                best_dist = 1e18
                for row in strikes:
                    sk = float(row.get("strike") or 0)
                    if sk <= 0:
                        continue
                    leg = row.get(opt_type.lower()) or row.get(opt_type) or {}
                    opt_ltp = float(leg.get("ltp") or leg.get("last_price") or 0)
                    if opt_ltp <= 0:
                        continue
                    dist = abs(sk - ltp)
                    if dist < best_dist:
                        best_dist = dist
                        bid = float(leg.get("bid") or 0)
                        ask = float(leg.get("ask") or 0)
                        spread_pct = round((ask - bid) / max(0.05, opt_ltp) * 100.0, 2) if (bid > 0 and ask > 0) else None
                        best = {
                            "option_type": opt_type,
                            "strike": sk,
                            "expiry": oc.get("expiry") or "",
                            "ltp": round(opt_ltp, 2),
                            "oi": int(leg.get("oi") or 0),
                            "volume": int(leg.get("volume") or 0),
                            "iv": round(float(leg.get("iv") or 0), 2),
                            "bid": bid,
                            "ask": ask,
                            "spread_pct": spread_pct,
                            "lot_size": int(oc.get("lot_size") or 0),
                            "source": oc.get("source") or "LIVE",
                        }
                if best:
                    item["option_contract"] = best
            except Exception:
                pass

        await asyncio.gather(*[_fetch_opt(it) for it in res["top10_setups"]], return_exceptions=True)

    try:
        src_ts = db.get_max_candle_ts("5m")
        actual_d = str(res.get("target_date") or target_date or "")
        if actual_d:
            db.set_radar_cache(f"sector_pulse:{actual_d}", actual_d, res, source_max_ts=src_ts)
        if target_date is None:
            db.set_radar_cache("sector_pulse:__latest__", actual_d, res, source_max_ts=src_ts)
    except Exception:
        pass

    return res


def _compute_coil_radar_sync(target_date: str | None = None) -> dict[str, Any]:
    avail_dates = _get_trading_dates_desc(30)
    now_ist = datetime.datetime.now(TZ_IST)
    today_str = now_ist.date().isoformat()
    if not target_date:
        target_date = avail_dates[0] if avail_dates else today_str

    df_all = _load_universe_5m_window(target_date, lookback_days=22)
    if df_all.empty:
        return {
            "ok": False,
            "target_date": target_date,
            "available_dates": avail_dates,
            "eod_ready": False,
            "d1_predictions": [],
            "today_breakouts": [],
            "tomorrow_watchlist": [],
        }

    from app.playbook_engine import is_valid_fno_symbol
    valid_syms = {str(s) for s in df_all["symbol"].unique() if s != "NIFTY50" and is_valid_fno_symbol(str(s))}
    df_stocks = df_all[df_all["symbol"].isin(valid_syms)].copy()

    daily_df = (
        df_stocks.groupby(["symbol", "trade_date"], as_index=False)
        .agg(open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"), volume=("volume", "sum"))
        .sort_values(["symbol", "trade_date"])
    )
    today_bars = df_stocks[df_stocks["trade_date"] == target_date].copy()
    if today_bars.empty:
        target_date = sorted(df_stocks["trade_date"].unique())[-1]
        today_bars = df_stocks[df_stocks["trade_date"] == target_date].copy()

    from app.market_recorder import get_oi_spurts_map_sync, get_latest_option_oi_map_sync
    fut_oi_map = _load_futures_oi_map(target_date)
    spurt_map = get_oi_spurts_map_sync(target_date)
    opt_oi_map = get_latest_option_oi_map_sync(target_date)
    prior_by_sym = {sym: grp.tail(20) for sym, grp in daily_df[daily_df["trade_date"] < target_date].groupby("symbol")}
    today_by_sym = {sym: grp.sort_values("ts").reset_index(drop=True) for sym, grp in today_bars.groupby("symbol")}

    d1_predictions: list[dict[str, Any]] = []
    today_breakouts: list[dict[str, Any]] = []
    tomorrow_watchlist: list[dict[str, Any]] = []

    for sym, g in today_by_sym.items():
        prior = prior_by_sym.get(sym)
        if prior is None or len(prior) < 12 or g.empty:
            continue
        sec = _SECTOR_MAP.get(sym, "OTHERS")
        prev_day = prior.iloc[-1]
        pdh, pdl, pdc = float(prev_day["high"]), float(prev_day["low"]), float(prev_day["close"])
        if pdc <= 0:
            continue

        def _coil_at(off: int) -> tuple[bool, float, float]:
            if len(prior) < off + 2:
                return False, 1.0, 1.0
            row = prior.iloc[-off]
            win10 = prior.iloc[max(0, len(prior) - off - 10) : len(prior) - off]
            if win10.empty:
                return False, 1.0, 1.0
            wv = float(win10["volume"].mean()) or 1.0
            wr = float(((win10["high"] - win10["low"]) / win10["close"].clip(lower=0.01)).mean() * 100.0) or 1.0
            r_pct = (float(row["high"]) - float(row["low"])) / max(0.01, float(row["close"])) * 100.0
            nr_r = round(r_pct / wr, 2)
            vr_r = round(float(row["volume"]) / wv, 2)
            return bool(nr_r <= 0.85 and vr_r <= 0.85), nr_r, vr_r

        c1, y_nr, y_vol = _coil_at(1)
        c2, _, _ = _coil_at(2)
        c3, _, _ = _coil_at(3)
        prev_coil_days = 3 if (c1 and c2 and c3) else (2 if (c1 and c2) else (1 if c1 else 0))

        t_o, t_c = float(g["open"].iloc[0]), float(g["close"].iloc[-1])
        t_h, t_l = float(g["high"].max()), float(g["low"].min())
        t_vol = float(g["volume"].sum())
        gap_pct = round((t_o - pdc) / pdc * 100.0, 2)
        chg_pct = round((t_c - pdc) / pdc * 100.0, 2)
        oi_info = fut_oi_map.get(sym, {"buildup": "NEUTRAL", "oi_change_pct": 0.0})

        tp = (g["high"] + g["low"] + g["close"]) / 3.0
        g = g.copy()
        g["vwap"] = (tp * g["volume"]).cumsum() / g["volume"].cumsum().replace(0, 1.0)

        # 1) D-1 Coil Prediction + 09:15+ Bar-by-Bar Breakout Verification
        if prev_coil_days >= 1:
            today_status = "⚠️ High Gap" if abs(gap_pct) > 1.5 else "⏳ Waiting"
            if abs(gap_pct) <= 1.5:
                for i in range(0, len(g)):
                    b = g.iloc[i]
                    o, h, l, c, vw = float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"]), float(b["vwap"])
                    bo_dir = None
                    if c > pdh and c > o and c > vw:
                        bo_dir = "LONG"
                        sl = round(max(l * 0.9985, c * 0.992), 2)
                        risk = max(0.2, c - sl)
                        t1 = round(c + 1.5 * risk, 2)
                    elif c < pdl and c < o and c < vw:
                        bo_dir = "SHORT"
                        sl = round(min(h * 1.0015, c * 1.008), 2)
                        risk = max(0.2, sl - c)
                        t1 = round(c - 1.5 * risk, 2)
                    if bo_dir is None:
                        continue

                    # Evaluate post-trigger outcome
                    outcome = "RUNNING"
                    hit_t = None
                    for k in range(i + 1, len(g)):
                        fb = g.iloc[k]
                        if (bo_dir == "LONG" and float(fb["low"]) <= sl) or (bo_dir == "SHORT" and float(fb["high"]) >= sl):
                            outcome = "STOPPED_OUT"
                            hit_t = str(fb["hhmm"])
                            break
                        if (bo_dir == "LONG" and float(fb["high"]) >= t1) or (bo_dir == "SHORT" and float(fb["low"]) <= t1):
                            outcome = "TARGET_HIT"
                            hit_t = str(fb["hhmm"])
                            break
                    pnl_pct = round(((t_c - c) / c * 100.0) if bo_dir == "LONG" else ((c - t_c) / c * 100.0), 2)
                    if outcome == "TARGET_HIT":
                        out_lbl = f"✅ Target ({hit_t})"
                    elif outcome == "STOPPED_OUT":
                        out_lbl = f"❌ SL Hit ({hit_t})"
                    else:
                        out_lbl = f"⚡ Running ({pnl_pct:+.2f}%)"
                    today_status = out_lbl

                    # Compute breakout bar RVOL & extension for SL-blocker tagging
                    avg_v5 = float(g["volume"].iloc[max(0, i - 5) : i].mean()) if i > 0 else float(g["volume"].iloc[:6].mean())
                    bar_rvol = round(float(b["volume"]) / max(1.0, avg_v5), 2)
                    ext_pct = round(((c - pdh) / pdh * 100.0) if bo_dir == "LONG" else ((pdl - c) / pdl * 100.0), 2)
                    exhaustion_spike = bar_rvol >= 2.0
                    overextended = ext_pct > 0.60
                    is_clean = not exhaustion_spike

                    from app.stock_character_engine import score_bar_character_ai
                    p10_v_coil = float(prior.tail(10)["volume"].mean()) or 1.0
                    char_prob, char_type = score_bar_character_ai(sym, g, i, pdh, pdl, pdc, p10_v_coil, prev_coil_days)
                    opt_bias = opt_oi_map.get(sym, {}).get("oi_bias", "")
                    oi_conflict = (bo_dir == "LONG" and opt_bias == "BEARISH_OI") or (bo_dir == "SHORT" and opt_bias == "BULLISH_OI")
                    if oi_conflict:
                        break

                    today_breakouts.append({
                        "symbol": sym,
                        "sector": sec,
                        "coil_days": prev_coil_days,
                        "direction": bo_dir,
                        "signal": "BUY CE" if bo_dir == "LONG" else "BUY PE",
                        "trigger_time": f"{b['hhmm']} IST",
                        "epoch_ts": int(b["ts"]),
                        "entry_price": round(c, 2),
                        "stop_loss": sl,
                        "target_1": t1,
                        "ltp": round(t_c, 2),
                        "pnl_pct": pnl_pct,
                        "outcome": outcome,
                        "outcome_label": out_lbl,
                        "fut_buildup": oi_info["buildup"],
                        "bar_rvol": bar_rvol,
                        "ext_pct": ext_pct,
                        "exhaustion_spike": exhaustion_spike,
                        "overextended": overextended,
                        "is_clean": is_clean,
                        "oi_spurt_pct": spurt_map.get(sym, {}).get("oi_spurt_pct", 0.0),
                        "opt_oi_bias": opt_oi_map.get(sym, {}).get("oi_bias", ""),
                        "char_ai_prob": char_prob,
                        "char_type": char_type,
                    })
                    break

            d1_predictions.append({
                "symbol": sym,
                "sector": sec,
                "coil_days": prev_coil_days,
                "y_nr_ratio": y_nr,
                "y_vol_ratio": y_vol,
                "tightness": round(y_nr * y_vol, 3),
                "pdh": round(pdh, 2),
                "pdl": round(pdl, 2),
                "ltp": round(t_c, 2),
                "change_pct": chg_pct,
                "gap_pct": gap_pct,
                "today_status": today_status,
            })

        # 2) Today's Coil for Tomorrow (D+1, ready by 4 PM EOD)
        p10_cur = prior.tail(10)
        p10_cv = float(p10_cur["volume"].mean()) or 1.0
        p10_cr = float(((p10_cur["high"] - p10_cur["low"]) / p10_cur["close"].clip(lower=0.01)).mean() * 100.0) or 1.0
        cur_nr = round(((t_h - t_l) / max(0.01, t_c) * 100.0) / p10_cr, 2)
        cur_vol = round(t_vol / p10_cv, 2)
        if cur_nr <= 0.85 and cur_vol <= 0.85:
            cur_coil_days = 3 if (c1 and c2) else (2 if c1 else 1)
            tomorrow_watchlist.append({
                "symbol": sym,
                "sector": sec,
                "coil_days": cur_coil_days,
                "cur_nr_ratio": cur_nr,
                "cur_vol_ratio": cur_vol,
                "tightness": round(cur_nr * cur_vol, 3),
                "ltp": round(t_c, 2),
                "change_pct": chg_pct,
                "watch_above_pdh": round(t_h, 2),
                "watch_below_pdl": round(t_l, 2),
                "vwap": round(float(g["vwap"].iloc[-1]), 2),
            })

    d1_predictions.sort(key=lambda x: (-x["coil_days"], x["tightness"]))
    today_breakouts.sort(key=lambda x: (x["epoch_ts"], x["coil_days"]), reverse=True)
    tomorrow_watchlist.sort(key=lambda x: (-x["coil_days"], x["tightness"]))

    is_today = target_date == today_str
    eod_ready = (not is_today) or (now_ist.hour >= 16)

    return {
        "ok": True,
        "target_date": target_date,
        "is_today": is_today,
        "eod_ready": eod_ready,
        "available_dates": avail_dates,
        "d1_predictions": d1_predictions,
        "today_breakouts": today_breakouts,
        "tomorrow_watchlist": tomorrow_watchlist,
    }


_COIL_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_SM_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def _compute_smart_money_radar_sync(target_date: str | None = None) -> dict[str, Any]:
    avail_dates = _get_trading_dates_desc(30)
    now_ist = datetime.datetime.now(TZ_IST)
    today_str = now_ist.date().isoformat()
    if not target_date:
        target_date = avail_dates[0] if avail_dates else today_str

    df_all = _load_universe_5m_window(target_date, lookback_days=22)
    if df_all.empty:
        return {
            "ok": False,
            "target_date": target_date,
            "available_dates": avail_dates,
            "signals": [],
            "summary": {},
        }

    from app.playbook_engine import is_valid_fno_symbol
    valid_syms = {str(s) for s in df_all["symbol"].unique() if s != "NIFTY50" and is_valid_fno_symbol(str(s))}
    df_stocks = df_all[df_all["symbol"].isin(valid_syms)].copy()

    daily_df = (
        df_stocks.groupby(["symbol", "trade_date"], as_index=False)
        .agg(open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"), volume=("volume", "sum"))
        .sort_values(["symbol", "trade_date"])
    )
    prior_daily = daily_df[daily_df["trade_date"] < target_date]
    today_5m = df_stocks[df_stocks["trade_date"] == target_date].sort_values(["symbol", "ts"])
    if today_5m.empty:
        return {
            "ok": False,
            "target_date": target_date,
            "available_dates": avail_dates,
            "signals": [],
            "summary": {},
        }

    prior_by_sym = {s: g.reset_index(drop=True) for s, g in prior_daily.groupby("symbol")}
    today_by_sym = {s: g.reset_index(drop=True) for s, g in today_5m.groupby("symbol")}

    # Point-in-time sector % move by bar index (no look-ahead)
    sec_bar_moves: dict[str, dict[int, list[float]]] = defaultdict(lambda: defaultdict(list))
    for sym, g in today_by_sym.items():
        prior = prior_by_sym.get(sym)
        if prior is None or prior.empty:
            continue
        pdc = float(prior.iloc[-1]["close"])
        if pdc <= 0:
            continue
        sec = _SECTOR_MAP.get(sym, "OTHERS")
        for k in range(min(len(g), 75)):
            sec_bar_moves[sec][k].append((float(g.iloc[k]["close"]) - pdc) / pdc * 100.0)

    # Latest futures OI buildup map for target_date if available
    oi_map: dict[str, dict[str, Any]] = {}
    try:
        t_start = int(datetime.datetime.combine(datetime.date.fromisoformat(target_date), datetime.time(0, 0), tzinfo=TZ_IST).timestamp())
        t_end = int(datetime.datetime.combine(datetime.date.fromisoformat(target_date), datetime.time(23, 59), tzinfo=TZ_IST).timestamp())
        with db.connect() as conn:
            oi_rows = conn.execute(
                "SELECT symbol, buildup_type, delta_oi_pct FROM futures_5m_oi "
                "WHERE ts BETWEEN ? AND ? ORDER BY ts ASC",
                (t_start, t_end),
            ).fetchall()
        for r in oi_rows:
            oi_map[str(r["symbol"])] = {
                "buildup": str(r["buildup_type"] or "NEUTRAL"),
                "delta_oi_pct": round(float(r["delta_oi_pct"] or 0.0), 2),
            }
    except Exception:
        pass

    from app.market_recorder import get_oi_spurts_map_sync
    spurt_map = get_oi_spurts_map_sync(target_date)

    signals: list[dict[str, Any]] = []
    for sym, g in today_by_sym.items():
        prior = prior_by_sym.get(sym)
        if prior is None or len(prior) < 12 or g.empty:
            continue
        sec = _SECTOR_MAP.get(sym, "OTHERS")
        prev_day = prior.iloc[-1]
        pdh, pdl, pdc = float(prev_day["high"]), float(prev_day["low"]), float(prev_day["close"])
        if pdc <= 0:
            continue

        def _coil_at(off: int) -> bool:
            if len(prior) < off + 2:
                return False
            row = prior.iloc[-off]
            win10 = prior.iloc[max(0, len(prior) - off - 10) : len(prior) - off]
            if win10.empty:
                return False
            wv = float(win10["volume"].mean()) or 1.0
            wr = float(((win10["high"] - win10["low"]) / win10["close"].clip(lower=0.01)).mean() * 100.0) or 1.0
            r_pct = (float(row["high"]) - float(row["low"])) / max(0.01, float(row["close"])) * 100.0
            return bool((r_pct / wr) <= 0.85 and (float(row["volume"]) / wv) <= 0.85)

        c1 = _coil_at(1)
        c2 = _coil_at(2)
        c3 = _coil_at(3)
        coil_days = 3 if (c1 and c2 and c3) else (2 if (c1 and c2) else (1 if c1 else 0))

        p10_vol = float(prior.tail(10)["volume"].mean()) or 1.0
        d1_clv = round((pdc - pdl) / max(1e-6, pdh - pdl), 2)

        t_o, t_c = float(g["open"].iloc[0]), float(g["close"].iloc[-1])
        gap_pct = round((t_o - pdc) / pdc * 100.0, 2)
        if abs(gap_pct) > 2.0:
            continue

        g = g.copy()
        tp = (g["high"] + g["low"] + g["close"]) / 3.0
        g["vwap"] = (tp * g["volume"]).cumsum() / g["volume"].cumsum().replace(0, 1.0)
        chg_pct = round((t_c - pdc) / pdc * 100.0, 2)
        oi_info = oi_map.get(sym, {"buildup": "N/A", "delta_oi_pct": 0.0})

        matched = False
        # Scan early-to-mid session for confirmed Institutional Footprint breakout
        for i in range(1, min(len(g), 25)):
            b = g.iloc[i]
            o, h, l, c, vw = float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"]), float(b["vwap"])
            rng = max(1e-6, h - l)
            body_pct = abs(c - o) / rng
            if body_pct < 0.55:
                continue

            cum_vol = float(g["volume"].iloc[: i + 1].sum())
            cum_to_cr = round(float((g["close"].iloc[: i + 1] * g["volume"].iloc[: i + 1]).sum()) / 1e7, 2)
            exp_vol = p10_vol * ((i + 1) / 75.0)
            rvol_day = round(cum_vol / max(1.0, exp_vol), 2)
            if not (1.4 <= rvol_day <= 5.0):
                continue

            bo_dir = None
            if c > pdh and c > o and c > vw:
                bo_dir = "LONG"
                sl = round(max(l * 0.9985, c * 0.992), 2)
                risk = max(0.2, c - sl)
                t1 = round(c + 1.5 * risk, 2)
            elif c < pdl and c < o and c < vw:
                bo_dir = "SHORT"
                sl = round(min(h * 1.0015, c * 1.008), 2)
                risk = max(0.2, sl - c)
                t1 = round(c - 1.5 * risk, 2)
            if bo_dir is None:
                continue

            sec_vals = sec_bar_moves[sec].get(i, [])
            sec_avg = round(sum(sec_vals) / len(sec_vals), 2) if sec_vals else 0.0
            sec_ok = (bo_dir == "LONG" and sec_avg >= 0.30) or (bo_dir == "SHORT" and sec_avg <= -0.30)

            outcome = "OPEN"
            hit_t = ""
            for _, fb in g.iloc[i + 1 :].iterrows():
                if (bo_dir == "LONG" and float(fb["low"]) <= sl) or (bo_dir == "SHORT" and float(fb["high"]) >= sl):
                    outcome = "STOPPED_OUT"
                    hit_t = str(fb["hhmm"])
                    break
                if (bo_dir == "LONG" and float(fb["high"]) >= t1) or (bo_dir == "SHORT" and float(fb["low"]) <= t1):
                    outcome = "TARGET_HIT"
                    hit_t = str(fb["hhmm"])
                    break
            pnl_pct = round(((t_c - c) / c * 100.0) if bo_dir == "LONG" else ((c - t_c) / c * 100.0), 2)
            out_lbl = f"✅ 1.5R ({hit_t})" if outcome == "TARGET_HIT" else (f"❌ SL ({hit_t})" if outcome == "STOPPED_OUT" else f"⚡ Live ({pnl_pct:+.2f}%)")

            sm_score = min(100, int(round(
                min(35.0, rvol_day * 10.0)
                + (25.0 if coil_days >= 2 else (10.0 if coil_days == 1 else 0.0))
                + (20.0 if sec_ok else 0.0)
                + min(10.0, cum_to_cr * 0.2)
                + (10.0 if body_pct >= 0.70 else 5.0)
            )))

            signals.append({
                "symbol": sym,
                "sector": sec,
                "mode": "ACCUMULATION" if bo_dir == "LONG" else "DISTRIBUTION",
                "signal": "BUY CE" if bo_dir == "LONG" else "BUY PE",
                "direction": bo_dir,
                "coil_days": coil_days,
                "is_coil_aligned": bool(coil_days >= 2 and sec_ok),
                "sec_aligned": sec_ok,
                "sec_avg_pct": sec_avg,
                "rvol_day": rvol_day,
                "turnover_cr": cum_to_cr,
                "d1_clv": d1_clv,
                "gap_pct": gap_pct,
                "trigger_time": f"{b['hhmm']} IST",
                "epoch_ts": int(b["ts"]),
                "entry_price": round(c, 2),
                "stop_loss": sl,
                "target_1": t1,
                "ltp": round(t_c, 2),
                "change_pct": chg_pct,
                "fut_buildup": oi_info["buildup"],
                "oi_spurt_pct": spurt_map.get(sym, {}).get("oi_spurt_pct", 0.0),
                "sm_score": sm_score,
                "outcome": outcome,
                "outcome_label": out_lbl,
            })
            matched = True
            break

        # Stealth Pre-Accumulation Watch: 2D+ Coil with rising RVOL (>=1.2x) near PDH/PDL (stored in DB only, not shown on UI)
        if not matched and coil_days >= 2:
            last_i = len(g) - 1
            cum_vol = float(g["volume"].sum())
            exp_vol = p10_vol * ((last_i + 1) / 75.0)
            rvol_day = round(cum_vol / max(1.0, exp_vol), 2)
            if rvol_day >= 1.2:
                vw_last = float(g["vwap"].iloc[-1])
                bias = "LONG" if t_c >= vw_last else "SHORT"
                try:
                    with db.connect() as conn:
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO htf_monitor_snapshots
                            (trade_date, symbol, source_tab, stage, mode, direction, level_name, level_price, trigger_time, rvol, updated_at)
                            VALUES (?, ?, 'SMART_MONEY', 'STEALTH_BUILD', 'COIL_WATCH', ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                target_date, sym, bias,
                                f"{coil_days}D Coil", round(pdh if bias == "LONG" else pdl, 2),
                                f"{g['hhmm'].iloc[-1]} IST", rvol_day,
                                now_ist.isoformat(timespec="seconds"),
                            ),
                        )
                        conn.commit()
                except Exception:
                    pass

    from app.market_recorder import filter_oi_conflicts
    signals = filter_oi_conflicts(signals, target_date)
    signals.sort(key=lambda x: (-int(x["is_coil_aligned"]), -x["sm_score"], -x["rvol_day"]))

    acc_n = sum(1 for s in signals if s["mode"] == "ACCUMULATION")
    dist_n = sum(1 for s in signals if s["mode"] == "DISTRIBUTION")
    stealth_n = sum(1 for s in signals if s["mode"] == "STEALTH_BUILD")
    coil_al_n = sum(1 for s in signals if s["is_coil_aligned"])
    resolved = [s for s in signals if s["outcome"] in ("TARGET_HIT", "STOPPED_OUT")]
    t_hits = sum(1 for s in resolved if s["outcome"] == "TARGET_HIT")
    sl_hits = sum(1 for s in resolved if s["outcome"] == "STOPPED_OUT")

    return {
        "ok": True,
        "target_date": target_date,
        "available_dates": avail_dates,
        "signals": signals,
        "summary": {
            "total": len(signals),
            "accumulation": acc_n,
            "distribution": dist_n,
            "stealth": stealth_n,
            "coil_aligned": coil_al_n,
            "resolved": len(resolved),
            "target_hits": t_hits,
            "sl_hits": sl_hits,
            "win_rate": round(t_hits / len(resolved) * 100.0, 1) if resolved else 0.0,
            "backtest_100d": {"n": 412, "per_day": 4.12, "wr_15r": 39.6, "sl_pct": 53.2, "pf": 1.15, "net_r": 32.9},
        },
    }


async def get_smart_money_radar(target_date: str | None = None, force_recompute: bool = False) -> dict[str, Any]:
    import time as _time
    key = target_date or "__latest__"
    if not force_recompute:
        cached = _SM_CACHE.get(key)
        if cached and (_time.monotonic() - cached[0]) < 60.0:
            return cached[1]
        db_c = db.get_radar_cache(f"smart_money:{key}")
        if db_c and isinstance(db_c.get("payload"), dict) and db_c["payload"].get("ok"):
            _SM_CACHE[key] = (_time.monotonic(), db_c["payload"])
            return db_c["payload"]
    res = await asyncio.to_thread(_compute_smart_money_radar_sync, target_date)
    if res.get("ok"):
        _SM_CACHE[key] = (_time.monotonic(), res)
        try:
            src_ts = db.get_max_candle_ts("5m")
            actual_d = str(res.get("target_date") or target_date or "")
            if actual_d:
                db.set_radar_cache(f"smart_money:{actual_d}", actual_d, res, source_max_ts=src_ts)
                _SM_CACHE[actual_d] = (_time.monotonic(), res)
            if target_date is None:
                db.set_radar_cache("smart_money:__latest__", actual_d, res, source_max_ts=src_ts)
        except Exception:
            pass
    return res


_HTF_PB_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def _compute_htf_pullback_monitor_sync(target_date: str | None = None) -> dict[str, Any]:
    avail_dates = _get_trading_dates_desc(30)
    now_ist = datetime.datetime.now(TZ_IST)
    today_str = now_ist.date().isoformat()
    if not target_date:
        target_date = avail_dates[0] if avail_dates else today_str

    df_all = _load_universe_5m_window(target_date, lookback_days=22)
    if df_all.empty:
        return {"ok": False, "target_date": target_date, "items": [], "summary": {}}

    from app.playbook_engine import is_valid_fno_symbol
    valid_syms = {str(s) for s in df_all["symbol"].unique() if s != "NIFTY50" and is_valid_fno_symbol(str(s))}
    df_stocks = df_all[df_all["symbol"].isin(valid_syms)].copy()

    daily_df = (
        df_stocks.groupby(["symbol", "trade_date"], as_index=False)
        .agg(open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"), volume=("volume", "sum"))
        .sort_values(["symbol", "trade_date"])
    )
    prior_daily = daily_df[daily_df["trade_date"] < target_date]
    today_5m = df_stocks[df_stocks["trade_date"] == target_date].sort_values(["symbol", "ts"])
    if today_5m.empty:
        return {"ok": False, "target_date": target_date, "items": [], "summary": {}}

    prior_by_sym = {s: g.reset_index(drop=True) for s, g in prior_daily.groupby("symbol")}
    today_by_sym = {s: g.reset_index(drop=True) for s, g in today_5m.groupby("symbol")}

    sec_bar_moves: dict[str, dict[int, list[float]]] = defaultdict(lambda: defaultdict(list))
    for sym, g in today_by_sym.items():
        prior = prior_by_sym.get(sym)
        if prior is None or prior.empty:
            continue
        pdc = float(prior.iloc[-1]["close"])
        if pdc <= 0:
            continue
        sec = _SECTOR_MAP.get(sym, "OTHERS")
        for k in range(min(len(g), 75)):
            sec_bar_moves[sec][k].append((float(g.iloc[k]["close"]) - pdc) / pdc * 100.0)

    items: list[dict[str, Any]] = []
    from app.market_recorder import get_latest_option_oi_map_sync
    opt_oi_map = get_latest_option_oi_map_sync(target_date)
    for sym, g in today_by_sym.items():
        prior = prior_by_sym.get(sym)
        if prior is None or len(prior) < 12 or g.empty:
            continue
        d1 = prior.iloc[-1]
        pdh, pdl, pdc = float(d1["high"]), float(d1["low"]), float(d1["close"])
        pwh = float(prior.tail(5)["high"].max())
        pwl = float(prior.tail(5)["low"].min())
        s20h = float(prior.tail(20)["high"].max())
        s20l = float(prior.tail(20)["low"].min())

        g = g.copy()
        tp = (g["high"] + g["low"] + g["close"]) / 3.0
        g["vwap"] = (tp * g["volume"]).cumsum() / g["volume"].cumsum().replace(0, 1.0)
        sec = _SECTOR_MAP.get(sym, "OTHERS")

        htf_supports = [("PDL", pdl), ("PWL", pwl), ("20D Low", s20l)]
        htf_resists = [("PDH", pdh), ("PWH", pwh), ("20D High", s20h)]

        impulse = None  # (mode, dir, lvl_name, lvl_px, imp_vol, imp_idx, imp_rvol)
        pb_bar = None   # (pb_h, pb_l, pb_v, pb_i)
        confirmed = None

        for i in range(1, min(len(g), 45)):
            b = g.iloc[i]
            o, h, l, cl, v, vw = float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"]), float(b["volume"]), float(b["vwap"])
            rng = max(1e-6, h - l)
            body_pct = abs(cl - o) / rng
            avg_v5 = float(g["volume"].iloc[max(0, i - 5) : i].mean()) or 1.0
            rvol = round(v / max(1.0, avg_v5), 2)

            if impulse is None:
                lo3 = float(g["low"].iloc[max(0, i - 3) : i + 1].min())
                hi3 = float(g["high"].iloc[max(0, i - 3) : i + 1].max())
                for lname, sup in htf_supports:
                    if lo3 < sup and cl > sup and cl > o and body_pct >= 0.45 and rvol >= 1.3:
                        impulse = ("REV", "LONG", lname, sup, v, i, rvol)
                        break
                if impulse is None:
                    for lname, res in htf_resists:
                        if hi3 > res and cl < res and cl < o and body_pct >= 0.45 and rvol >= 1.3:
                            impulse = ("REV", "SHORT", lname, res, v, i, rvol)
                            break
                prev_c = float(g.iloc[i - 1]["close"])
                if impulse is None:
                    for lname, res in htf_resists:
                        if prev_c <= res < cl and cl > o and cl > vw and body_pct >= 0.55 and (1.3 <= rvol < 2.5):
                            impulse = ("CONT", "LONG", lname, res, v, i, rvol)
                            break
                if impulse is None:
                    for lname, sup in htf_supports:
                        if prev_c >= sup > cl and cl < o and cl < vw and body_pct >= 0.55 and (1.3 <= rvol < 2.5):
                            impulse = ("CONT", "SHORT", lname, sup, v, i, rvol)
                            break
                continue

            mode, d_dir, lname, lvl_px, imp_v, imp_i, imp_rvol = impulse
            if i - imp_i > 5:
                impulse = None
                pb_bar = None
                continue

            if pb_bar is None:
                is_pb = (
                    (d_dir == "LONG" and (cl <= o or l < float(g.iloc[i - 1]["low"])) and cl >= lvl_px * 0.998 and v < imp_v * 0.85)
                    or (d_dir == "SHORT" and (cl >= o or h > float(g.iloc[i - 1]["high"])) and cl <= lvl_px * 1.002 and v < imp_v * 0.85)
                )
                if is_pb:
                    pb_bar = (h, l, v, i)
                continue

            pb_h, pb_l, pb_v, pb_i = pb_bar
            if i - pb_i > 2:
                if v < imp_v * 0.85 and ((d_dir == "LONG" and cl >= lvl_px * 0.998) or (d_dir == "SHORT" and cl <= lvl_px * 1.002)):
                    pb_bar = (min(pb_h, h) if d_dir == "LONG" else pb_h, max(pb_l, l) if d_dir == "SHORT" else pb_l, v, i)
                else:
                    impulse = None
                    pb_bar = None
                continue

            conf_ok = (
                (d_dir == "LONG" and cl > pb_h and cl > o and cl > vw and v > pb_v)
                or (d_dir == "SHORT" and cl < pb_l and cl < o and cl < vw and v > pb_v)
            )
            if conf_ok:
                sl = round(max(min(pb_l * 0.9985, cl * 0.992), cl * 0.990), 2) if d_dir == "LONG" else round(min(max(pb_h * 1.0015, cl * 1.008), cl * 1.010), 2)
                risk = max(0.2, cl - sl) if d_dir == "LONG" else max(0.2, sl - cl)
                t1_1r = round(cl + 1.0 * risk if d_dir == "LONG" else cl - 1.0 * risk, 2)
                t1_15r = round(cl + 1.5 * risk if d_dir == "LONG" else cl - 1.5 * risk, 2)

                h10, h15, hsl, hit_t = False, False, False, ""
                for _, fb in g.iloc[i + 1 :].iterrows():
                    if (d_dir == "LONG" and float(fb["low"]) <= sl) or (d_dir == "SHORT" and float(fb["high"]) >= sl):
                        hsl = True
                        hit_t = str(fb["hhmm"])
                        break
                    if not h10 and ((d_dir == "LONG" and float(fb["high"]) >= t1_1r) or (d_dir == "SHORT" and float(fb["low"]) <= t1_1r)):
                        h10 = True
                        if not hit_t:
                            hit_t = str(fb["hhmm"])
                    if (d_dir == "LONG" and float(fb["high"]) >= t1_15r) or (d_dir == "SHORT" and float(fb["low"]) <= t1_15r):
                        h15 = True
                        hit_t = str(fb["hhmm"])
                        break

                ltp = float(g["close"].iloc[-1])
                pnl_pct = round(((ltp - cl) / cl * 100.0) if d_dir == "LONG" else ((cl - ltp) / cl * 100.0), 2)
                if hsl:
                    out_lbl = f"❌ SL ({hit_t})"
                elif h15:
                    out_lbl = f"✅ 1.5R ({hit_t})"
                elif h10:
                    out_lbl = f"🟢 1R Hit ({hit_t})"
                else:
                    out_lbl = f"⚡ Live ({pnl_pct:+.2f}%)"

                sec_vals = sec_bar_moves[sec].get(i, [])
                sec_avg = round(sum(sec_vals) / len(sec_vals), 2) if sec_vals else 0.0
                sec_ok = (d_dir == "LONG" and sec_avg >= 0.30) or (d_dir == "SHORT" and sec_avg <= -0.30)
                from app.stock_character_engine import score_bar_character_ai
                p10_v_htf = float(prior.tail(10)["volume"].mean()) or 1.0
                char_prob, char_type = score_bar_character_ai(sym, g, i, pdh, pdl, pdc, p10_v_htf, 0)

                opt_bias = opt_oi_map.get(sym, {}).get("oi_bias", "")
                oi_conflict = (d_dir == "LONG" and opt_bias == "BEARISH_OI") or (d_dir == "SHORT" and opt_bias == "BULLISH_OI")
                stage_val = "BLOCKED_OI_CONFLICT" if oi_conflict else ("BLOCKED_LOW_RVOL" if rvol < 1.0 else "PULLBACK_CONFIRMED")

                confirmed = {
                    "symbol": sym,
                    "sector": sec,
                    "stage": stage_val,
                    "mode": mode,
                    "direction": d_dir,
                    "signal": "BUY CE" if d_dir == "LONG" else "BUY PE",
                    "level_name": lname,
                    "level_price": round(lvl_px, 2),
                    "trigger_time": f"{b['hhmm']} IST",
                    "epoch_ts": int(b["ts"]),
                    "rvol": rvol,
                    "sec_aligned": sec_ok,
                    "entry_price": round(cl, 2),
                    "stop_loss": sl,
                    "target_1r": t1_1r,
                    "target_15r": t1_15r,
                    "outcome_label": out_lbl,
                    "h10": h10,
                    "h15": h15,
                    "hsl": hsl,
                    "char_ai_prob": char_prob,
                    "char_type": char_type,
                    "opt_oi_bias": opt_oi_map.get(sym, {}).get("oi_bias", ""),
                }
                break

        if confirmed:
            items.append(confirmed)
        elif impulse is not None:
            mode, d_dir, lname, lvl_px, imp_v, imp_i, imp_rvol = impulse
            if (len(g) - 1 - imp_i) <= 6:
                b_imp = g.iloc[imp_i]
                items.append({
                    "symbol": sym,
                    "sector": sec,
                    "stage": "ARMED",
                    "mode": mode,
                    "direction": d_dir,
                    "signal": "WAIT PB CE" if d_dir == "LONG" else "WAIT PB PE",
                    "level_name": lname,
                    "level_price": round(lvl_px, 2),
                    "trigger_time": f"{b_imp['hhmm']} IST",
                    "epoch_ts": int(b_imp["ts"]),
                    "rvol": imp_rvol,
                    "sec_aligned": False,
                    "entry_price": round(float(g["close"].iloc[-1]), 2),
                    "stop_loss": round(lvl_px, 2),
                    "target_1r": 0.0,
                    "target_15r": 0.0,
                    "outcome_label": "⏳ Waiting Pullback",
                    "h10": False,
                    "h15": False,
                    "hsl": False,
                })
        else:
            ltp = float(g["close"].iloc[-1])
            for lname, lpx in (htf_supports + htf_resists):
                if lpx > 0 and abs(ltp - lpx) / lpx <= 0.0035:
                    items.append({
                        "symbol": sym,
                        "sector": sec,
                        "stage": "MONITORING",
                        "mode": "ZONE",
                        "direction": "NEUTRAL",
                        "signal": "WATCH",
                        "level_name": lname,
                        "level_price": round(lpx, 2),
                        "trigger_time": f"{g['hhmm'].iloc[-1]} IST",
                        "epoch_ts": int(g["ts"].iloc[-1]),
                        "rvol": 1.0,
                        "sec_aligned": False,
                        "entry_price": round(ltp, 2),
                        "stop_loss": 0.0,
                        "target_1r": 0.0,
                        "target_15r": 0.0,
                        "outcome_label": f"👀 Near {lname}",
                        "h10": False,
                        "h15": False,
                        "hsl": False,
                    })
                    break

    # Save all 3 stages (PULLBACK_CONFIRMED, ARMED, MONITORING) to DB for internal tracking;
    # return ONLY confirmed setups to the UI.
    try:
        now_iso = now_ist.isoformat(timespec="seconds")
        with db.connect() as conn:
            conn.executemany(
                """
                INSERT OR REPLACE INTO htf_monitor_snapshots
                (trade_date, symbol, source_tab, stage, mode, direction, level_name, level_price, trigger_time, rvol, updated_at)
                VALUES (?, ?, 'HTF_MONITOR', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        target_date, x["symbol"], x["stage"], x["mode"], x["direction"],
                        x["level_name"], x["level_price"], x["trigger_time"], x["rvol"], now_iso,
                    )
                    for x in items
                ],
            )
            conn.commit()
    except Exception:
        pass

    conf_list = [x for x in items if x["stage"] == "PULLBACK_CONFIRMED"]
    conf_list.sort(key=lambda x: -x["epoch_ts"])
    return {
        "ok": True,
        "target_date": target_date,
        "items": conf_list,
        "summary": {
            "confirmed": len(conf_list),
            "armed": sum(1 for x in items if x["stage"] == "ARMED"),
            "monitoring": sum(1 for x in items if x["stage"] == "MONITORING"),
            "h10": sum(1 for x in conf_list if x["h10"]),
            "h15": sum(1 for x in conf_list if x["h15"]),
            "hsl": sum(1 for x in conf_list if x["hsl"]),
        },
    }


async def get_htf_pullback_monitor(target_date: str | None = None) -> dict[str, Any]:
    import time as _time
    key = target_date or "__latest__"
    cached = _HTF_PB_CACHE.get(key)
    if cached and (_time.monotonic() - cached[0]) < 60.0:
        return cached[1]
    res = await asyncio.to_thread(_compute_htf_pullback_monitor_sync, target_date)
    if res.get("ok"):
        _HTF_PB_CACHE[key] = (_time.monotonic(), res)
    return res


async def get_coil_radar(target_date: str | None = None, force_recompute: bool = False) -> dict[str, Any]:
    import time as _time
    key = target_date or "__latest__"
    if not force_recompute:
        cached = _COIL_CACHE.get(key)
        if cached and (_time.monotonic() - cached[0]) < 60.0:
            return cached[1]
        db_c = db.get_radar_cache(f"coil_radar:{key}")
        if db_c and isinstance(db_c.get("payload"), dict) and db_c["payload"].get("ok"):
            _COIL_CACHE[key] = (_time.monotonic(), db_c["payload"])
            return db_c["payload"]
    res = await asyncio.to_thread(_compute_coil_radar_sync, target_date)
    if res.get("ok"):
        _COIL_CACHE[key] = (_time.monotonic(), res)
        try:
            src_ts = db.get_max_candle_ts("5m")
            actual_d = str(res.get("target_date") or target_date or "")
            if actual_d:
                db.set_radar_cache(f"coil_radar:{actual_d}", actual_d, res, source_max_ts=src_ts)
                _COIL_CACHE[actual_d] = (_time.monotonic(), res)
            if target_date is None:
                db.set_radar_cache("coil_radar:__latest__", actual_d, res, source_max_ts=src_ts)
        except Exception:
            pass
    return res
