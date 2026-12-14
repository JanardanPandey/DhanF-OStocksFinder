from __future__ import annotations

import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, date, timedelta, timezone
from pathlib import Path

import pandas as pd

from Angleone.client import angel_client
from app.ai_confluence_engine import _has_htf_wall_ahead
from app.liquidity_engine import get_available_liquidity_dates, get_htf_liquidity_levels
from app.playbook_engine import is_valid_fno_symbol

IST = timezone(timedelta(hours=5, minutes=30))
DB_PATH = Path(__file__).resolve().parent.parent / "data" / "trading_setup.db"


def fetch_sym_30d(sym: str) -> tuple[str, pd.DataFrame]:
    for attempt in range(3):
        try:
            df = angel_client.get_historical_candles(sym, timeframe="5m", days=31)
            return sym, df
        except Exception:
            time.sleep(0.8 * (attempt + 1))
    return sym, pd.DataFrame()


def main() -> None:
    t0 = time.perf_counter()
    auth = angel_client.login(force=True)
    if not auth.get("ok"):
        print("LOGIN_FAILED:", auth)
        return
    angel_client.load_scrip_master()

    conn = sqlite3.connect(str(DB_PATH))
    all_syms = sorted([r[0] for r in conn.execute("SELECT DISTINCT symbol FROM instruments").fetchall() if is_valid_fno_symbol(r[0])])
    conn.close()
    mapped_syms = [s for s in all_syms if angel_client.get_eq_token(s)]
    print(f"Fetching 31d 5m candles from AngelOne for {len(mapped_syms)} F&O symbols...")

    ao_frames: dict[str, pd.DataFrame] = {}
    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = [ex.submit(fetch_sym_30d, sym) for sym in mapped_syms]
        for fut in as_completed(futs):
            sym, df = fut.result()
            if not df.empty:
                ao_frames[sym] = df

    print(f"Fetched AngelOne 5m data for {len(ao_frames)}/{len(mapped_syms)} symbols in {time.perf_counter()-t0:.1f}s")

    dates = sorted(get_available_liquidity_dates(), reverse=True)[:20]
    lvp_trades = []

    for d_str in sorted(dates):
        d_obj = date.fromisoformat(d_str)
        s_ep = int(datetime(d_obj.year, d_obj.month, d_obj.day, 9, 15, tzinfo=IST).timestamp())
        e_ep = int(datetime(d_obj.year, d_obj.month, d_obj.day, 15, 30, tzinfo=IST).timestamp())

        for sym, full_ao in ao_frames.items():
            df = full_ao[(full_ao["ts"] >= s_ep) & (full_ao["ts"] <= e_ep)].sort_values("ts").reset_index(drop=True)
            if len(df) < 7 or float(df.iloc[0]["close"]) < 100.0:
                continue
            lv = get_htf_liquidity_levels(sym, d_obj)
            if not lv:
                continue

            pdh_p, pdl_p = float(lv.get("daily_bsl") or 0.0), float(lv.get("daily_ssl") or 0.0)
            r3, s3 = float(lv.get("camarilla_r3") or 0.0), float(lv.get("camarilla_s3") or 0.0)
            pdc_p = ((r3 + s3) / 2.0) if (r3 > 0 and s3 > 0) else ((pdh_p + pdl_p) / 2.0)
            if pdc_p <= 0:
                continue
            max_ce, max_pe = float(lv.get("max_call_oi") or 0.0), float(lv.get("max_put_oi") or 0.0)

            o0, c2 = float(df.iloc[0]["open"]), float(df.iloc[2]["close"])
            pct_930 = (c2 - pdc_p) / pdc_p * 100.0
            pct_open_930 = (c2 - o0) / o0 * 100.0 if o0 > 0 else 0.0
            max_l, min_s = max(pct_930, pct_open_930), min(pct_930, pct_open_930)
            d_ema20, d_trend = float(lv.get("daily_ema20") or 0.0), int(lv.get("daily_trend") or 0)
            t1_pos = ((pdc_p - pdl_p) / max(0.01, pdh_p - pdl_p)) if (pdh_p > pdl_p and pdc_p > 0) else 0.5
            long_ok = (d_trend >= 0) and (d_ema20 <= 0 or pdc_p > d_ema20) and (t1_pos >= 0.40)
            short_ok = (d_trend <= 0) and (d_ema20 <= 0 or pdc_p < d_ema20) and (t1_pos <= 0.60)
            bias = "LONG" if (long_ok and 0.80 <= max_l < 2.5 and abs(pct_open_930) < 2.5) else (
                "SHORT" if (short_ok and -2.5 < min_s <= -0.80 and abs(pct_open_930) < 2.5) else None
            )
            if not bias:
                continue

            b0_hi, b0_lo = float(df.iloc[0]["high"]), float(df.iloc[0]["low"])
            min_vol = float(df["volume"].iloc[:3].min())
            cv = df["volume"].cumsum()
            cvp = (df["volume"] * (df["high"] + df["low"] + df["close"]) / 3.0).cumsum()
            df["vwap"] = (cvp / cv.replace(0, 1.0)).round(2)

            pending = None
            b2 = df.iloc[2]
            c2_, o2_, h2_, l2_, v2_, cw2_ = float(b2["close"]), float(b2["open"]), float(b2["high"]), float(b2["low"]), float(b2["volume"]), float(b2["vwap"])
            if 0 < v2_ <= min_vol and ((c2_ < o2_) if bias == "LONG" else (c2_ > o2_)) and ((h2_ - l2_) / max(0.01, c2_) * 100.0 <= 1.0):
                pending = (h2_ if bias == "LONG" else l2_, l2_ if bias == "LONG" else h2_, (c2_ >= cw2_ * 0.998 if bias == "LONG" else c2_ <= cw2_ * 1.002))

            for t in range(3, min(7, len(df))):
                bar = df.iloc[t]
                c, o, h, l, v, cw = float(bar["close"]), float(bar["open"]), float(bar["high"]), float(bar["low"]), float(bar["volume"]), float(bar["vwap"])
                if bias == "LONG" and (l < b0_lo or c < cw):
                    break
                if bias == "SHORT" and (h > b0_hi or c > cw):
                    break
                if pending is not None:
                    pe, psl, p_vw_ok = pending
                    rp = abs(pe - psl) / pe * 100.0 if pe > 0 else 0.0
                    ext_o = abs(pe - o0) / o0 * 100.0 if o0 > 0 else 0.0
                    ext_p = abs(pe - pdc_p) / pdc_p * 100.0
                    trig = (c > pe and l > psl and c > cw and c > o) if bias == "LONG" else (c < pe and h < psl and c < cw and c < o)
                    if trig and p_vw_ok and 0.12 <= rp <= 1.00 and ext_o < 2.8 and ext_p < 3.0:
                        oi_blk = (max_ce > 0 and pe < max_ce and (max_ce - pe) / pe < 0.004) if bias == "LONG" else (max_pe > 0 and pe > max_pe and (pe - max_pe) / pe < 0.004)
                        if not oi_blk and not _has_htf_wall_ahead(lv, bias, h if bias == "LONG" else l, min_room_pct=0.50):
                            ent = c
                            risk = abs(ent - psl)
                            if risk > 0:
                                tp2 = ent + 2.0 * risk if bias == "LONG" else ent - 2.0 * risk
                                be_t = ent + 1.0 * risk if bias == "LONG" else ent - 1.0 * risk
                                fut = df.iloc[t + 1 :]
                                r_out, be_act, max_r = None, False, 0.0
                                for _, fb in fut.iterrows():
                                    fh, fl = float(fb["high"]), float(fb["low"])
                                    max_r = max(max_r, (fh - ent) / risk if bias == "LONG" else (ent - fl) / risk)
                                    if bias == "LONG":
                                        if fl <= (ent if be_act else psl):
                                            r_out = 0.0 if be_act else -1.0
                                            break
                                        if fh >= tp2:
                                            r_out = 2.0
                                            break
                                        if fh >= be_t:
                                            be_act = True
                                    else:
                                        if fh >= (ent if be_act else psl):
                                            r_out = 0.0 if be_act else -1.0
                                            break
                                        if fl <= tp2:
                                            r_out = 2.0
                                            break
                                        if fl <= be_t:
                                            be_act = True
                                if r_out is None:
                                    ec = float(fut.iloc[-1]["close"]) if len(fut) else ent
                                    r_out = ((ec - ent) / risk) if bias == "LONG" else ((ent - ec) / risk)
                                lvp_trades.append({
                                    "date": d_str,
                                    "time": datetime.fromtimestamp(int(bar["ts"]), tz=IST).strftime("%H:%M IST"),
                                    "sym": sym,
                                    "dir": bias,
                                    "ent": round(ent, 2),
                                    "sl": round(psl, 2),
                                    "r": round(r_out, 2),
                                    "max_r": round(max_r, 2),
                                })
                            break
                    pending = None
                if 0 < v < min_vol:
                    min_vol = v
                    if ((c < o) if bias == "LONG" else (c > o)) and ((h - l) / max(0.01, c) * 100.0 <= 0.70):
                        pending = (h if bias == "LONG" else l, l if bias == "LONG" else h, (c > cw if bias == "LONG" else c < cw))

    ldf = pd.DataFrame(lvp_trades)
    if ldf.empty:
        print("NO TRADES")
        return
    lw = len(ldf[ldf["r"] > 0])
    lb = len(ldf[ldf["r"] == 0])
    ll = len(ldf[ldf["r"] < 0])
    lgw = ldf[ldf["r"] > 0]["r"].sum()
    lgl = abs(ldf[ldf["r"] < 0]["r"].sum())
    print(f"ANGELONE_LVP_20D: n={len(ldf)} | W={lw} BE={lb} L={ll} | WR(exBE)={lw/max(1,lw+ll)*100:.1f}% | PF={lgw/max(0.01,lgl):.2f} | TotalR={ldf['r'].sum():.2f}R")
    for row in lvp_trades:
        print("AO_LVP:", row)


if __name__ == "__main__":
    main()
