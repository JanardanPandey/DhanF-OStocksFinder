"""50-symbol batch AngelOne MarketData worker that synthesizes live 5m & 1D candles when Dhan is offline."""
from __future__ import annotations

import asyncio
import datetime
import time
from typing import Any

from app.playbook_engine import compute_market_breadth
from app.database import db
from app.error_logger import log_app_error

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


class AngelBatchCandleWorker:
    """Fetches all F&O stocks in 50-symbol batches via AngelOne getMarketData('FULL') and persists 5m/1D bars."""

    def __init__(self) -> None:
        self._trade_date: str = ""
        self._bars: dict[str, dict[str, Any]] = {}
        self._prev_cum_vol: dict[str, float] = {}
        self.last_quotes: dict[str, dict[str, Any]] = {}
        self.last_run_at: str | None = None
        self.last_symbol_count: int = 0

    def _reset_if_new_day(self, today_str: str) -> None:
        if self._trade_date != today_str:
            self._trade_date = today_str
            self._bars.clear()
            self._prev_cum_vol.clear()
            self.last_quotes.clear()

    async def poll_and_persist(self, symbols: list[str]) -> dict[str, Any]:
        """Fetch quotes in batches of 50 from AngelOne, update 5m & 1D bars in a single SQLite txn."""
        if not symbols:
            return {"ok": False, "count": 0}

        from Angleone.client import angel_client

        now_ist = datetime.datetime.now(IST)
        today_str = now_ist.date().isoformat()
        self._reset_if_new_day(today_str)

        # AngelOne get_batch_quotes automatically chunks into 50 symbols per getMarketData("FULL") call
        ao_quotes = await asyncio.to_thread(angel_client.get_batch_quotes, symbols, "FULL")
        if not ao_quotes:
            return {"ok": False, "count": 0}

        now_ts = int(time.time())
        bucket_ts = (now_ts // 300) * 300
        day_ts = int(datetime.datetime.combine(now_ist.date(), datetime.time(0, 0), tzinfo=IST).timestamp())

        rows_to_save: list[tuple[str, str, int, float, float, float, float, float, float]] = []
        quotes_for_breadth: dict[str, dict[str, Any]] = {}

        for sym_u, q in ao_quotes.items():
            ltp = float(q.get("ltp") or 0.0)
            if ltp <= 0.0:
                continue

            cum_vol = float(q.get("volume") or 0.0)
            day_open = float(q.get("open") or ltp)
            day_high = float(q.get("high") or ltp)
            day_low = float(q.get("low") or ltp)
            prev_close = float(q.get("close") or ltp)
            avg_p = float(q.get("avg_price") or ltp)

            quotes_for_breadth[sym_u] = {
                "last_price": ltp,
                "average_price": avg_p,
                "open": day_open,
                "high": day_high,
                "low": day_low,
                "prev_close": prev_close,
                "volume": cum_vol,
                "trade_date": today_str,
            }

            bar = self._bars.get(sym_u)
            if bar is None or bar["ts"] != bucket_ts:
                # Start a fresh 5m bar; volume delta starts from the previous bucket's cumulative volume
                base_vol = self._prev_cum_vol.get(sym_u, cum_vol)
                if cum_vol < base_vol:
                    base_vol = cum_vol
                bar = {
                    "ts": bucket_ts,
                    "open": ltp,
                    "high": ltp,
                    "low": ltp,
                    "close": ltp,
                    "base_vol": base_vol,
                    "volume": max(0.0, cum_vol - base_vol),
                }
                self._bars[sym_u] = bar
            else:
                bar["high"] = max(bar["high"], ltp)
                bar["low"] = min(bar["low"], ltp)
                bar["close"] = ltp
                bar["volume"] = max(0.0, cum_vol - bar["base_vol"])

            self._prev_cum_vol[sym_u] = cum_vol

            rows_to_save.append(
                (sym_u, "5m", bucket_ts, bar["open"], bar["high"], bar["low"], bar["close"], bar["volume"], 0.0)
            )
            rows_to_save.append(
                (sym_u, "1D", day_ts, day_open, day_high, day_low, ltp, cum_vol, 0.0)
            )

        if rows_to_save:
            with db.connect() as conn:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO candles (symbol, timeframe, ts, open, high, low, close, volume, oi)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows_to_save,
                )

        if quotes_for_breadth:
            self.last_quotes = quotes_for_breadth
            try:
                compute_market_breadth(quotes_for_breadth, source="live_angel")
            except Exception as exc:
                log_app_error("angel_batch_worker", "Compute breadth from 50-batch quotes", exc)

        self.last_run_at = now_ist.isoformat(timespec="seconds")
        self.last_symbol_count = len(quotes_for_breadth)
        return {"ok": True, "count": self.last_symbol_count, "bucket_ts": bucket_ts}


angel_batch_worker = AngelBatchCandleWorker()
