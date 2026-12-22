"""
TradeFinder (R-Factor Intraday Boost) & OrderBlock.com (5m Unmitigated OB + First Retest)
dedicated scanners for manual live & historical testing (Top 10 ranked per tab).
"""
from __future__ import annotations

import datetime
import json
import sqlite3
import threading
from typing import Any

import pandas as pd

from app.database import DB_PATH


def _ist_tz() -> datetime.timezone:
    return datetime.timezone(datetime.timedelta(hours=5, minutes=30))


_RESULT_CACHE: dict[tuple[str, str, int, int], dict[str, Any]] = {}
_DATES_CACHE: dict[str, Any] = {"ts": 0.0, "dates": []}
_50D_BASE_CACHE: dict[str, dict[str, float]] = {}
_20D_TM_PDHL_CACHE: dict[str, tuple[dict[str, tuple[float, float]], dict[tuple[str, int], tuple[float, float]]]] = {}
_DAILY_CACHE_LOCK = threading.Lock()

_SECTOR_MAP: dict[str, str] = {
    # BANKING
    "HDFCBANK": "BANKING", "ICICIBANK": "BANKING", "SBIN": "BANKING", "AXISBANK": "BANKING",
    "KOTAKBANK": "BANKING", "INDUSINDBK": "BANKING", "BANKBARODA": "BANKING", "PNB": "BANKING",
    "CANBK": "BANKING", "BANKINDIA": "BANKING", "FEDERALBNK": "BANKING", "IDFCFIRSTB": "BANKING",
    "AUBANK": "BANKING", "RBLBANK": "BANKING", "UNIONBANK": "BANKING", "INDIANB": "BANKING",
    "BANDHANBNK": "BANKING", "YESBANK": "BANKING",
    # FINANCE / NBFC
    "BAJFINANCE": "FINANCE", "BAJAJFINSV": "FINANCE", "JIOFIN": "FINANCE", "CHOLAFIN": "FINANCE",
    "SHRIRAMFIN": "FINANCE", "MUTHOOTFIN": "FINANCE", "PFC": "FINANCE", "RECLTD": "FINANCE",
    "LICHSGFIN": "FINANCE", "PNBHOUSING": "FINANCE", "ABCAPITAL": "FINANCE", "MFSL": "FINANCE",
    "SBILIFE": "FINANCE", "HDFCLIFE": "FINANCE", "ICICIPRULI": "FINANCE", "ICICIGI": "FINANCE",
    "BSE": "FINANCE", "MCX": "FINANCE", "CDSL": "FINANCE", "ANGELONE": "FINANCE",
    "360ONE": "FINANCE", "PAYTM": "FINANCE", "POLICYBZR": "FINANCE", "MANAPPURAM": "FINANCE",
    # IT
    "TCS": "IT", "INFY": "IT", "WIPRO": "IT", "HCLTECH": "IT", "TECHM": "IT",
    "LTIM": "IT", "PERSISTENT": "IT", "COFORGE": "IT", "MPHASIS": "IT", "OFSS": "IT",
    "KPITTECH": "IT", "TATAELXSI": "IT", "CYIENT": "IT",
    # PHARMA / HEALTHCARE
    "SUNPHARMA": "PHARMA", "CIPLA": "PHARMA", "DRREDDY": "PHARMA", "DIVISLAB": "PHARMA",
    "LUPIN": "PHARMA", "AUROPHARMA": "PHARMA", "TORNTPHARM": "PHARMA", "ALKEM": "PHARMA",
    "BIOCON": "PHARMA", "LAURUSLABS": "PHARMA", "GLENMARK": "PHARMA", "APOLLOHOSP": "PHARMA",
    "MAXHEALTH": "PHARMA", "FORTIS": "PHARMA", "SYNGENE": "PHARMA", "GRANULES": "PHARMA",
    # AUTO
    "MARUTI": "AUTO", "M&M": "AUTO", "TATAMOTORS": "AUTO", "TMPV": "AUTO", "BAJAJ-AUTO": "AUTO",
    "EICHERMOT": "AUTO", "HEROMOTOCO": "AUTO", "TVSMOTOR": "AUTO", "ASHOKLEY": "AUTO",
    "BHARATFORG": "AUTO", "MOTHERSON": "AUTO", "SONACOMS": "AUTO", "BOSCHLTD": "AUTO",
    "TIINDIA": "AUTO", "FORCEMOT": "AUTO", "EXIDEIND": "AUTO", "BALKRISIND": "AUTO",
    # ENERGY / OIL & GAS / POWER
    "RELIANCE": "ENERGY", "ONGC": "ENERGY", "OIL": "ENERGY", "BPCL": "ENERGY",
    "IOC": "ENERGY", "HINDPETRO": "ENERGY", "GAIL": "ENERGY", "PETRONET": "ENERGY",
    "NTPC": "ENERGY", "POWERGRID": "ENERGY", "TATAPOWER": "ENERGY", "ADANIGREEN": "ENERGY",
    "ADANIENSOL": "ENERGY", "JSWENERGY": "ENERGY", "NHPC": "ENERGY", "IREDA": "ENERGY",
    "SUZLON": "ENERGY", "TORNTPOWER": "ENERGY",
    # METALS & MINING
    "TATASTEEL": "METALS", "JSWSTEEL": "METALS", "HINDALCO": "METALS", "VEDL": "METALS",
    "JINDALSTEL": "METALS", "SAIL": "METALS", "NMDC": "METALS", "NATIONALUM": "METALS",
    "COALINDIA": "METALS", "HINDCOPPER": "METALS", "APLAPOLLO": "METALS",
    # CAPITAL GOODS / DEFENCE / IND
    "LT": "CAP_GOODS", "SIEMENS": "CAP_GOODS", "ABB": "CAP_GOODS", "HAL": "CAP_GOODS",
    "BEL": "CAP_GOODS", "BHEL": "CAP_GOODS", "MAZDOCK": "CAP_GOODS", "COCHINSHIP": "CAP_GOODS",
    "CUMMINSIND": "CAP_GOODS", "CGPOWER": "CAP_GOODS", "POWERINDIA": "CAP_GOODS",
    "KEI": "CAP_GOODS", "POLYCAB": "CAP_GOODS", "HAVELLS": "CAP_GOODS", "DIXON": "CAP_GOODS",
    "PGEL": "CAP_GOODS", "AMBER": "CAP_GOODS", "BLUESTARCO": "CAP_GOODS", "VOLTAS": "CAP_GOODS",
    "DATAPATTNS": "CAP_GOODS", "SOLARINDS": "CAP_GOODS", "ASTRAL": "CAP_GOODS", "SUPREMEIND": "CAP_GOODS",
    # FMCG / CONSUMER
    "ITC": "FMCG", "HINDUNILVR": "FMCG", "NESTLEIND": "FMCG", "BRITANNIA": "FMCG",
    "TATACONSUM": "FMCG", "DABUR": "FMCG", "MARICO": "FMCG", "GODREJCP": "FMCG",
    "COLPAL": "FMCG", "VARUN": "FMCG", "VBL": "FMCG", "UBL": "FMCG", "RADICO": "FMCG",
    "UNITDSPR": "FMCG", "TITAN": "FMCG", "KALYANKJIL": "FMCG", "TRENT": "FMCG",
    "DMART": "FMCG", "PATANJALI": "FMCG", "JUBLFOOD": "FMCG", "GODFRYPHLP": "FMCG",
    "PAGEIND": "FMCG", "ASIANPAINT": "FMCG", "PIDILITIND": "FMCG",
    # REALTY / CEMENT
    "DLF": "REALTY_CEM", "GODREJPROP": "REALTY_CEM", "OBEROIRLTY": "REALTY_CEM",
    "LODHA": "REALTY_CEM", "PRESTIGE": "REALTY_CEM", "PHOENIXLTD": "REALTY_CEM",
    "ULTRACEMCO": "REALTY_CEM", "SHREECEM": "REALTY_CEM", "AMBUJACEM": "REALTY_CEM", "GRASIM": "REALTY_CEM",
    # TELECOM / LOGISTICS / CHEM
    "BHARTIARTL": "TELECOM_INFRA", "INDUSTOWER": "TELECOM_INFRA", "IDEA": "TELECOM_INFRA",
    "ADANIPORTS": "TELECOM_INFRA", "CONCOR": "TELECOM_INFRA", "INDIGO": "TELECOM_INFRA",
    "INDHOTEL": "TELECOM_INFRA", "PIIND": "TELECOM_INFRA", "COROMANDEL": "TELECOM_INFRA",
    "UPL": "TELECOM_INFRA", "SRF": "TELECOM_INFRA",
}


