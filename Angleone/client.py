from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pandas as pd
import pyotp
from dotenv import load_dotenv
from SmartApi import SmartConnect

IST = timezone(timedelta(hours=5, minutes=30))
SCRIP_MASTER_URL = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
CACHE_DIR = Path(__file__).resolve().parent / ".cache"
SCRIP_CACHE_FILE = CACHE_DIR / "OpenAPIScripMaster.json"


class AngelOneClient:
    """Standalone Angel One SmartAPI client with TOTP auto-login, scrip mapping, candles, quotes & option metrics."""

    def __init__(self) -> None:
        env_path = Path(__file__).resolve().parent.parent / ".env"
        if env_path.exists():
            load_dotenv(env_path, override=False)
        self.api_key = os.getenv("ANGEL_API_KEY", "").strip()
        self.client_code = os.getenv("ANGEL_CLIENT_CODE", "").strip()
        self.pin = os.getenv("ANGEL_PIN", "").strip()
        self.totp_secret = os.getenv("ANGEL_TOTP_SECRET", "").strip()

        self._smart: SmartConnect | None = None
        self._jwt_token: str = ""
        self._feed_token: str = ""
        self._refresh_token: str = ""
        self._login_date: str = ""
        self._login_ts: float = 0.0

        self._eq_map: dict[str, dict[str, Any]] = {}
        self._fut_map: dict[str, list[dict[str, Any]]] = {}
        self._opt_map: dict[str, list[dict[str, Any]]] = {}
        self._master_loaded: bool = False

        # Dedicated thread-safe rate limiters & cooldowns for AngelOne SmartAPI
        # Historical getCandleData: ~3 req/s limit -> pace at 0.50s (2 req/s)
        # MarketData getMarketData: ~10 req/s limit -> pace at 0.15s (~6.5 req/s)
        self._candle_lock = threading.Lock()
        self._last_candle_call: float = 0.0
        self._candle_cooldown_until: float = 0.0
        self._market_lock = threading.Lock()
        self._last_market_call: float = 0.0
        self._market_cooldown_until: float = 0.0

    def login(self, force: bool = False) -> dict[str, Any]:
        """Auto-login via TOTP and cache JWT + feedToken for the trading day."""
        today_ist = datetime.now(IST).date().isoformat()
        if not force and self._smart and self._jwt_token and self._login_date == today_ist and (time.time() - self._login_ts < 6 * 3600):
            return {"ok": True, "cached": True, "client_code": self.client_code, "feed_token": bool(self._feed_token)}

        if not (self.api_key and self.client_code and self.pin and self.totp_secret):
            return {"ok": False, "error": "Missing ANGEL_API_KEY / ANGEL_CLIENT_CODE / ANGEL_PIN / ANGEL_TOTP_SECRET in .env"}

        smart = SmartConnect(api_key=self.api_key)
        totp = pyotp.TOTP(self.totp_secret).now()
        resp = smart.generateSession(self.client_code, self.pin, totp)
        if not resp or not resp.get("status"):
            return {"ok": False, "error": resp.get("message") if isinstance(resp, dict) else str(resp)}

        data = resp.get("data") or {}
        self._smart = smart
        self._jwt_token = str(data.get("jwtToken") or "")
        self._refresh_token = str(data.get("refreshToken") or "")
        self._feed_token = str(smart.getfeedToken() or data.get("feedToken") or "")
        self._login_date = today_ist
        self._login_ts = time.time()
        return {
            "ok": True,
            "cached": False,
            "client_code": self.client_code,
            "feed_token": bool(self._feed_token),
            "jwt_len": len(self._jwt_token),
        }

    def load_scrip_master(self, force_download: bool = False) -> dict[str, int]:
        """Download/cache OpenAPIScripMaster.json and index NSE Equity, NFO Futures, and NFO Options."""
        if self._master_loaded and not force_download:
            return {"eq": len(self._eq_map), "fut": len(self._fut_map), "opt": len(self._opt_map)}

        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        need_dl = force_download or not SCRIP_CACHE_FILE.exists() or (time.time() - SCRIP_CACHE_FILE.stat().st_mtime > 12 * 3600)
        if need_dl:
            with httpx.Client(timeout=30.0) as client:
                r = client.get(SCRIP_MASTER_URL)
                r.raise_for_status()
                SCRIP_CACHE_FILE.write_bytes(r.content)

        raw = json.loads(SCRIP_CACHE_FILE.read_text(encoding="utf-8"))
        eq_map: dict[str, dict[str, Any]] = {}
        fut_map: dict[str, list[dict[str, Any]]] = {}
        opt_map: dict[str, list[dict[str, Any]]] = {}

        for item in raw:
            exch = item.get("exch_seg")
            inst = item.get("instrumenttype")
            name = str(item.get("name") or "").upper()
            sym = str(item.get("symbol") or "").upper()
            if exch == "NSE" and sym.endswith("-EQ"):
                base = sym[:-3]
                eq_map[base] = item
            elif exch == "NFO" and inst in ("FUTSTK", "FUTIDX"):
                fut_map.setdefault(name, []).append(item)
            elif exch == "NFO" and inst in ("OPTSTK", "OPTIDX"):
                opt_map.setdefault(name, []).append(item)

        self._eq_map = eq_map
        self._fut_map = fut_map
        self._opt_map = opt_map
        self._master_loaded = True
        return {"eq": len(eq_map), "fut": len(fut_map), "opt": len(opt_map)}

    def _pace_call(self, lock: threading.Lock, last_attr: str, min_interval: float) -> None:
        with lock:
            now = time.monotonic()
            last_ts = getattr(self, last_attr, 0.0)
            wait = min_interval - (now - last_ts)
            if wait > 0:
                time.sleep(wait)
            setattr(self, last_attr, time.monotonic())

    def _call_with_rate_retry(
        self,
        fn,
        *args,
        kind: str = "market",
        **kwargs,
    ):
        is_candle = kind == "candle"
        cooldown_attr = "_candle_cooldown_until" if is_candle else "_market_cooldown_until"
        if time.monotonic() < getattr(self, cooldown_attr, 0.0):
            raise RuntimeError(f"AngelOne {kind} API in rate-limit cooldown")

        lock = self._candle_lock if is_candle else self._market_lock
        last_attr = "_last_candle_call" if is_candle else "_last_market_call"
        min_interval = 1.50 if is_candle else 0.20

        last_exc = None
        max_attempts = 1 if is_candle else 2
        for attempt in range(max_attempts):
            self._pace_call(lock, last_attr, min_interval)
            try:
                resp = fn(*args, **kwargs)
                # SmartAPI sometimes returns a dict with errorcode/message instead of raising
                if isinstance(resp, dict) and not resp.get("status"):
                    msg = str(resp.get("message") or "").lower()
                    if "access rate" in msg or "exceeding" in msg or "rate" in msg:
                        raise RuntimeError(f"AngelOne rate limit: {resp.get('message')}")
                return resp
            except Exception as exc:
                last_exc = exc
                msg = str(exc).lower()
                if "access rate" in msg or "exceeding" in msg or "rate" in msg or "json" in msg:
                    if attempt + 1 < max_attempts:
                        time.sleep(1.2)
                        continue
                    cooldown_sec = 60.0 if is_candle else 15.0
                    setattr(self, cooldown_attr, time.monotonic() + cooldown_sec)
                raise
        raise last_exc

    def get_eq_token(self, symbol: str) -> str | None:
        self.load_scrip_master()
        item = self._eq_map.get(symbol.upper())
        return str(item["token"]) if item else None

    def get_historical_candles(
        self,
        symbol: str,
        timeframe: str = "5m",
        days: int = 5,
        end_dt: datetime | None = None,
    ) -> pd.DataFrame:
        """Fetch historical OHLCV candles from AngelOne getCandleData in standard DataFrame format."""
        auth = self.login()
        if not auth.get("ok") or not self._smart:
            raise RuntimeError(f"AngelOne login failed: {auth}")

        token = self.get_eq_token(symbol)
        if not token:
            return pd.DataFrame()

        tf_map = {"1m": "ONE_MINUTE", "5m": "FIVE_MINUTE", "15m": "FIFTEEN_MINUTE", "1h": "ONE_HOUR", "1D": "ONE_DAY"}
        interval = tf_map.get(timeframe, "FIVE_MINUTE")
        end_ist = end_dt or datetime.now(IST)
        start_ist = end_ist - timedelta(days=days)

        params = {
            "exchange": "NSE",
            "symboltoken": str(token),
            "interval": interval,
            "fromdate": start_ist.strftime("%Y-%m-%d %H:%M"),
            "todate": end_ist.strftime("%Y-%m-%d %H:%M"),
        }
        resp = self._call_with_rate_retry(self._smart.getCandleData, params, kind="candle")
        if not resp or not resp.get("status"):
            raise RuntimeError(f"getCandleData error for {symbol}: {resp}")

        rows = resp.get("data") or []
        if not rows:
            return pd.DataFrame()

        df = pd.DataFrame(rows, columns=["dt_str", "open", "high", "low", "close", "volume"])
        df["ts"] = pd.to_datetime(df["dt_str"], utc=True).map(lambda x: int(x.timestamp()))
        for col in ("open", "high", "low", "close", "volume"):
            df[col] = pd.to_numeric(df[col], errors="coerce")
        return df[["ts", "open", "high", "low", "close", "volume"]].sort_values("ts").reset_index(drop=True)

    def get_batch_quotes(self, symbols: list[str], mode: str = "FULL") -> dict[str, dict[str, Any]]:
        """Fetch batch quotes (up to 50 NSE EQ tokens per call) via SmartAPI getMarketData."""
        auth = self.login()
        if not auth.get("ok") or not self._smart:
            raise RuntimeError(f"AngelOne login failed: {auth}")
        self.load_scrip_master()

        tok_to_sym: dict[str, str] = {}
        tokens: list[str] = []
        for sym in symbols:
            tok = self.get_eq_token(sym)
            if tok:
                tok_to_sym[tok] = sym.upper()
                tokens.append(tok)

        out: dict[str, dict[str, Any]] = {}
        for i in range(0, len(tokens), 50):
            chunk = tokens[i : i + 50]
            resp = self._call_with_rate_retry(self._smart.getMarketData, mode, {"NSE": chunk})
            if resp and resp.get("status"):
                fetched = (resp.get("data") or {}).get("fetched") or []
                for row in fetched:
                    tok = str(row.get("symbolToken") or "")
                    sym = tok_to_sym.get(tok)
                    if sym:
                        out[sym] = {
                            "ltp": float(row.get("ltp") or 0.0),
                            "open": float(row.get("open") or 0.0),
                            "high": float(row.get("high") or 0.0),
                            "low": float(row.get("low") or 0.0),
                            "close": float(row.get("close") or 0.0),
                            "volume": int(float(row.get("tradeVolume") or 0)),
                            "avg_price": float(row.get("avgPrice") or 0.0),
                            "depth": row.get("depth") or {},
                        }
            if i + 50 < len(tokens):
                time.sleep(0.2)
        return out

    def get_option_chain_metrics(self, symbol: str, spot_ltp: float | None = None) -> dict[str, Any]:
        """Fetch nearest-expiry ATM CE/PE OI and Bid-Ask spread % using NFO option tokens."""
        auth = self.login()
        if not auth.get("ok") or not self._smart:
            raise RuntimeError(f"AngelOne login failed: {auth}")
        self.load_scrip_master()

        sym_u = symbol.upper()
        opts = self._opt_map.get(sym_u) or []
        if not opts:
            return {"ok": False, "error": f"No NFO options found for {sym_u}"}

        if spot_ltp is None:
            q = self.get_batch_quotes([sym_u], mode="LTP")
            spot_ltp = float((q.get(sym_u) or {}).get("ltp") or 0.0)
        if spot_ltp <= 0:
            return {"ok": False, "error": f"Unable to determine spot LTP for {sym_u}"}

        # Parse nearest non-expired expiry
        now_d = datetime.now(IST).date()
        parsed_opts: list[tuple[datetime.date, float, str, dict[str, Any]]] = []
        for o in opts:
            exp_s = str(o.get("expiry") or "")
            tsym = str(o.get("symbol") or "")
            try:
                exp_d = datetime.strptime(exp_s, "%d%b%Y").date()
            except ValueError:
                continue
            if exp_d < now_d:
                continue
            strike = float(o.get("strike") or 0.0) / 100.0
            opt_type = "CE" if tsym.endswith("CE") else ("PE" if tsym.endswith("PE") else "")
            if opt_type and strike > 0:
                parsed_opts.append((exp_d, strike, opt_type, o))

        if not parsed_opts:
            return {"ok": False, "error": f"No active expiries for {sym_u}"}

        nearest_exp = min(x[0] for x in parsed_opts)
        exp_opts = [x for x in parsed_opts if x[0] == nearest_exp]
        strikes = sorted({x[1] for x in exp_opts})
        atm_strike = min(strikes, key=lambda k: abs(k - spot_ltp))

        ce_tok = next((str(x[3]["token"]) for x in exp_opts if x[1] == atm_strike and x[2] == "CE"), None)
        pe_tok = next((str(x[3]["token"]) for x in exp_opts if x[1] == atm_strike and x[2] == "PE"), None)
        nfo_tokens = [t for t in (ce_tok, pe_tok) if t]
        if not nfo_tokens:
            return {"ok": False, "error": f"ATM tokens missing for {sym_u} @ {atm_strike}"}

        resp = self._call_with_rate_retry(self._smart.getMarketData, "FULL", {"NFO": nfo_tokens})
        if not resp or not resp.get("status"):
            return {"ok": False, "error": f"getMarketData NFO failed: {resp}"}

        fetched = {str(r.get("symbolToken")): r for r in ((resp.get("data") or {}).get("fetched") or [])}

        def _leg_metrics(tok: str | None) -> dict[str, Any]:
            if not tok or tok not in fetched:
                return {"oi": 0, "ltp": 0.0, "spread_pct": None, "bid": 0.0, "ask": 0.0}
            r = fetched[tok]
            depth = r.get("depth") or {}
            buys = depth.get("buy") or []
            sells = depth.get("sell") or []
            bid = float(buys[0].get("price") or 0.0) if buys else 0.0
            ask = float(sells[0].get("price") or 0.0) if sells else 0.0
            spr = round((ask - bid) / ((ask + bid) / 2.0) * 100.0, 2) if (bid > 0 and ask >= bid) else None
            return {
                "oi": int(float(r.get("opnInterest") or 0)),
                "ltp": float(r.get("ltp") or 0.0),
                "bid": bid,
                "ask": ask,
                "spread_pct": spr,
            }

        ce_m = _leg_metrics(ce_tok)
        pe_m = _leg_metrics(pe_tok)
        return {
            "ok": True,
            "symbol": sym_u,
            "expiry": nearest_exp.isoformat(),
            "spot_ltp": spot_ltp,
            "atm_strike": atm_strike,
            "atm_ce": ce_m,
            "atm_pe": pe_m,
        }


angel_client = AngelOneClient()
