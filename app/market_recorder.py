"""15-Minute Market, Nifty 50, Sector Trend & Option Chain Snapshot Recorder."""
from __future__ import annotations

import asyncio
import datetime
import json
from collections import defaultdict
from typing import Any, Dict, List

import httpx
import pandas as pd

from app.database import db
from app.dhan_client import dhan_client
from app.error_logger import log_app_error
from app.tradefinder_orderblock_engine import _SECTOR_MAP

TZ_IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


async def fetch_and_save_nifty50_candles() -> Dict[str, Any]:
    """Fetch NIFTY 50 5m candles via Dhan (IDX_I: 13) with AngelOne (NSE: 99926000) fallback."""
    now_ist = datetime.datetime.now(TZ_IST)
    to_date = now_ist.date().isoformat()
    from_date = (now_ist.date() - datetime.timedelta(days=5)).isoformat()
    bars: List[Dict[str, Any]] = []
    source = "none"

    auth = await dhan_client.check_auth()
    if auth.get("connected"):
        try:
            headers = dhan_client._headers()
            payload = {
                "securityId": "13",
                "exchangeSegment": "IDX_I",
                "instrument": "INDEX",
                "interval": "5",
                "fromDate": from_date,
                "toDate": to_date,
            }
            async with httpx.AsyncClient(timeout=12.0) as client:
                r = await client.post("https://api.dhan.co/v2/charts/intraday", headers=headers, json=payload)
            if r.status_code == 200:
                raw = r.json()
                ts_arr = raw.get("timestamp") or []
                o_arr = raw.get("open") or []
                h_arr = raw.get("high") or []
                l_arr = raw.get("low") or []
                c_arr = raw.get("close") or []
                v_arr = raw.get("volume") or [0] * len(ts_arr)
                for i in range(len(ts_arr)):
                    bars.append({
                        "ts": int(ts_arr[i]),
                        "open": float(o_arr[i]),
                        "high": float(h_arr[i]),
                        "low": float(l_arr[i]),
                        "close": float(c_arr[i]),
                        "volume": float(v_arr[i] if i < len(v_arr) else 0.0),
                        "oi": 0.0,
                    })
                source = "dhan_idx"
        except Exception as exc:
            log_app_error("market_recorder", "Dhan NIFTY50 5m fetch", exc)

    if not bars:
        try:
            from Angleone.client import angel_client

            def _fetch_ao() -> List[Dict[str, Any]]:
                angel_client.login()
                sc = angel_client._smart
                if sc is None:
                    return []
                frm = (now_ist - datetime.timedelta(days=5)).strftime("%Y-%m-%d 09:15")
                to = now_ist.strftime("%Y-%m-%d 15:30")
                res = sc.getCandleData({
                    "exchange": "NSE",
                    "symboltoken": "99926000",
                    "interval": "FIVE_MINUTE",
                    "fromdate": frm,
                    "todate": to,
                })
                out_bars = []
                for row in res.get("data") or []:
                    dt = datetime.datetime.fromisoformat(str(row[0]))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=TZ_IST)
                    out_bars.append({
                        "ts": int(dt.timestamp()),
                        "open": float(row[1]),
                        "high": float(row[2]),
                        "low": float(row[3]),
                        "close": float(row[4]),
                        "volume": float(row[5] or 0.0),
                        "oi": 0.0,
                    })
                return out_bars

            bars = await asyncio.wait_for(asyncio.to_thread(_fetch_ao), timeout=12.0)
            if bars:
                source = "angel_idx"
        except Exception as exc:
            log_app_error("market_recorder", "AngelOne NIFTY50 5m fallback", exc)

    if bars:
        db.save_candles("NIFTY50", "5m", bars)
    return {"ok": bool(bars), "source": source, "bars": len(bars)}