def _day_bounds_ist(date_str: str) -> tuple[int, int]:
    d = datetime.date.fromisoformat(date_str)
    tz = _ist_tz()
    start = int(datetime.datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=tz).timestamp())
    return start, start + 86400


def _load_day_and_50d_baselines(
    target_date: str | None = None,
) -> tuple[pd.DataFrame, dict[str, float], str, list[str], int]:
    """Fast indexed SQLite loader: uses integer ts bounds (no full-table scan)."""
    import time as _time
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        now_t = _time.time()
        if _DATES_CACHE["dates"] and (now_t - _DATES_CACHE["ts"]) < 120.0:
            avail_dates = _DATES_CACHE["dates"]
        else:
            # Fast distinct dates from recent 90 days using integer ts
            cutoff_ts = int(now_t - 100 * 86400)
            date_rows = conn.execute(
                """
                SELECT date(ts, 'unixepoch', '+5 hours', '+30 minutes') AS d, COUNT(DISTINCT symbol) AS syms
                FROM candles
                WHERE timeframe='5m' AND ts >= ?
                GROUP BY d
                HAVING syms >= 20
                ORDER BY d DESC
                LIMIT 60
                """,
                (cutoff_ts,),
            ).fetchall()
            avail_dates = [r["d"] for r in date_rows]
            _DATES_CACHE["dates"] = avail_dates
            _DATES_CACHE["ts"] = now_t

        if not avail_dates:
            return pd.DataFrame(), {}, "", [], 0

        active_date = target_date if (target_date and target_date in avail_dates) else avail_dates[0]
        day_start, day_end = _day_bounds_ist(active_date)

        if active_date in _50D_BASE_CACHE:
            base_map = _50D_BASE_CACHE[active_date]
        else:
            with _DAILY_CACHE_LOCK:
                if active_date in _50D_BASE_CACHE:
                    base_map = _50D_BASE_CACHE[active_date]
                else:
                    min_start = day_start - 80 * 86400
                    base_rows = conn.execute(
                        """
                        SELECT symbol,
                               AVG((d_high - d_low) / CASE WHEN d_open > 0 THEN d_open ELSE 1.0 END * 100.0) AS avg50_rng
                        FROM (
                            SELECT symbol,
                                   CAST((ts + 19800) / 86400 AS INT) AS day_id,
                                   MIN(open) AS d_open,
                                   MAX(high) AS d_high,
                                   MIN(low) AS d_low
                            FROM candles
                            WHERE timeframe='5m' AND ts >= ? AND ts < ?
                            GROUP BY symbol, day_id
                        )
                        GROUP BY symbol
                        """,
                        (min_start, day_start),
                    ).fetchall()
                    base_map = {r["symbol"]: max(0.5, float(r["avg50_rng"] or 2.0)) for r in base_rows}
                    _50D_BASE_CACHE[active_date] = base_map

        rows = conn.execute(
            """
            SELECT symbol, ts, open, high, low, close, volume
            FROM candles
            WHERE timeframe='5m' AND ts >= ? AND ts < ?
            ORDER BY symbol, ts
            """,
            (day_start, day_end),
        ).fetchall()
    finally:
        conn.close()

    if not rows:
        return pd.DataFrame(), base_map, active_date, avail_dates, 0

    df = pd.DataFrame([dict(r) for r in rows])
    tz_ist = _ist_tz()
    df["dt"] = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert(tz_ist)
    df["hhmm"] = df["dt"].dt.strftime("%H:%M")
    max_ts = int(df["ts"].max())
    return df, base_map, active_date, avail_dates, max_ts


def _load_pdf_scanner_extras(active_date: str, day_start: int) -> tuple[dict[str, float], dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, Any]]:
    """Load prev_close, multi-day range consolidation boxes, OI spurt %, and NIFTY 50 quote for active_date."""
    prev_close_map: dict[str, float] = {}
    range_map: dict[str, dict[str, Any]] = {}
    oi_spurt_map: dict[str, dict[str, Any]] = {}
    nifty_info: dict[str, Any] = {"ltp": 0.0, "prev_close": 0.0, "change_pct": 0.0, "direction": "NEUTRAL", "time": ""}

    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        # 1) Last 35 calendar days of 1D-equivalent bars from 5m (or 1D) before active_date
        lookback_start = day_start - 35 * 86400
        hist_rows = conn.execute(
            """
            SELECT symbol, date(ts, 'unixepoch', '+5 hours', '+30 minutes') AS d,
                   MIN(low) AS lo, MAX(high) AS hi, SUM(volume) AS vol,
                   MIN(ts) AS min_ts, MAX(ts) AS max_ts
            FROM candles
            WHERE timeframe='5m' AND ts >= ? AND ts < ?
            GROUP BY symbol, d
            ORDER BY symbol, d DESC
            """,
            (lookback_start, day_start),
        ).fetchall()

        # Also fetch daily open/close for volume bias & prev_close
        oc_rows = conn.execute(
            """
            SELECT c.symbol, date(c.ts, 'unixepoch', '+5 hours', '+30 minutes') AS d,
                   c.ts, c.open, c.close
            FROM candles c
            WHERE c.timeframe='5m' AND c.ts >= ? AND c.ts < ?
            ORDER BY c.symbol, c.ts
            """,
            (day_start - 10 * 86400, day_start),
        ).fetchall()
        day_oc: dict[tuple[str, str], list[float]] = {}
        for r in oc_rows:
            k = (str(r["symbol"]), str(r["d"]))
            if k not in day_oc:
                day_oc[k] = [float(r["open"]), float(r["close"])]
            else:
                day_oc[k][1] = float(r["close"])

        by_sym: dict[str, list[dict[str, Any]]] = {}
        for r in hist_rows:
            sym = str(r["symbol"])
            d_str = str(r["d"])
            oc = day_oc.get((sym, d_str))
            by_sym.setdefault(sym, []).append({
                "d": d_str,
                "lo": float(r["lo"]),
                "hi": float(r["hi"]),
                "vol": float(r["vol"] or 0.0),
                "open": oc[0] if oc else float(r["lo"]),
                "close": oc[1] if oc else float(r["hi"]),
            })

        for sym, days in by_sym.items():
            if not days:
                continue
            prev_close_map[sym] = days[0]["close"]
            # Walk backwards from D-1 to build tight multi-day Range Consolidation box (<= 8.5% span)
            r_lo = days[0]["lo"]
            r_hi = days[0]["hi"]
            end_d = days[0]["d"]
            start_d = days[0]["d"]
            dur = 1
            bull_vol = days[0]["vol"] if days[0]["close"] >= days[0]["open"] else 0.0
            bear_vol = days[0]["vol"] if days[0]["close"] < days[0]["open"] else 0.0
            for item in days[1:20]:
                n_lo = min(r_lo, item["lo"])
                n_hi = max(r_hi, item["hi"])
                if n_lo > 0 and ((n_hi - n_lo) / n_lo) <= 0.085:
                    r_lo, r_hi = n_lo, n_hi
                    start_d = item["d"]
                    dur += 1
                    if item["close"] >= item["open"]:
                        bull_vol += item["vol"]
                    else:
                        bear_vol += item["vol"]
                else:
                    break
            rng_pct = round(((r_hi - r_lo) / max(0.01, r_lo)) * 100.0, 2)
            try:
                p_start = datetime.date.fromisoformat(start_d).strftime("%d-%b")
                p_end = datetime.date.fromisoformat(end_d).strftime("%d-%b")
                period_str = f"{p_start} to {p_end}"
            except Exception:
                period_str = f"{start_d} to {end_d}"
            tot_v = bull_vol + bear_vol
            v_bias = "Neutral"
            if tot_v > 0:
                if bull_vol >= bear_vol * 1.25:
                    v_bias = "Bullish"
                elif bear_vol >= bull_vol * 1.25:
                    v_bias = "Bearish"
            range_map[sym] = {
                "duration_days": dur,
                "range_low": round(r_lo, 2),
                "range_high": round(r_hi, 2),
                "range_pct": rng_pct,
                "period": period_str,
                "volume_bias": v_bias,
            }

        # 2) OI Spurt from futures_5m_oi (first vs latest bar on active_date)
        try:
            oi_rows = conn.execute(
                """
                SELECT symbol, ts, fut_oi
                FROM futures_5m_oi
                WHERE ts >= ? AND ts < ? AND fut_oi > 0
                ORDER BY symbol, ts
                """,
                (day_start, day_start + 86400),
            ).fetchall()
            oi_by_sym: dict[str, list[float]] = {}
            for r in oi_rows:
                oi_by_sym.setdefault(str(r["symbol"]), []).append(float(r["fut_oi"]))
            for sym, vals in oi_by_sym.items():
                if len(vals) >= 2 and vals[0] > 0:
                    chg = vals[-1] - vals[0]
                    pct = round((chg / vals[0]) * 100.0, 2)
                    oi_spurt_map[sym] = {"oi_spurt_pct": pct, "oi_spurt_chg": int(round(chg))}
        except Exception:
            pass

        # 3) NIFTY 50 latest 5m bar on active_date
        nif_rows = conn.execute(
            """
            SELECT ts, close FROM candles
            WHERE symbol IN ('NIFTY50', 'NIFTY 50') AND timeframe='5m' AND ts >= ? AND ts < ?
            ORDER BY ts DESC LIMIT 1
            """,
            (day_start, day_start + 86400),
        ).fetchall()
        if nif_rows:
            n_ltp = float(nif_rows[0]["close"])
            n_prev = prev_close_map.get("NIFTY50") or prev_close_map.get("NIFTY 50") or n_ltp
            n_chg = round(((n_ltp - n_prev) / max(0.01, n_prev)) * 100.0, 2)
            tz_ist = _ist_tz()
            n_tm = datetime.datetime.fromtimestamp(int(nif_rows[0]["ts"]), tz_ist).strftime("%d-%b-%Y %H:%M:%S")
            nifty_info = {
                "ltp": round(n_ltp, 2),
                "prev_close": round(n_prev, 2),
                "change_pct": n_chg,
                "direction": "Bullish" if n_chg >= 0 else "Bearish",
                "time": n_tm,
            }
    finally:
        conn.close()

    return prev_close_map, range_map, oi_spurt_map, nifty_info


