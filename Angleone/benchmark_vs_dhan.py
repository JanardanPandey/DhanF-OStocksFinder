from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from Angleone.client import angel_client

IST = timezone(timedelta(hours=5, minutes=30))
DB_PATH = Path(__file__).resolve().parent.parent / "data" / "trading_setup.db"


def main() -> None:
    print("=== 1. TOTP AUTO-LOGIN ===")
    t0 = time.perf_counter()
    auth = angel_client.login(force=True)
    t_login = (time.perf_counter() - t0) * 1000
    print(f"Login ({t_login:.0f} ms):", auth)
    if not auth.get("ok"):
        return

    print("\n=== 2. SCRIP MASTER MAPPING ===")
    t0 = time.perf_counter()
    counts = angel_client.load_scrip_master()
    t_master = (time.perf_counter() - t0) * 1000
    print(f"Master ({t_master:.0f} ms): {counts}")

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    fno_syms = [r["symbol"] for r in conn.execute("SELECT DISTINCT symbol FROM instruments ORDER BY symbol").fetchall()]
    mapped = [s for s in fno_syms if angel_client.get_eq_token(s)]
    missing = [s for s in fno_syms if not angel_client.get_eq_token(s)]
    print(f"Universe Mapped: {len(mapped)}/{len(fno_syms)} | Missing ({len(missing)}): {missing[:10]}")

    print("\n=== 3. BATCH QUOTES (FULL MODE, 50/CALL) ===")
    t0 = time.perf_counter()
    quotes = angel_client.get_batch_quotes(mapped, mode="FULL")
    t_quotes = (time.perf_counter() - t0) * 1000
    print(f"Fetched {len(quotes)}/{len(mapped)} quotes in {t_quotes:.0f} ms ({len(mapped)//50 + 1} REST calls)")
    for s in ["RELIANCE", "SWIGGY", "KARURVYSYA", "MCX"]:
        if s in quotes:
            q = quotes[s]
            print(f"  {s:10s}: LTP={q['ltp']} O={q['open']} H={q['high']} L={q['low']} V={q['volume']}")

    print("\n=== 4. 5M CANDLES LATENCY & ACCURACY VS DHAN DB (2026-12-11) ===")
    s_ep = int(datetime(2026, 12, 11, 9, 15, tzinfo=IST).timestamp())
    e_ep = int(datetime(2026, 12, 11, 15, 30, tzinfo=IST).timestamp())
    for sym in ["RELIANCE", "INFY", "SWIGGY", "KARURVYSYA", "MCX"]:
        t0 = time.perf_counter()
        df_ao = angel_client.get_historical_candles(sym, timeframe="5m", days=5)
        t_c = (time.perf_counter() - t0) * 1000
        df_ao_11 = df_ao[(df_ao["ts"] >= s_ep) & (df_ao["ts"] <= e_ep)].copy() if not df_ao.empty else pd.DataFrame()

        db_rows = conn.execute(
            "SELECT ts, open, high, low, close, volume FROM candles WHERE symbol=? AND timeframe='5m' AND ts>=? AND ts<=? ORDER BY ts ASC",
            (sym, s_ep, e_ep),
        ).fetchall()
        df_dh = pd.DataFrame([dict(r) for r in db_rows])

        if not df_ao_11.empty and not df_dh.empty:
            merged = pd.merge(df_ao_11, df_dh, on="ts", suffixes=("_ao", "_dh"))
            max_close_diff = float((merged["close_ao"] - merged["close_dh"]).abs().max()) if len(merged) else -1.0
            mean_close_diff = float((merged["close_ao"] - merged["close_dh"]).abs().mean()) if len(merged) else -1.0
            print(
                f"  {sym:10s}: {t_c:5.0f} ms | AO_bars={len(df_ao_11):2d} vs Dhan_bars={len(df_dh):2d} | "
                f"matched={len(merged):2d} | mean_diff=Rs {mean_close_diff:.3f} | max_diff=Rs {max_close_diff:.3f}"
            )
        else:
            print(f"  {sym:10s}: {t_c:5.0f} ms | AO_bars={len(df_ao_11)} | Dhan_bars={len(df_dh)}")
        time.sleep(0.35)

    print("\n=== 5. ATM OPTION OI & BID-ASK SPREAD ===")
    for sym in ["ZYDUSLIFE", "HINDPETRO", "SWIGGY"]:
        t0 = time.perf_counter()
        oc = angel_client.get_option_chain_metrics(sym)
        t_oc = (time.perf_counter() - t0) * 1000
        print(f"  {sym:10s} ({t_oc:4.0f} ms):", oc)
        time.sleep(0.35)

    conn.close()


if __name__ == "__main__":
    main()