def _compute_nifty_regime() -> Dict[str, Any]:
    bars = db.load_candles("NIFTY50", "5m", 150)
    if len(bars) < 20:
        return {"nifty_ltp": 0.0, "nifty_ema20": 0.0, "nifty_ema50": 0.0, "nifty_vwap": 0.0, "nifty_regime": "SIDEWAYS"}
    df = pd.DataFrame(bars)
    ema20 = float(df["close"].ewm(span=20, adjust=False).mean().iloc[-1])
    ema50 = float(df["close"].ewm(span=50, adjust=False).mean().iloc[-1])
    ltp = float(df["close"].iloc[-1])
    today_str = datetime.datetime.now(TZ_IST).date().isoformat()
    dt_ist = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert(TZ_IST)
    today_df = df[dt_ist.dt.strftime("%Y-%m-%d") == today_str]
    if not today_df.empty:
        tp = (today_df["high"] + today_df["low"] + today_df["close"]) / 3.0
        vwap = float((tp * today_df["volume"]).sum() / max(1.0, float(today_df["volume"].sum())))
        if vwap <= 0:
            vwap = float(tp.mean())
    else:
        vwap = ltp
    if ltp > ema20 and ema20 > ema50 and ltp >= vwap:
        regime = "BULLISH"
    elif ltp < ema20 and ema20 < ema50 and ltp <= vwap:
        regime = "BEARISH"
    else:
        regime = "SIDEWAYS"
    return {
        "nifty_ltp": round(ltp, 2),
        "nifty_ema20": round(ema20, 2),
        "nifty_ema50": round(ema50, 2),
        "nifty_vwap": round(vwap, 2),
        "nifty_regime": regime,
    }