def _eval_intraday_outcome(
    g: pd.DataFrame,
    entry_idx: int,
    direction: str,
    entry_px: float,
    sl_px: float,
    tp_px: float,
    close_invalidation: bool = False,
    be_pct: float = 0.8,
) -> tuple[str, str, float]:
    """Evaluate forward outcome on remaining 5m bars of the session."""
    be_lvl = entry_px * ((1.0 + be_pct / 100.0) if direction == "LONG" else (1.0 - be_pct / 100.0))
    be_active = False

    for k in range(entry_idx + 1, len(g)):
        b = g.iloc[k]
        h, l, c = float(b["high"]), float(b["low"]), float(b["close"])
        t_str = str(b["hhmm"])
        if t_str >= "15:15":
            ret = ((c - entry_px) / entry_px * 100.0) if direction == "LONG" else ((entry_px - c) / entry_px * 100.0)
            tag = "✅ EOD" if ret > 0.2 else ("❌ EOD" if ret < -0.2 else "🟡 Flat")
            return f"{tag} ({ret:+.2f}%)", ("badge-breakout" if ret > 0.2 else "badge-approaching"), round(ret, 2)

        if direction == "LONG":
            if h >= tp_px:
                ret = (tp_px - entry_px) / entry_px * 100.0
                return f"✅ Target (+{ret:.2f}% @ {t_str})", "badge-breakout", round(ret, 2)
            if h >= be_lvl:
                be_active = True
            if be_active and l <= entry_px * 1.0005:
                return f"🟡 BE Trail (+0.05% @ {t_str})", "badge-retest", 0.05
            hit_sl = (c < sl_px or l <= entry_px * 0.985) if close_invalidation else (l <= sl_px)
            if hit_sl:
                exit_px = (min(c, entry_px * 0.985) if l <= entry_px * 0.985 else c) if close_invalidation else sl_px
                ret = (exit_px - entry_px) / entry_px * 100.0
                return f"❌ SL Hit ({ret:+.2f}% @ {t_str})", "badge-approaching", round(ret, 2)
        else:
            if l <= tp_px:
                ret = (entry_px - tp_px) / entry_px * 100.0
                return f"✅ Target (+{ret:.2f}% @ {t_str})", "badge-breakout", round(ret, 2)
            if l <= be_lvl:
                be_active = True
            if be_active and h >= entry_px * 0.9995:
                return f"🟡 BE Trail (+0.05% @ {t_str})", "badge-retest", 0.05
            hit_sl = (c > sl_px or h >= entry_px * 1.015) if close_invalidation else (h >= sl_px)
            if hit_sl:
                exit_px = (max(c, entry_px * 1.015) if h >= entry_px * 1.015 else c) if close_invalidation else sl_px
                ret = (entry_px - exit_px) / entry_px * 100.0
                return f"❌ SL Hit ({ret:+.2f}% @ {t_str})", "badge-approaching", round(ret, 2)

    last_c = float(g.iloc[-1]["close"])
    ret = ((last_c - entry_px) / entry_px * 100.0) if direction == "LONG" else ((entry_px - last_c) / entry_px * 100.0)
    return f"⚡ Running ({ret:+.2f}% | CMP ₹{last_c:,.1f})", "badge-retest", round(ret, 2)


def _persist_and_merge_setups(
    table_name: str,
    active_date: str,
    current_items: list[dict[str, Any]],
    sym_groups: dict[str, pd.DataFrame],
    close_invalidation: bool = False,
    be_pct: float = 0.8,
) -> list[dict[str, Any]]:
    """Append-only SQLite persistence so triggered TF/OB stocks are never deleted on auto-refresh."""
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS {table_name} (
                trade_date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                direction TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                PRIMARY KEY (trade_date, symbol, direction)
            )
            """
        )
        for item in current_items:
            conn.execute(
                f"INSERT OR IGNORE INTO {table_name} (trade_date, symbol, direction, payload_json) VALUES (?, ?, ?, ?)",
                (active_date, item["symbol"], item["direction"], json.dumps(item)),
            )
        conn.commit()
        rows = conn.execute(
            f"SELECT symbol, direction, payload_json FROM {table_name} WHERE trade_date = ?",
            (active_date,),
        ).fetchall()
    finally:
        conn.close()

    merged: dict[tuple[str, str], dict[str, Any]] = {
        (x["symbol"], x["direction"]): x for x in current_items
    }
    for r in rows:
        key = (r["symbol"], r["direction"])
        if key not in merged:
            try:
                old_item = json.loads(r["payload_json"])
                g_s = sym_groups.get(r["symbol"])
                if g_s is not None and not g_s.empty:
                    ep_ts = int(old_item.get("epoch_ts", 0))
                    matches = g_s.index[g_s["ts"] >= ep_ts].tolist()
                    if matches:
                        e_idx = matches[0]
                        px = float(old_item.get("z_entry") or old_item.get("entry_price") or 0.0)
                        sl = float(old_item.get("sl_invalidation") or old_item.get("stop_loss") or 0.0)
                        tp = float(old_item.get("tp2") or old_item.get("target_price") or 0.0)
                        if px > 0 and sl > 0 and tp > 0:
                            ol, ob, _ = _eval_intraday_outcome(g_s, e_idx, r["direction"], px, sl, tp, close_invalidation=close_invalidation, be_pct=be_pct)
                            old_item["outcome_label"] = ol
                            old_item["outcome_badge"] = ob
                merged[key] = old_item
            except Exception:
                pass
    return list(merged.values())


def _load_20d_time_matched_and_pdhl(active_date: str) -> tuple[dict[str, tuple[float, float]], dict[tuple[str, int], tuple[float, float]]]:
    """Load PDH/PDL and 20-day time-matched cumulative volume & range% per (symbol, b_idx), cached 1x per day."""
    if active_date in _20D_TM_PDHL_CACHE:
        return _20D_TM_PDHL_CACHE[active_date]
    with _DAILY_CACHE_LOCK:
        if active_date in _20D_TM_PDHL_CACHE:
            return _20D_TM_PDHL_CACHE[active_date]
        day_start, _ = _day_bounds_ist(active_date)
        min_start = day_start - 35 * 86400
        conn = sqlite3.connect(DB_PATH, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """
                SELECT symbol, ts, open, high, low, volume
                FROM candles
                WHERE timeframe='5m' AND ts >= ? AND ts < ?
                ORDER BY symbol, ts
                """,
                (min_start, day_start),
            ).fetchall()
        finally:
            conn.close()

        if not rows:
            return {}, {}

        hist = pd.DataFrame([dict(r) for r in rows])
        hist["day_id"] = ((hist["ts"] + 19800) // 86400).astype(int)
        hist["b_idx"] = hist.groupby(["symbol", "day_id"]).cumcount()
        hist["cum_vol"] = hist.groupby(["symbol", "day_id"])["volume"].cumsum()
        hist["cum_hi"] = hist.groupby(["symbol", "day_id"])["high"].cummax()
        hist["cum_lo"] = hist.groupby(["symbol", "day_id"])["low"].cummin()
        open0 = hist.groupby(["symbol", "day_id"])["open"].transform("first").replace(0, 1.0)
        hist["cum_rng_pct"] = (hist["cum_hi"] - hist["cum_lo"]) / open0 * 100.0

        # Last trading day PDH/PDL
        daily = hist.groupby(["symbol", "day_id"]).agg(dh=("high", "max"), dl=("low", "min")).reset_index().sort_values(["symbol", "day_id"])
        last_daily = daily.groupby("symbol").tail(1)
        pdhl_map = {r["symbol"]: (float(r["dh"]), float(r["dl"])) for _, r in last_daily.iterrows()}

        # 20-day average per (symbol, b_idx)
        tm = hist.groupby(["symbol", "b_idx"]).tail(20).groupby(["symbol", "b_idx"]).agg(
            avg_vol=("cum_vol", "mean"), avg_rng=("cum_rng_pct", "mean")
        )
        tm_map = {(sym, int(b_i)): (max(100.0, float(r["avg_vol"])), max(0.25, float(r["avg_rng"]))) for (sym, b_i), r in tm.iterrows()}
        _20D_TM_PDHL_CACHE[active_date] = (pdhl_map, tm_map)
        return pdhl_map, tm_map


def scan_tradefinder_rfactor(
    trade_date: str | None = None,
    top_n: int = 10,
    force_recompute: bool = False,
) -> dict[str, Any]:
    """
    TradeFinder.in Aakash Playbook (60D Backtest PF 1.48 Top-2 / 1.34 Top-5):
    - 20D Time-Matched R-Factor (Rel Cum Vol * Rel Cum Range * Staircase)
    - Top-10 Streak >= 2 (Persistence)
    - Morning Base Intact (09:15-09:30 Low/High Hold)
    - PDH/PDL Break + VWAP Aligned + 09:45+ Confirmation Entry (no 09:30 spike chase)
    """
    if not force_recompute:
        from app.database import db
        db_c = db.get_radar_cache(f"tradefinder:{trade_date or '__latest__'}:{top_n}")
        if db_c and isinstance(db_c.get("payload"), dict) and db_c["payload"].get("trade_date") and "top_gainers" in db_c["payload"]:
            return db_c["payload"]

    day_df, _, active_date, avail_dates, max_ts = _load_day_and_50d_baselines(trade_date)
    today_str = datetime.datetime.now(_ist_tz()).strftime("%Y-%m-%d")
    if day_df.empty or not active_date:
        return {"trade_date": active_date, "today_date": today_str, "available_dates": avail_dates, "setups": [], "top_gainers": [], "top_losers": [], "summary": {}}

    cache_key = ("tf_aakash_v4", active_date, top_n, max_ts)
    if not force_recompute and cache_key in _RESULT_CACHE:
        return _RESULT_CACHE[cache_key]

    day_start, _ = _day_bounds_ist(active_date)
    prev_close_map, range_map, oi_spurt_map, nifty_info = _load_pdf_scanner_extras(active_date, day_start)
    pdhl_map, tm_map = _load_20d_time_matched_and_pdhl(active_date)

    bull_cnt, bear_cnt = 0, 0
    sym_groups: dict[str, pd.DataFrame] = {}
    sector_stats: dict[str, dict[str, Any]] = {}
    sector_stocks: dict[str, list[dict[str, Any]]] = {}
    for sym, g in day_df.groupby("symbol"):
        g = g.reset_index(drop=True)
        if len(g) < 5:
            continue
        o0 = float(g.iloc[0]["open"])
        c_last = float(g.iloc[-1]["close"])
        if o0 <= 0 or c_last < 350.0:
            continue
        if c_last > o0:
            bull_cnt += 1
        elif c_last < o0:
            bear_cnt += 1
        cv = g["volume"].cumsum()
        cvp = (g["volume"] * (g["high"] + g["low"] + g["close"]) / 3.0).cumsum()
        g["vwap"] = (cvp / cv.replace(0, 1.0)).round(2)
        g["cum_vol"] = cv
        g["cum_hi"] = g["high"].cummax()
        g["cum_lo"] = g["low"].cummin()
        g["cum_rng_pct"] = (g["cum_hi"] - g["cum_lo"]) / o0 * 100.0
        sym_groups[sym] = g

        sec = _SECTOR_MAP.get(sym, "OTHERS")
        last_idx = len(g) - 1
        av, ar = tm_map.get((sym, last_idx), (0.0, 0.0))
        if av <= 0 or ar <= 0:
            av, ar = tm_map.get((sym, min(27, last_idx)), (1.0, 1.0))
        s_ret = (c_last - o0) / o0 * 100.0
        rel_vol_last = float(g["cum_vol"].iloc[-1]) / max(1.0, av)
        s_stair = abs(c_last - o0) / max(0.1, float(g["cum_hi"].iloc[-1]) - float(g["cum_lo"].iloc[-1]))
        s_rf = rel_vol_last * (float(g["cum_rng_pct"].iloc[-1]) / max(0.25, ar)) * s_stair
        turnover_cr = round((float(g["cum_vol"].iloc[-1]) * c_last) / 1e7, 2)
        signed_rf = s_rf if s_ret >= 0 else -s_rf
        st = sector_stats.setdefault(sec, {"sector": sec, "rf_sum": 0.0, "move_sum": 0.0, "cnt": 0, "bull": 0, "bear": 0, "best_sym": sym, "best_rf": -1.0})
        st["rf_sum"] += signed_rf
        st["move_sum"] += s_ret
        st["cnt"] += 1
        if s_ret > 0:
            st["bull"] += 1
        elif s_ret < 0:
            st["bear"] += 1
        if s_rf > st["best_rf"]:
            st["best_rf"] = s_rf
            st["best_sym"] = sym

        sector_stocks.setdefault(sec, []).append({
            "symbol": sym,
            "sector": sec,
            "direction": "LONG" if s_ret >= 0 else "SHORT",
            "cmp": round(c_last, 2),
            "vwap": round(float(g["vwap"].iloc[-1]), 2),
            "move_pct": round(s_ret, 2),
            "r_factor": round(s_rf, 2),
            "rvol": round(rel_vol_last, 1),
            "staircase": round(s_stair, 2),
            "turnover_cr": turnover_cr,
        })

    streak_counts: dict[str, int] = {}
    candidates_map: dict[str, dict[str, Any]] = {}
    max_bars = max((len(g) for g in sym_groups.values()), default=0)

    for b_i in range(3, min(28, max_bars)):  # 09:30 to ~11:30 IST
        bar_scores: list[tuple[str, float]] = []
        for sym, g in sym_groups.items():
            if len(g) <= b_i:
                continue
            r = g.iloc[b_i]
            av, ar = tm_map.get((sym, b_i), (0.0, 0.0))
            if av <= 0 or ar <= 0:
                continue
            rel_vol = float(r["cum_vol"]) / av
            rel_rng = float(r["cum_rng_pct"]) / ar
            o0 = float(g.iloc[0]["open"])
            stair = abs(float(r["close"]) - o0) / max(0.1, float(r["cum_hi"]) - float(r["cum_lo"]))
            rf = round(rel_vol * rel_rng * stair, 2)
            bar_scores.append((sym, rf))

        bar_scores.sort(key=lambda x: x[1], reverse=True)
        for sym, _ in bar_scores[:10]:
            streak_counts[sym] = streak_counts.get(sym, 0) + 1

        if b_i < 6:  # Wait for 09:45+ IST confirmation (never chase 09:15-09:40 spike)
            continue

        for sym, rf in bar_scores[:10]:
            if streak_counts.get(sym, 0) < 2 or sym in candidates_map:
                continue
            g = sym_groups[sym]
            pdh, pdl = pdhl_map.get(sym, (0.0, 0.0))
            if pdh <= 0 or pdl <= 0:
                continue

            o0 = float(g.iloc[0]["open"])
            base_lo = float(g["low"].iloc[:3].min())
            base_hi = float(g["high"].iloc[:3].max())
            r = g.iloc[b_i]
            c_i, o_i, h_i, l_i = float(r["close"]), float(r["open"]), float(r["high"]), float(r["low"])
            vwap_i = float(r["vwap"])
            ret_pct = (c_i - o0) / o0 * 100.0
            if abs(ret_pct) >= 3.8:
                continue

            av, _ = tm_map.get((sym, b_i), (1.0, 1.0))
            rel_vol = round(float(r["cum_vol"]) / max(1.0, av), 1)
            stair = round(abs(c_i - o0) / max(0.1, float(r["cum_hi"]) - float(r["cum_lo"])), 2)

            direction = None
            if float(r["cum_lo"]) >= base_lo * 0.999 and c_i > pdh and c_i > vwap_i and c_i > o_i:
                direction = "LONG"
            elif float(r["cum_hi"]) <= base_hi * 1.001 and c_i < pdl and c_i < vwap_i and c_i < o_i:
                direction = "SHORT"
            if not direction:
                continue

            prior_rng = float((g["high"].iloc[b_i - 3 : b_i] - g["low"].iloc[b_i - 3 : b_i]).mean())
            cur_rng = max(0.05, h_i - l_i)
            signal_type = "Contraction BO" if cur_rng >= 1.6 * max(0.05, prior_rng) else "PDH/PDL Pullback"

            base_sl = min(l_i, float(g.iloc[b_i - 1]["low"])) if direction == "LONG" else max(h_i, float(g.iloc[b_i - 1]["high"]))
            sl_px = round(max(base_sl, c_i * 0.988) if direction == "LONG" else min(base_sl, c_i * 1.012), 2)
            tp_px = round(c_i * 1.020, 2) if direction == "LONG" else round(c_i * 0.980, 2)
            risk_pts = round(abs(c_i - sl_px), 2)
            reward_pts = round(abs(tp_px - c_i), 2)
            rr_str = f"1:{round(reward_pts / max(0.1, risk_pts), 1)}"
            out_lbl, out_bdg, _ = _eval_intraday_outcome(g, b_i, direction, c_i, sl_px, tp_px, close_invalidation=False)

            candidates_map[sym] = {
                "symbol": sym,
                "sector": _SECTOR_MAP.get(sym, "OTHERS"),
                "direction": direction,
                "r_factor": rf,
                "rvol": rel_vol,
                "staircase": stair,
                "streak": streak_counts[sym],
                "base_intact": True,
                "pdhl_broken": True,
                "move_pct": round(ret_pct, 2),
                "signal_type": signal_type,
                "is_event_risk": False,
                "trigger_time": f"{r['hhmm']} IST",
                "epoch_ts": int(r["ts"]),
                "entry_price": round(c_i, 2),
                "vwap": round(vwap_i, 2),
                "stop_loss": sl_px,
                "target_price": tp_px,
                "risk_pts": risk_pts,
                "reward_pts": reward_pts,
                "rr_ratio": rr_str,
                "outcome_label": out_lbl,
                "outcome_badge": out_bdg,
            }

    candidates = sorted(candidates_map.values(), key=lambda x: x["r_factor"], reverse=True)
    top = candidates[:top_n]
    all_tf = _persist_and_merge_setups("tf_triggered_setups", active_date, top, sym_groups, close_invalidation=False, be_pct=0.8)
    all_tf.sort(key=lambda x: (-int(x.get("epoch_ts", 0)), -float(x.get("r_factor", 0))))
    for idx, item in enumerate(all_tf, 1):
        item["rank"] = idx

    bullish_top = sorted([x for x in all_tf if x["direction"] == "LONG"], key=lambda x: x["r_factor"], reverse=True)
    bearish_top = sorted([x for x in all_tf if x["direction"] == "SHORT"], key=lambda x: x["r_factor"], reverse=True)
    for i, x in enumerate(bullish_top, 1):
        x["side_rank"] = i
    for i, x in enumerate(bearish_top, 1):
        x["side_rank"] = i

    sector_scope = [
        {
            "sector": st["sector"],
            "r_factor": round(st["rf_sum"] / max(1, st["cnt"]), 2),
            "avg_move_pct": round(st["move_sum"] / max(1, st["cnt"]), 2),
            "stock_count": st["cnt"],
            "bull_count": st["bull"],
            "bear_count": st["bear"],
            "top_symbol": st["best_sym"],
        }
        for st in sector_stats.values()
        if st["cnt"] >= 2
    ]
    sector_scope.sort(key=lambda x: abs(x["r_factor"]), reverse=True)
    bullish_sectors = sorted([s for s in sector_scope if s["r_factor"] >= 0], key=lambda x: x["r_factor"], reverse=True)
    bearish_sectors = sorted([s for s in sector_scope if s["r_factor"] < 0], key=lambda x: x["r_factor"])
    for sec_k in sector_stocks:
        sector_stocks[sec_k].sort(key=lambda x: (x["r_factor"], x["turnover_cr"]), reverse=True)

    # Separate Breakout Beacon (Contraction BO) from Intraday Boost (PDH/PDL Pullback) so both panels never duplicate
    breakout_beacon = sorted(
        [x for x in all_tf if x.get("signal_type") == "Contraction BO"],
        key=lambda x: x["epoch_ts"],
        reverse=True,
    )[:15]
    intraday_boost = sorted(
        [x for x in all_tf if x.get("signal_type") != "Contraction BO"],
        key=lambda x: (-int(x.get("epoch_ts", 0)), -float(x.get("r_factor", 0))),
    )

    from app.market_recorder import filter_oi_conflicts
    all_tf = filter_oi_conflicts(all_tf, active_date)
    breakout_beacon = filter_oi_conflicts(breakout_beacon, active_date)
    intraday_boost = filter_oi_conflicts(intraday_boost, active_date)

    sector_badge_map: dict[str, dict[str, Any]] = {}
    for sec, st in sector_stats.items():
        cnt = max(1, st["cnt"])
        b_pct = round(st["bull"] / cnt * 100.0, 1)
        avg_mv = st["move_sum"] / cnt
        is_bull_s = avg_mv >= 0
        dir_lbl = "Bullish" if is_bull_s else "Bearish"
        sector_badge_map[sec] = {
            "label": f"NIFTY {sec} • {dir_lbl} ({b_pct if is_bull_s else round(100.0 - b_pct, 1)}%)",
            "is_bull": is_bull_s,
            "bull_pct": b_pct,
        }

    # Build PDF-style Top-14 Gainers & Top-14 Losers cards fused with TradeFinder R-Factor & Range Consolidation
    tf_by_sym = {x["symbol"]: x for x in all_tf}
    gainer_pool: list[dict[str, Any]] = []
    loser_pool: list[dict[str, Any]] = []
    early_gainer_ranks: list[tuple[str, float]] = []
    early_loser_ranks: list[tuple[str, float]] = []

    for sym, g in sym_groups.items():
        if sym in ("NIFTY50", "NIFTY 50"):
            continue
        o0 = float(g.iloc[0]["open"])
        c_last = float(g.iloc[-1]["close"])
        hi_day = float(g["high"].max())
        lo_day = float(g["low"].min())
        cum_vol = float(g["cum_vol"].iloc[-1])
        prev_c = float(prev_close_map.get(sym) or o0)
        chg_pct = round(((c_last - prev_c) / max(0.01, prev_c)) * 100.0, 2)
        intra_pct = round(((c_last - o0) / max(0.01, o0)) * 100.0, 2)
        turnover_cr = round((cum_vol * c_last) / 1e7, 2)

        # Early rank (at bar ~3 i.e. 09:30 or 3 bars prior) for rank delta (#4 -> #2 / NEW)
        early_idx = min(3, max(0, len(g) - 4))
        c_early = float(g.iloc[early_idx]["close"])
        early_chg = ((c_early - prev_c) / max(0.01, prev_c)) * 100.0
        if early_chg >= 0:
            early_gainer_ranks.append((sym, early_chg))
        else:
            early_loser_ranks.append((sym, early_chg))

        # Pause Candle detection in 09:15 - 10:30 window (bars 1..15)
        pause_time = None
        win_end = min(len(g), 16)
        for bi in range(1, win_end):
            b_cur = g.iloc[bi]
            b_prv = g.iloc[bi - 1]
            cur_r = float(b_cur["high"]) - float(b_cur["low"])
            prv_r = float(b_prv["high"]) - float(b_prv["low"])
            is_inside = float(b_cur["high"]) <= float(b_prv["high"]) * 1.0005 and float(b_cur["low"]) >= float(b_prv["low"]) * 0.9995
            is_tight = prv_r > 0 and cur_r <= 0.60 * prv_r
            if is_inside or is_tight:
                pause_time = str(b_cur["hhmm"])
                break

        rng_info = range_map.get(sym) or {
            "duration_days": 1,
            "range_low": round(lo_day, 2),
            "range_high": round(hi_day, 2),
            "range_pct": round(((hi_day - lo_day) / max(0.01, lo_day)) * 100.0, 2),
            "period": active_date,
            "volume_bias": "Neutral",
        }
        r_status = "BREAKOUT" if (c_last > rng_info["range_high"] or c_last < rng_info["range_low"]) else "IN RANGE"

        oi_info = oi_spurt_map.get(sym) or {"oi_spurt_pct": 0.0, "oi_spurt_chg": 0}
        sec = _SECTOR_MAP.get(sym, "OTHERS")
        sec_b = sector_badge_map.get(sec) or {"label": f"NIFTY {sec}", "is_bull": True}
        tf_match = tf_by_sym.get(sym)
        last_idx = len(g) - 1
        av, ar = tm_map.get((sym, last_idx), (1.0, 1.0))
        rel_v = round(cum_vol / max(1.0, av), 1)
        stair = round(abs(c_last - o0) / max(0.1, hi_day - lo_day), 2)
        rf_val = round(rel_v * (float(g["cum_rng_pct"].iloc[-1]) / max(0.25, ar)) * stair, 2)

        card = {
            "symbol": sym,
            "sector": sec,
            "sector_badge": sec_b["label"],
            "sector_bull": sec_b["is_bull"],
            "ltp": round(c_last, 2),
            "open": round(o0, 2),
            "high": round(hi_day, 2),
            "low": round(lo_day, 2),
            "prev_close": round(prev_c, 2),
            "change_pct": chg_pct,
            "intraday_pct": intra_pct,
            "volume": int(cum_vol),
            "turnover_cr": turnover_cr,
            "has_pause": pause_time is not None,
            "pause_time": pause_time,
            "oi_spurt_pct": oi_info["oi_spurt_pct"],
            "oi_spurt_chg": oi_info["oi_spurt_chg"],
            "range_status": r_status,
            "duration_days": rng_info["duration_days"],
            "range_low": rng_info["range_low"],
            "range_high": rng_info["range_high"],
            "range_pct": rng_info["range_pct"],
            "period": rng_info["period"],
            "volume_bias": rng_info["volume_bias"],
            "r_factor": tf_match["r_factor"] if tf_match else rf_val,
            "rvol": tf_match["rvol"] if tf_match else rel_v,
            "tf_confirmed": tf_match is not None,
            "tf_signal": tf_match["signal_type"] if tf_match else None,
            "tf_outcome": tf_match.get("outcome_label") if tf_match else None,
        }
        if chg_pct >= 0:
            gainer_pool.append(card)
        else:
            loser_pool.append(card)

    early_gainer_ranks.sort(key=lambda x: x[1], reverse=True)
    early_loser_ranks.sort(key=lambda x: x[1])
    eg_rank_map = {s: idx for idx, (s, _) in enumerate(early_gainer_ranks[:14], 1)}
    el_rank_map = {s: idx for idx, (s, _) in enumerate(early_loser_ranks[:14], 1)}

    gainer_pool.sort(key=lambda x: x["change_pct"], reverse=True)
    loser_pool.sort(key=lambda x: x["change_pct"])

    top_gainers = gainer_pool[:14]
    for idx, c in enumerate(top_gainers, 1):
        c["rank"] = idx
        pr = eg_rank_map.get(c["symbol"])
        c["prev_rank"] = pr
        c["is_new"] = pr is None

    top_losers = loser_pool[:14]
    for idx, c in enumerate(top_losers, 1):
        c["rank"] = idx
        pr = el_rank_map.get(c["symbol"])
        c["prev_rank"] = pr
        c["is_new"] = pr is None

    tot_adv_dec = max(1, bull_cnt + bear_cnt)
    nifty_signal = {
        **nifty_info,
        "advances": bull_cnt,
        "declines": bear_cnt,
        "unchanged": max(0, len(sym_groups) - bull_cnt - bear_cnt),
        "bull_pct": round((bull_cnt / tot_adv_dec) * 100.0, 1),
        "bear_pct": round((bear_cnt / tot_adv_dec) * 100.0, 1),
    }

    res = {
        "trade_date": active_date,
        "today_date": today_str,
        "available_dates": avail_dates,
        "setups": intraday_boost,
        "all_setups": all_tf,
        "bullish_top": bullish_top,
        "bearish_top": bearish_top,
        "top_gainers": top_gainers,
        "top_losers": top_losers,
        "nifty_signal": nifty_signal,
        "sector_scope": sector_scope,
        "bullish_sectors": bullish_sectors,
        "bearish_sectors": bearish_sectors,
        "sector_stocks": sector_stocks,
        "breakout_beacon": breakout_beacon,
        "summary": {
            "total_scanned": len(day_df["symbol"].unique()),
            "bullish_count": bull_cnt,
            "bearish_count": bear_cnt,
            "sentiment_pct": round(bull_cnt / max(1, bull_cnt + bear_cnt) * 100.0, 1),
            "top_rfactor": max((float(x.get("r_factor", 0.0)) for x in all_tf), default=0.0),
            "top_symbol": max(all_tf, key=lambda x: float(x.get("r_factor", 0.0)))["symbol"] if all_tf else "—",
            "avg_rfactor": round(sum(x["r_factor"] for x in all_tf) / len(all_tf), 2) if all_tf else 0.0,
            "leading_sector": sector_scope[0]["sector"] if sector_scope else "—",
            "leading_sector_dir": ("BULLISH" if sector_scope[0]["r_factor"] >= 0 else "BEARISH") if sector_scope else "NEUTRAL",
            "leading_sector_rf": sector_scope[0]["r_factor"] if sector_scope else 0.0,
        },
    }
    _RESULT_CACHE[cache_key] = res
    try:
        from app.database import db
        db.set_radar_cache(f"tradefinder:{active_date}:{top_n}", active_date, res, source_max_ts=max_ts)
        if trade_date is None:
            db.set_radar_cache(f"tradefinder:__latest__:{top_n}", active_date, res, source_max_ts=max_ts)
    except Exception:
        pass
    return res


def scan_orderblock_com_setups(trade_date: str | None = None, top_n: int = 10) -> dict[str, Any]:
    """
    OrderBlock.com Institutional 5m OB & Liquidity Board:
    - 50-session relative strength percentile rank (choppy stocks scored 0 & excluded)
    - Excludes abnormal event-risk crashes (|move| >= 3.8% early)
    - 5m Unmitigated Order Block + FVG/Displacement proof + Body-Close BOS
    - Entry at First Retest (Z) aligned with VWAP, 5m Close Invalidation (S1/R1), R:R >= 1.5
    Returns Top N (default 10).
    """
    from app.liquidity_engine import get_htf_liquidity_levels

    day_df, base_map, active_date, avail_dates, max_ts = _load_day_and_50d_baselines(trade_date)
    today_str = datetime.datetime.now(_ist_tz()).strftime("%Y-%m-%d")
    if day_df.empty or not active_date:
        return {"trade_date": active_date, "today_date": today_str, "available_dates": avail_dates, "setups": [], "summary": {}}
    active_d_obj = datetime.date.fromisoformat(active_date)

    cache_key = ("ob_v4", active_date, top_n, max_ts)
    if cache_key in _RESULT_CACHE:
        return _RESULT_CACHE[cache_key]

    _, tm_map = _load_20d_time_matched_and_pdhl(active_date)

    bull_cnt, bear_cnt, choppy_filtered = 0, 0, 0
    strength_scores: dict[str, float] = {}
    xray_dots: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    sym_df_map: dict[str, pd.DataFrame] = {}

    for sym, g in day_df.groupby("symbol"):
        g = g.reset_index(drop=True)
        if len(g) < 8:
            continue
        o0 = float(g.iloc[0]["open"])
        c_last = float(g.iloc[-1]["close"])
        if o0 <= 0 or c_last < 100.0:
            continue
        lv_htf = get_htf_liquidity_levels(sym, active_d_obj) or {}
        d_ema20 = float(lv_htf.get("daily_ema20") or 0.0)
        ob_long_trend_ok = (d_ema20 <= 0) or (o0 > d_ema20)
        ob_short_trend_ok = (d_ema20 <= 0) or (o0 < d_ema20)
        if c_last > o0:
            bull_cnt += 1
        elif c_last < o0:
            bear_cnt += 1

        avg_rng = base_map.get(sym, 2.0)
        day_ret_pct = (c_last - o0) / o0 * 100.0
        tot_hi = float(g["high"].max())
        tot_lo = float(g["low"].min())
        day_stair = abs(c_last - o0) / max(0.1, tot_hi - tot_lo)
        # Choppy stocks get 0 score per OrderBlock.com rule
        if day_stair < 0.35:
            choppy_filtered += 1
            strength_scores[sym] = 0.0
            xray_dots.append({"symbol": sym, "move_pct": round(day_ret_pct, 2), "is_choppy": True, "cmp": round(c_last, 2)})
            continue
        strength_scores[sym] = (abs(day_ret_pct) / avg_rng) * day_stair
        xray_dots.append({"symbol": sym, "move_pct": round(day_ret_pct, 2), "is_choppy": False, "cmp": round(c_last, 2)})

        cv = g["volume"].cumsum()
        cvp = (g["volume"] * (g["high"] + g["low"] + g["close"]) / 3.0).cumsum()
        g["vwap"] = (cvp / cv.replace(0, 1.0)).round(2)
        g["cum_vol"] = cv
        g["cum_hi"] = g["high"].cummax()
        g["cum_lo"] = g["low"].cummin()
        g["cum_rng_pct"] = (g["cum_hi"] - g["cum_lo"]) / o0 * 100.0
        g["body"] = (g["close"] - g["open"]).abs()
        avg_body = float(g["body"].iloc[:10].mean()) or 0.5
        base_lo = float(g["low"].iloc[:3].min())
        base_hi = float(g["high"].iloc[:3].max())

        def _ob_flow_ok(r_idx: int, d_str: str, px: float) -> bool:
            rb_row = g.iloc[r_idx]
            if d_str == "LONG" and float(rb_row["cum_lo"]) < base_lo * 0.999:
                return False
            if d_str == "SHORT" and float(rb_row["cum_hi"]) > base_hi * 1.001:
                return False
            av, ar = tm_map.get((sym, r_idx), (0.0, 0.0))
            if av <= 0 or ar <= 0:
                av, ar = tm_map.get((sym, min(27, r_idx)), (0.0, 0.0))
            if av <= 0 or ar <= 0:
                return False
            stair = abs(px - o0) / max(0.1, float(rb_row["cum_hi"]) - float(rb_row["cum_lo"]))
            rf = (float(rb_row["cum_vol"]) / av) * (float(rb_row["cum_rng_pct"]) / max(0.25, ar)) * stair
            return rf >= 1.25 and stair >= 0.45

        found: dict[str, Any] | None = None
        for i in range(4, min(54, len(g) - 2)):
            if found is not None:
                break
            b_i = g.iloc[i]
            c_i, o_i, vwap_i = float(b_i["close"]), float(b_i["open"]), float(b_i["vwap"])
            early_ret = abs((c_i - o0) / o0 * 100.0)
            if early_ret >= 3.8:
                continue  # Exclude event-risk outlier moves

            prev_hi = float(g["high"].iloc[max(0, i - 6) : i].max())
            prev_lo = float(g["low"].iloc[max(0, i - 6) : i].min())

            # Bullish OB: last red candle before body-close BOS + FVG/displacement
            fvg_bull = float(b_i["low"]) > float(g.iloc[i - 2]["high"])
            disp_bull = (c_i - o_i) >= 1.3 * avg_body
            if ob_long_trend_ok and c_i > prev_hi and c_i > vwap_i and (fvg_bull or disp_bull):
                ob_idx = None
                for k in range(i - 1, max(-1, i - 5), -1):
                    if float(g.iloc[k]["close"]) < float(g.iloc[k]["open"]):
                        ob_idx = k
                        break
                if ob_idx is not None:
                    ob_lo = round(float(g.iloc[ob_idx]["low"]), 2)
                    ob_hi = round(float(g.iloc[ob_idx]["high"]), 2)
                    for r in range(i + 1, min(len(g) - 1, i + 12)):
                        rb = g.iloc[r]
                        rc, rl, rvwap = float(rb["close"]), float(rb["low"]), float(rb["vwap"])
                        if rc < ob_lo:
                            break  # Mitigated / invalidated
                        if rl <= ob_hi * 1.001 and rc >= ob_lo and rc > rvwap and rc > float(rb["open"]) and _ob_flow_ok(r, "LONG", rc):
                            sl_px = round(min(ob_lo * 0.9965, rc * 0.9965), 2)
                            risk = max(rc * 0.0035, rc - sl_px)
                            tp1 = round(rc + risk * 1.5, 2)
                            tp2 = round(max(rc * 1.018, rc + risk * 2.2), 2)
                            rr_val = round((tp2 - rc) / max(0.1, risk), 1)
                            if rr_val >= 1.5:
                                out_lbl, out_bdg, _ = _eval_intraday_outcome(g, r, "LONG", rc, sl_px, tp2, close_invalidation=True, be_pct=1.1)
                                found = {
                                    "symbol": sym,
                                    "direction": "LONG",
                                    "strength_raw": round(strength_scores[sym], 3),
                                    "ob_low": ob_lo,
                                    "ob_high": ob_hi,
                                    "z_entry": round(rc, 2),
                                    "sl_invalidation": sl_px,
                                    "tp1": tp1,
                                    "tp2": tp2,
                                    "rr_ratio": f"1:{rr_val}",
                                    "proof": "FVG + BOS Close" if fvg_bull else "Displacement BOS",
                                    "vwap": round(rvwap, 2),
                                    "trigger_time": f"{rb['hhmm']} IST",
                                    "epoch_ts": int(rb["ts"]),
                                    "outcome_label": out_lbl,
                                    "outcome_badge": out_bdg,
                                }
                                break

            # Bearish OB: last green candle before body-close BOS + FVG/displacement
            fvg_bear = float(b_i["high"]) < float(g.iloc[i - 2]["low"])
            disp_bear = (o_i - c_i) >= 1.3 * avg_body
            if found is None and ob_short_trend_ok and c_i < prev_lo and c_i < vwap_i and (fvg_bear or disp_bear):
                ob_idx = None
                for k in range(i - 1, max(-1, i - 5), -1):
                    if float(g.iloc[k]["close"]) > float(g.iloc[k]["open"]):
                        ob_idx = k
                        break
                if ob_idx is not None:
                    ob_lo = round(float(g.iloc[ob_idx]["low"]), 2)
                    ob_hi = round(float(g.iloc[ob_idx]["high"]), 2)
                    for r in range(i + 1, min(len(g) - 1, i + 12)):
                        rb = g.iloc[r]
                        rc, rh, rvwap = float(rb["close"]), float(rb["high"]), float(rb["vwap"])
                        if rc > ob_hi:
                            break  # Mitigated / invalidated
                        if rh >= ob_lo * 0.999 and rc <= ob_hi and rc < rvwap and rc < float(rb["open"]) and _ob_flow_ok(r, "SHORT", rc):
                            sl_px = round(max(ob_hi * 1.0035, rc * 1.0035), 2)
                            risk = max(rc * 0.0035, sl_px - rc)
                            tp1 = round(rc - risk * 1.5, 2)
                            tp2 = round(min(rc * 0.982, rc - risk * 2.2), 2)
                            rr_val = round((rc - tp2) / max(0.1, risk), 1)
                            if rr_val >= 1.5:
                                out_lbl, out_bdg, _ = _eval_intraday_outcome(g, r, "SHORT", rc, sl_px, tp2, close_invalidation=True, be_pct=1.1)
                                found = {
                                    "symbol": sym,
                                    "direction": "SHORT",
                                    "strength_raw": round(strength_scores[sym], 3),
                                    "ob_low": ob_lo,
                                    "ob_high": ob_hi,
                                    "z_entry": round(rc, 2),
                                    "sl_invalidation": sl_px,
                                    "tp1": tp1,
                                    "tp2": tp2,
                                    "rr_ratio": f"1:{rr_val}",
                                    "proof": "FVG + BOS Close" if fvg_bear else "Displacement BOS",
                                    "vwap": round(rvwap, 2),
                                    "trigger_time": f"{rb['hhmm']} IST",
                                    "epoch_ts": int(rb["ts"]),
                                    "outcome_label": out_lbl,
                                    "outcome_badge": out_bdg,
                                }
                                break

        if found is not None:
            sym_df_map[sym] = g
            candidates.append(found)

    # Compute percentile rank across non-choppy universe
    all_vals = sorted(strength_scores.values())
    n_tot = max(1, len(all_vals))
    for item in candidates:
        val = item["strength_raw"]
        pos = sum(1 for v in all_vals if v <= val)
        item["percentile"] = round(pos / n_tot * 100.0, 1)

    candidates.sort(key=lambda x: x["strength_raw"], reverse=True)
    top = candidates[:top_n]
    for idx, item in enumerate(top, 1):
        item["rank"] = idx

    move_lookup = {d["symbol"]: d["move_pct"] for d in xray_dots}
    cmp_lookup = {d["symbol"]: d["cmp"] for d in xray_dots}
    for item in candidates:
        item["move_pct"] = move_lookup.get(item["symbol"], 0.0)
        item["cmp"] = cmp_lookup.get(item["symbol"], item["z_entry"])

    bullish_top = [x for x in candidates if x["direction"] == "LONG"][:5]
    bearish_top = [x for x in candidates if x["direction"] == "SHORT"][:5]
    for i, x in enumerate(bullish_top, 1):
        x["side_rank"] = i
    for i, x in enumerate(bearish_top, 1):
        x["side_rank"] = i

    # Enrich only final displayed setups with Sector, Buildup, CONF, Sparkline & 5m candles
    seen_enrich: set[str] = set()
    for item in top + bullish_top + bearish_top:
        s_sym = item["symbol"]
        if s_sym in seen_enrich:
            continue
        seen_enrich.add(s_sym)
        item["sector"] = _SECTOR_MAP.get(s_sym, "OTHERS")
        item["buildup"] = "LONG BUILD-UP" if item["direction"] == "LONG" else "SHORT BUILD-UP"
        item["conf"] = min(99, max(65, int(round(item["percentile"] * 0.72 + (18 if "FVG" in item["proof"] else 12) + min(10, abs(item["move_pct"]) * 2)))))
        vw = float(item.get("vwap") or item["z_entry"] or 1.0)
        item["vwap_dist_pct"] = round((float(item["cmp"]) - vw) / max(1.0, vw) * 100.0, 2)
        g_s = sym_df_map.get(s_sym)
        if g_s is not None and not g_s.empty:
            step = max(1, len(g_s) // 24)
            item["sparkline"] = [round(float(v), 2) for v in g_s["close"].iloc[::step].tolist()]
            item["candles_5m"] = [
                {
                    "t": str(r["hhmm"]),
                    "o": round(float(r["open"]), 2),
                    "h": round(float(r["high"]), 2),
                    "l": round(float(r["low"]), 2),
                    "c": round(float(r["close"]), 2),
                    "w": round(float(r["vwap"]), 2),
                }
                for _, r in g_s.iloc[:36].iterrows()
            ]
        else:
            item["sparkline"] = []
            item["candles_5m"] = []

    top_syms = {x["symbol"] for x in top}
    for dot in xray_dots:
        dot["is_top"] = dot["symbol"] in top_syms

    all_ob = _persist_and_merge_setups("ob_triggered_setups", active_date, top, sym_df_map, close_invalidation=True, be_pct=1.1)
    all_ob.sort(key=lambda x: (-int(x.get("epoch_ts", 0)), -float(x.get("strength_raw", 0))))
    for idx, item in enumerate(all_ob, 1):
        item["rank"] = idx
    bullish_ob_all = sorted([x for x in all_ob if x["direction"] == "LONG"], key=lambda x: x.get("strength_raw", 0), reverse=True)
    bearish_ob_all = sorted([x for x in all_ob if x["direction"] == "SHORT"], key=lambda x: x.get("strength_raw", 0), reverse=True)
    for i, x in enumerate(bullish_ob_all, 1):
        x["side_rank"] = i
    for i, x in enumerate(bearish_ob_all, 1):
        x["side_rank"] = i

    from app.market_recorder import filter_oi_conflicts
    all_tf = filter_oi_conflicts(all_tf, active_date)
    breakout_beacon = filter_oi_conflicts(breakout_beacon, active_date)
    intraday_boost = filter_oi_conflicts(intraday_boost, active_date)

    res = {
        "trade_date": active_date,
        "today_date": today_str,
        "available_dates": avail_dates,
        "setups": all_ob,
        "bullish_top": bullish_ob_all,
        "bearish_top": bearish_ob_all,
        "xray_dots": xray_dots,
        "summary": {
            "total_scanned": len(day_df["symbol"].unique()),
            "bullish_count": bull_cnt,
            "bearish_count": bear_cnt,
            "choppy_filtered": choppy_filtered,
            "active_ob_count": len(candidates),
        },
    }
    _RESULT_CACHE[cache_key] = res
    try:
        from app.database import db
        db.set_radar_cache(f"tradefinder:{active_date}:{top_n}", active_date, res, source_max_ts=max_ts)
        if trade_date is None:
            db.set_radar_cache(f"tradefinder:__latest__:{top_n}", active_date, res, source_max_ts=max_ts)
    except Exception:
        pass
    return res