async def record_15m_market_snapshot() -> Dict[str, Any]:
    """Record Nifty50, Sector trends, Top-10 Gainers/Losers, and Option Chain snapshots."""
    await fetch_and_save_nifty50_candles()
    now_ist = datetime.datetime.now(TZ_IST)
    trade_date = now_ist.date().isoformat()
    bucket_min = (now_ist.minute // 15) * 15
    snap_dt = now_ist.replace(minute=bucket_min, second=0, microsecond=0)
    snap_ts = int(snap_dt.timestamp())
    hhmm = snap_dt.strftime("%H:%M")

    nifty = await asyncio.to_thread(_compute_nifty_regime)
    momentum = db.get_live_momentum()[:250]
    if not momentum:
        return {"ok": False, "reason": "no_live_momentum"}

    sector_moves: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    abv_vwap = 0
    green_open = 0
    valid = []
    for m in momentum:
        sym = str(m.get("symbol") or "").upper()
        chg = float(m.get("change_pct") or 0.0)
        ltp = float(m.get("ltp") or 0.0)
        vwap = float(m.get("vwap") or 0.0)
        if ltp <= 0:
            continue
        valid.append({"symbol": sym, "ltp": ltp, "change_pct": round(chg, 2), "r_factor": float(m.get("r_factor") or 0.0)})
        if vwap > 0 and ltp >= vwap:
            abv_vwap += 1
        if chg > 0:
            green_open += 1
        sec = _SECTOR_MAP.get(sym, "OTHERS")
        sector_moves[sec].append({"symbol": sym, "change_pct": round(chg, 2), "r_factor": float(m.get("r_factor") or 0.0)})

    sorted_v = sorted(valid, key=lambda x: x["change_pct"], reverse=True)
    top10_gainers = sorted_v[:10]
    top10_losers = sorted(valid, key=lambda x: x["change_pct"])[:10]
    n_tot = max(1, len(valid))
    abv_pct = round(abv_vwap / n_tot * 100.0, 1)
    green_pct = round(green_open / n_tot * 100.0, 1)

    with db.connect() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO market_breadth_snapshots
            (trade_date, ts, hhmm, nifty_ltp, nifty_regime, top10_gainers_json, top10_losers_json, abv_vwap_pct, green_open_pct)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                trade_date, snap_ts, hhmm, nifty["nifty_ltp"], nifty["nifty_regime"],
                json.dumps(top10_gainers), json.dumps(top10_losers), abv_pct, green_pct,
            ),
        )
        for sec, items in sector_moves.items():
            avg_sec = round(sum(i["change_pct"] for i in items) / max(1, len(items)), 2)
            sec_dir = "BULLISH" if avg_sec >= 0.35 else ("BEARISH" if avg_sec <= -0.35 else "NEUTRAL")
            leaders = sorted(items, key=lambda x: abs(x["change_pct"]), reverse=True)[:5]
            conn.execute(
                """
                INSERT OR REPLACE INTO sector_trend_snapshots
                (trade_date, ts, hhmm, nifty_ltp, nifty_ema20, nifty_ema50, nifty_vwap, nifty_regime, sector, sector_pct, sector_vs_nifty, sector_direction, leaders_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trade_date, snap_ts, hhmm, nifty["nifty_ltp"], nifty["nifty_ema20"],
                    nifty["nifty_ema50"], nifty["nifty_vwap"], nifty["nifty_regime"],
                    sec, avg_sec, avg_sec, sec_dir, json.dumps(leaders),
                ),
            )
        conn.commit()

    # Record live Option Chain + ATM IV snapshots for Top 10 Gainers, Top 10 Losers & Active Watchlist (up to 25 stocks)
    oc_saved = 0
    iv_saved = 0
    iv_syms: List[str] = []
    seen_iv: set[str] = set()
    for row in (top10_gainers[:10] + top10_losers[:10]):
        s_u = str(row.get("symbol") or "").upper()
        if s_u and s_u not in seen_iv:
            seen_iv.add(s_u)
            iv_syms.append(s_u)
    try:
        for w in db.get_daily_watchlist(trade_date)[:10]:
            s_u = str(w.get("symbol") or "").upper()
            if s_u and s_u not in seen_iv:
                seen_iv.add(s_u)
                iv_syms.append(s_u)
    except Exception:
        pass

    try:
        from app.sector_pulse_engine import _compute_coil_radar_sync, _compute_htf_pullback_monitor_sync
        co_res = await asyncio.to_thread(_compute_coil_radar_sync, trade_date)
        for b in co_res.get("today_breakouts", [])[:10]:
            s_u = str(b.get("symbol") or "").upper()
            if s_u and s_u not in seen_iv:
                seen_iv.add(s_u)
                iv_syms.append(s_u)
        htf_res = await asyncio.to_thread(_compute_htf_pullback_monitor_sync, trade_date)
        for it in htf_res.get("items", [])[:10]:
            s_u = str(it.get("symbol") or "").upper()
            if s_u and s_u not in seen_iv:
                seen_iv.add(s_u)
                iv_syms.append(s_u)
    except Exception:
        pass

    iv_rows_to_save: List[tuple] = []
    oi_rows_to_save: List[tuple] = []
    for sym in iv_syms[:30]:
        iv_r, oi_r = await _fetch_single_stock_iv_oi(sym, trade_date, snap_ts, hhmm)
        if iv_r or oi_r:
            oc_saved += 1
        if iv_r:
            iv_rows_to_save.append(iv_r)
        if oi_r:
            oi_rows_to_save.append(oi_r)
        await asyncio.sleep(0.35)

    iv_saved, oi_saved = _persist_iv_oi_rows(iv_rows_to_save, oi_rows_to_save)

    # Background sweep for ALL remaining F&O stocks (~186+) so every stock gets 15m OI & IV
    try:
        from app.playbook_engine import is_valid_fno_symbol
        all_fno = [str(i["symbol"]).upper() for i in db.get_instruments() if is_valid_fno_symbol(str(i.get("symbol") or ""))]
        rem_syms = [s for s in all_fno if s not in seen_iv]
        if rem_syms and not _FULL_OI_SWEEP_RUNNING:
            asyncio.create_task(_run_remaining_oi_sweep(rem_syms, trade_date, snap_ts, hhmm))
    except Exception:
        pass

    spurts_saved = await asyncio.to_thread(save_nse_oi_spurts_snapshot_sync, trade_date, snap_ts, hhmm)
    return {
        "ok": True,
        "hhmm": hhmm,
        "sectors": len(sector_moves),
        "oc_saved": oc_saved,
        "iv_saved": iv_saved,
        "oi_saved": oi_saved,
        "spurts_saved": spurts_saved,
        "nifty_regime": nifty["nifty_regime"],
    }


_FULL_OI_SWEEP_RUNNING = False
_NSE_OC_SESSION = None


def _classify_remarkable_oi_bias(
    tot_ce_oi: int,
    tot_pe_oi: int,
    tot_ce_chg: int,
    tot_pe_chg: int,
    ce_unw: int = 0,
    pe_unw: int = 0,
) -> str:
    """Require >= 1.25x dominance and >= 5% of total OI net shift (or unwinding + 3% shift)."""
    tot_oi = max(1, tot_ce_oi + tot_pe_oi)
    net_chg = tot_pe_chg - tot_ce_chg
    if (tot_pe_chg >= 1.25 * max(1, tot_ce_chg) and net_chg >= 0.05 * tot_oi) or (
        ce_unw > pe_unw and tot_pe_chg > 0 and net_chg >= 0.03 * tot_oi
    ):
        return "BULLISH_OI"
    if (tot_ce_chg >= 1.25 * max(1, tot_pe_chg) and -net_chg >= 0.05 * tot_oi) or (
        pe_unw > ce_unw and tot_ce_chg > 0 and -net_chg >= 0.03 * tot_oi
    ):
        return "BEARISH_OI"
    return "NEUTRAL"


def _fetch_nse_option_chain_oi_sync(sym: str) -> Dict[str, Any] | None:
    """3rd-tier NSE option-chain-v3 fallback (via contract-info expiry) when Dhan & AngelOne fail/block."""
    global _NSE_OC_SESSION
    try:
        import requests
        import urllib.parse
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Accept": "application/json, text/plain, */*",
            "Referer": "https://www.nseindia.com/option-chain",
        }
        if _NSE_OC_SESSION is None:
            _NSE_OC_SESSION = requests.Session()
            _NSE_OC_SESSION.get("https://www.nseindia.com", headers=headers, timeout=6)
        q_sym = urllib.parse.quote(sym)
        ci_url = f"https://www.nseindia.com/api/option-chain-contract-info?symbol={q_sym}"
        ci_resp = _NSE_OC_SESSION.get(ci_url, headers=headers, timeout=8)
        if ci_resp.status_code in (401, 403):
            _NSE_OC_SESSION.get("https://www.nseindia.com", headers=headers, timeout=6)
            ci_resp = _NSE_OC_SESSION.get(ci_url, headers=headers, timeout=8)
        expiry = ""
        if ci_resp.ok:
            exps = (ci_resp.json() or {}).get("expiryDates") or []
            if exps:
                expiry = str(exps[0])
        if not expiry:
            return None
        url = f"https://www.nseindia.com/api/option-chain-v3?type=Equity&symbol={q_sym}&expiry={urllib.parse.quote(expiry)}"
        resp = _NSE_OC_SESSION.get(url, headers=headers, timeout=8)
        if not resp.ok:
            return None
        payload = resp.json()
        recs = (payload.get("filtered") or {}).get("data") or (payload.get("records") or {}).get("data") or []
        if not recs:
            return None
        spot = float((payload.get("records") or {}).get("underlyingValue") or 0.0)
        tot_ce_oi = tot_pe_oi = tot_ce_chg = tot_pe_chg = ce_unw = pe_unw = 0
        atm_k = 0.0
        best_dist = 1e18
        ce_iv = pe_iv = 0.0
        for row in recs:
            k = float(row.get("strikePrice") or 0.0)
            ce = row.get("CE") or {}
            pe = row.get("PE") or {}
            tot_ce_oi += int(float(ce.get("openInterest") or 0))
            tot_pe_oi += int(float(pe.get("openInterest") or 0))
            c_chg = int(float(ce.get("changeinOpenInterest") or 0))
            p_chg = int(float(pe.get("changeinOpenInterest") or 0))
            tot_ce_chg += c_chg
            tot_pe_chg += p_chg
            if c_chg < 0:
                ce_unw += 1
            if p_chg < 0:
                pe_unw += 1
            if spot > 0 and k > 0 and abs(k - spot) < best_dist:
                best_dist = abs(k - spot)
                atm_k = k
                ce_iv = round(float(ce.get("impliedVolatility") or 0.0), 2)
                pe_iv = round(float(pe.get("impliedVolatility") or 0.0), 2)
        return {
            "source": "NSE_LIVE",
            "underlying_ltp": spot,
            "atm_strike": atm_k,
            "atm_ce_iv": ce_iv,
            "atm_pe_iv": pe_iv,
            "pcr": round(tot_pe_oi / max(1, tot_ce_oi), 2),
            "tot_ce_oi": tot_ce_oi,
            "tot_pe_oi": tot_pe_oi,
            "tot_ce_chg": tot_ce_chg,
            "tot_pe_chg": tot_pe_chg,
            "ce_unw": ce_unw,
            "pe_unw": pe_unw,
        }
    except Exception:
        return None


async def _fetch_single_stock_iv_oi(sym: str, trade_date: str, snap_ts: int, hhmm: str) -> tuple[tuple | None, tuple | None]:
    iv_row = None
    oi_row = None
    try:
        oc = await dhan_client.get_option_chain(sym)
        src = str((oc or {}).get("source") or "")
        if oc and src in ("DHAN_LIVE", "ANGEL_LIVE"):
            ce_iv = round(float(oc.get("atm_ce_iv") or 0.0), 2)
            pe_iv = round(float(oc.get("atm_pe_iv") or 0.0), 2)
            if ce_iv > 0 or pe_iv > 0:
                avg_iv = round((ce_iv + pe_iv) / (2.0 if (ce_iv > 0 and pe_iv > 0) else 1.0), 2)
                iv_skew = round(pe_iv - ce_iv, 2) if (ce_iv > 0 and pe_iv > 0) else 0.0
                iv_row = (
                    trade_date, snap_ts, hhmm, sym,
                    float(oc.get("underlying_ltp") or 0.0),
                    float(oc.get("atm_strike") or 0.0),
                    ce_iv, pe_iv, avg_iv, iv_skew,
                    float(oc.get("pcr") or 1.0), src,
                )
            strikes = oc.get("strikes") or []
            tot_ce_oi = sum(int(st.get("ce_oi") or 0) for st in strikes)
            tot_pe_oi = sum(int(st.get("pe_oi") or 0) for st in strikes)
            tot_ce_chg = sum(int(st.get("ce_chg_oi") or 0) for st in strikes)
            tot_pe_chg = sum(int(st.get("pe_chg_oi") or 0) for st in strikes)
            ce_unw = len(oc.get("call_unwinding_strikes") or [])
            pe_unw = len(oc.get("put_unwinding_strikes") or [])
            oi_bias = _classify_remarkable_oi_bias(tot_ce_oi, tot_pe_oi, tot_ce_chg, tot_pe_chg, ce_unw, pe_unw)
            oi_row = (
                trade_date, snap_ts, hhmm, sym,
                float(oc.get("underlying_ltp") or 0.0),
                float(oc.get("atm_strike") or 0.0),
                tot_ce_oi, tot_pe_oi, tot_ce_chg, tot_pe_chg,
                ce_unw, pe_unw, float(oc.get("pcr") or 1.0), oi_bias, src,
            )
            return iv_row, oi_row
    except Exception:
        pass

    # 3rd-tier NSE fallback if Dhan & AngelOne both failed/blocked
    nse_oc = await asyncio.to_thread(_fetch_nse_option_chain_oi_sync, sym)
    if nse_oc:
        ce_iv, pe_iv = nse_oc["atm_ce_iv"], nse_oc["atm_pe_iv"]
        if ce_iv > 0 or pe_iv > 0:
            avg_iv = round((ce_iv + pe_iv) / (2.0 if (ce_iv > 0 and pe_iv > 0) else 1.0), 2)
            iv_skew = round(pe_iv - ce_iv, 2) if (ce_iv > 0 and pe_iv > 0) else 0.0
            iv_row = (
                trade_date, snap_ts, hhmm, sym,
                nse_oc["underlying_ltp"], nse_oc["atm_strike"],
                ce_iv, pe_iv, avg_iv, iv_skew, nse_oc["pcr"], "NSE_LIVE",
            )
        oi_bias = _classify_remarkable_oi_bias(
            nse_oc["tot_ce_oi"], nse_oc["tot_pe_oi"], nse_oc["tot_ce_chg"], nse_oc["tot_pe_chg"],
            nse_oc["ce_unw"], nse_oc["pe_unw"],
        )
        oi_row = (
            trade_date, snap_ts, hhmm, sym,
            nse_oc["underlying_ltp"], nse_oc["atm_strike"],
            nse_oc["tot_ce_oi"], nse_oc["tot_pe_oi"], nse_oc["tot_ce_chg"], nse_oc["tot_pe_chg"],
            nse_oc["ce_unw"], nse_oc["pe_unw"], nse_oc["pcr"], oi_bias, "NSE_LIVE",
        )
    return iv_row, oi_row


def _persist_iv_oi_rows(iv_rows: List[tuple], oi_rows: List[tuple]) -> tuple[int, int]:
    iv_saved = oi_saved = 0
    if iv_rows:
        try:
            with db.connect() as conn:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO stock_iv_snapshots
                    (trade_date, ts, hhmm, symbol, spot_price, atm_strike, ce_iv, pe_iv, avg_iv, iv_skew, pcr, source)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    iv_rows,
                )
                conn.commit()
            iv_saved = len(iv_rows)
        except Exception:
            pass
    if oi_rows:
        try:
            with db.connect() as conn:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO option_oi_snapshots
                    (trade_date, ts, hhmm, symbol, spot_price, atm_strike, total_ce_oi, total_pe_oi,
                     ce_chg_oi, pe_chg_oi, call_unwinding_cnt, put_unwinding_cnt, pcr, oi_bias, source)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    oi_rows,
                )
                conn.commit()
            oi_saved = len(oi_rows)
        except Exception:
            pass
    return iv_saved, oi_saved


async def _run_remaining_oi_sweep(rem_syms: List[str], trade_date: str, snap_ts: int, hhmm: str) -> None:
    global _FULL_OI_SWEEP_RUNNING
    _FULL_OI_SWEEP_RUNNING = True
    try:
        iv_batch: List[tuple] = []
        oi_batch: List[tuple] = []
        for sym in rem_syms:
            iv_r, oi_r = await _fetch_single_stock_iv_oi(sym, trade_date, snap_ts, hhmm)
            if iv_r:
                iv_batch.append(iv_r)
            if oi_r:
                oi_batch.append(oi_r)
            if len(oi_batch) >= 20:
                _persist_iv_oi_rows(iv_batch, oi_batch)
                iv_batch.clear()
                oi_batch.clear()
            await asyncio.sleep(0.45)
        if iv_batch or oi_batch:
            _persist_iv_oi_rows(iv_batch, oi_batch)
    finally:
        _FULL_OI_SWEEP_RUNNING = False


_OI_SPURT_CACHE: tuple[float, Dict[str, Dict[str, float]]] | None = None


def fetch_live_nse_oi_spurts_sync() -> Dict[str, Dict[str, float]]:
    """Fetch NSE live-analysis-oi-spurts-underlyings with 120s cache."""
    import time as _time
    global _OI_SPURT_CACHE
    now_m = _time.monotonic()
    if _OI_SPURT_CACHE and (now_m - _OI_SPURT_CACHE[0]) < 120.0:
        return _OI_SPURT_CACHE[1]

    out: Dict[str, Dict[str, float]] = {}
    try:
        import requests
        sess = requests.Session()
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": "https://www.nseindia.com/market-data/oi-spurts",
        }
        sess.get("https://www.nseindia.com", headers=headers, timeout=6)
        resp = sess.get("https://www.nseindia.com/api/live-analysis-oi-spurts-underlyings", headers=headers, timeout=8)
        if resp.ok:
            for item in (resp.json().get("data") or []):
                sym = str(item.get("symbol") or "").upper().strip()
                if not sym:
                    continue
                out[sym] = {
                    "oi_spurt_pct": round(float(item.get("avgInOI") or 0.0), 2),
                    "total_turnover": round(float(item.get("total") or 0.0), 2),
                    "underlying_value": round(float(item.get("underlyingValue") or 0.0), 2),
                }
            if out:
                _OI_SPURT_CACHE = (now_m, out)
    except Exception:
        pass
    return out


def filter_oi_conflicts(items: List[Dict[str, Any]], trade_date: str, dir_key: str = "direction") -> List[Dict[str, Any]]:
    """Attach opt_oi_bias from option_oi_snapshots and remove OI-conflicting setups (LONG+BEARISH_OI / SHORT+BULLISH_OI)."""
    if not items:
        return items
    oi_map = get_latest_option_oi_map_sync(trade_date)
    if not oi_map:
        return items
    kept: List[Dict[str, Any]] = []
    for it in items:
        sym = str(it.get("symbol") or "").upper()
        d = str(it.get(dir_key) or "").upper()
        bias = str((oi_map.get(sym) or {}).get("oi_bias") or "")
        it["opt_oi_bias"] = bias
        if (d == "LONG" and bias == "BEARISH_OI") or (d == "SHORT" and bias == "BULLISH_OI"):
            continue
        kept.append(it)
    return kept


def save_nse_oi_spurts_snapshot_sync(trade_date: str, snap_ts: int, hhmm: str) -> int:
    data = fetch_live_nse_oi_spurts_sync()
    if not data:
        return 0
    saved = 0
    try:
        with db.connect() as conn:
            for sym, vals in data.items():
                conn.execute(
                    """
                    INSERT OR REPLACE INTO nse_oi_spurts_snapshots
                    (trade_date, ts, hhmm, symbol, oi_spurt_pct, total_turnover, underlying_value)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (trade_date, snap_ts, hhmm, sym, vals["oi_spurt_pct"], vals["total_turnover"], vals["underlying_value"]),
                )
                saved += 1
            conn.commit()
    except Exception:
        pass
    return saved


def get_oi_spurts_map_sync(target_date: str) -> Dict[str, Dict[str, float]]:
    """Return latest OI Spurt % per symbol from DB snapshots, falling back to live NSE if today."""
    out: Dict[str, Dict[str, float]] = {}
    try:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT symbol, oi_spurt_pct, total_turnover, underlying_value "
                "FROM nse_oi_spurts_snapshots WHERE trade_date = ? ORDER BY ts ASC",
                (target_date,),
            ).fetchall()
        for r in rows:
            out[str(r["symbol"]).upper()] = {
                "oi_spurt_pct": round(float(r["oi_spurt_pct"] or 0.0), 2),
                "total_turnover": round(float(r["total_turnover"] or 0.0), 2),
                "underlying_value": round(float(r["underlying_value"] or 0.0), 2),
            }
    except Exception:
        pass
    if not out and target_date == datetime.datetime.now(TZ_IST).date().isoformat():
        out = fetch_live_nse_oi_spurts_sync()
    return out


def get_latest_option_oi_map_sync(target_date: str) -> Dict[str, Dict[str, Any]]:
    """Return latest recorded Option Chain OI Change & Bias per symbol for target_date."""
    out: Dict[str, Dict[str, Any]] = {}
    try:
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT symbol, hhmm, ce_chg_oi, pe_chg_oi, call_unwinding_cnt, put_unwinding_cnt, pcr, oi_bias "
                "FROM option_oi_snapshots WHERE trade_date = ? ORDER BY ts ASC",
                (target_date,),
            ).fetchall()
        for r in rows:
            out[str(r["symbol"]).upper()] = {
                "hhmm": str(r["hhmm"]),
                "ce_chg_oi": int(r["ce_chg_oi"] or 0),
                "pe_chg_oi": int(r["pe_chg_oi"] or 0),
                "call_unwinding_cnt": int(r["call_unwinding_cnt"] or 0),
                "put_unwinding_cnt": int(r["put_unwinding_cnt"] or 0),
                "pcr": round(float(r["pcr"] or 1.0), 2),
                "oi_bias": str(r["oi_bias"] or "NEUTRAL"),
            }
    except Exception:
        pass
    return out


def filter_oi_conflicts(items: List[Dict[str, Any]], trade_date: str, dir_key: str = "direction") -> List[Dict[str, Any]]:
    """Attach opt_oi_bias from option_oi_snapshots and remove OI-conflicting setups (LONG+BEARISH_OI / SHORT+BULLISH_OI)."""
    if not items:
        return items
    oi_map = get_latest_option_oi_map_sync(trade_date)
    if not oi_map:
        return items
    kept: List[Dict[str, Any]] = []
    for it in items:
        sym = str(it.get("symbol") or "").upper()
        d = str(it.get(dir_key) or "").upper()
        bias = str((oi_map.get(sym) or {}).get("oi_bias") or "")
        it["opt_oi_bias"] = bias
        if (d == "LONG" and bias == "BEARISH_OI") or (d == "SHORT" and bias == "BULLISH_OI"):
            continue
        kept.append(it)
    return kept


def analyze_daily_oi_vs_setups_sync(target_date: str | None = None) -> Dict[str, Any]:
    """Daily analysis comparing confirmed Coil + HTF Pullback setups against recorded OI Change & OI Spurts."""
    if not target_date:
        target_date = datetime.datetime.now(TZ_IST).date().isoformat()

    oi_map = get_latest_option_oi_map_sync(target_date)
    spurt_map = get_oi_spurts_map_sync(target_date)

    from app.sector_pulse_engine import _compute_coil_radar_sync, _compute_htf_pullback_monitor_sync
    co = _compute_coil_radar_sync(target_date)
    htf = _compute_htf_pullback_monitor_sync(target_date)

    records: List[Dict[str, Any]] = []
    for b in co.get("today_breakouts", []):
        sym = str(b.get("symbol") or "").upper()
        d = str(b.get("direction") or "")
        oi = oi_map.get(sym, {})
        bias = oi.get("oi_bias", "NO_DATA")
        oi_match = (d == "LONG" and bias == "BULLISH_OI") or (d == "SHORT" and bias == "BEARISH_OI")
        oi_conflict = (d == "LONG" and bias == "BEARISH_OI") or (d == "SHORT" and bias == "BULLISH_OI")
        records.append({
            "source": f"COIL_{b.get('coil_days', 0)}D",
            "symbol": sym,
            "direction": d,
            "trigger_time": b.get("trigger_time"),
            "outcome": b.get("outcome"),
            "oi_bias": bias,
            "ce_chg_oi": oi.get("ce_chg_oi", 0),
            "pe_chg_oi": oi.get("pe_chg_oi", 0),
            "oi_spurt_pct": spurt_map.get(sym, {}).get("oi_spurt_pct", 0.0),
            "oi_match": oi_match,
            "oi_conflict": oi_conflict,
        })

    for it in htf.get("items", []):
        sym = str(it.get("symbol") or "").upper()
        d = str(it.get("direction") or "")
        oi = oi_map.get(sym, {})
        bias = oi.get("oi_bias", "NO_DATA")
        oi_match = (d == "LONG" and bias == "BULLISH_OI") or (d == "SHORT" and bias == "BEARISH_OI")
        oi_conflict = (d == "LONG" and bias == "BEARISH_OI") or (d == "SHORT" and bias == "BULLISH_OI")
        out_status = "TARGET_HIT" if (it.get("h10") or it.get("h15")) else ("STOPPED_OUT" if it.get("hsl") else "OPEN")
        records.append({
            "source": f"HTF_{it.get('mode', 'REV')}",
            "symbol": sym,
            "direction": d,
            "trigger_time": it.get("trigger_time"),
            "outcome": out_status,
            "oi_bias": bias,
            "ce_chg_oi": oi.get("ce_chg_oi", 0),
            "pe_chg_oi": oi.get("pe_chg_oi", 0),
            "oi_spurt_pct": spurt_map.get(sym, {}).get("oi_spurt_pct", 0.0),
            "oi_match": oi_match,
            "oi_conflict": oi_conflict,
        })

    def _stats(sub: List[Dict[str, Any]]) -> Dict[str, Any]:
        res = [x for x in sub if x["outcome"] in ("TARGET_HIT", "STOPPED_OUT")]
        w = sum(1 for x in res if x["outcome"] == "TARGET_HIT")
        l = sum(1 for x in res if x["outcome"] == "STOPPED_OUT")
        return {
            "total": len(sub),
            "resolved": len(res),
            "wins": w,
            "losses": l,
            "win_rate": round(w / len(res) * 100.0, 1) if res else 0.0,
        }

    return {
        "ok": True,
        "trade_date": target_date,
        "oi_symbols_recorded": len(oi_map),
        "spurts_symbols_recorded": len(spurt_map),
        "summary": {
            "all_setups": _stats(records),
            "oi_confirmed": _stats([r for r in records if r["oi_match"]]),
            "oi_conflict": _stats([r for r in records if r["oi_conflict"]]),
            "spurt_3pct_plus": _stats([r for r in records if r["oi_spurt_pct"] >= 3.0]),
        },
        "items": records,
    }
