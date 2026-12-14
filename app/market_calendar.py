"""NSE Trading Calendar & Holiday Checker (with live NSE API + local cache + 2026 fallback)."""
from __future__ import annotations

import datetime
import json
import threading
import time
from pathlib import Path
from typing import Set

import httpx

TZ_IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
CACHE_PATH = DATA_DIR / "nse_holidays.json"

# Hardcoded 2026 NSE trading holidays fallback (from MomentumStocksFiner)
FALLBACK_HOLIDAYS_2026: Set[str] = {
    "2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31",
    "2026-04-03", "2026-04-14", "2026-05-01", "2026-05-28",
    "2026-06-26", "2026-09-14", "2026-10-02", "2026-10-20",
    "2026-11-10", "2026-11-24", "2026-12-25",
}

_lock = threading.Lock()
_cached_holidays: Set[str] = set(FALLBACK_HOLIDAYS_2026)
_last_fetch_ts: float = 0.0
_CACHE_TTL_SEC = 12 * 3600  # refresh at most twice a day


def _load_disk_cache() -> tuple[Set[str], float]:
    try:
        if CACHE_PATH.exists():
            raw = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            dates = set(raw.get("holidays", []))
            fetched_at = float(raw.get("fetched_at", 0.0))
            return dates | FALLBACK_HOLIDAYS_2026, fetched_at
    except Exception:
        pass
    return set(FALLBACK_HOLIDAYS_2026), 0.0


def _save_disk_cache(holidays: Set[str], fetched_at: float) -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        CACHE_PATH.write_text(
            json.dumps({"fetched_at": fetched_at, "holidays": sorted(holidays)}, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass


def fetch_nse_holidays_sync(force: bool = False) -> Set[str]:
    """Return set of YYYY-MM-DD NSE trading holidays, fetching live from NSE once per 12h."""
    global _cached_holidays, _last_fetch_ts
    now = time.time()

    with _lock:
        if _last_fetch_ts == 0.0:
            disk_set, disk_ts = _load_disk_cache()
            _cached_holidays = disk_set
            _last_fetch_ts = disk_ts

        if not force and (now - _last_fetch_ts) < _CACHE_TTL_SEC:
            return set(_cached_holidays)

    fetched: Set[str] = set()
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.nseindia.com/resources/exchange-communication-holidays",
    }
    try:
        with httpx.Client(headers=headers, timeout=15.0, follow_redirects=True) as client:
            # Prime NSE cookies first
            client.get("https://www.nseindia.com")
            resp = client.get("https://www.nseindia.com/api/holiday-master?type=trading")
            if resp.status_code == 200:
                data = resp.json()
                for seg in ("FO", "CM", "CBM"):
                    for h in data.get(seg, []) or []:
                        dt_str = str(h.get("tradingDate") or "").strip()
                        if not dt_str:
                            continue
                        try:
                            dt = datetime.datetime.strptime(dt_str, "%d-%b-%Y").date()
                            fetched.add(dt.isoformat())
                        except ValueError:
                            pass
    except Exception:
        pass

    with _lock:
        if fetched:
            _cached_holidays = fetched | FALLBACK_HOLIDAYS_2026
            _last_fetch_ts = now
            _save_disk_cache(_cached_holidays, now)
        elif _last_fetch_ts == 0.0:
            _last_fetch_ts = now - (_CACHE_TTL_SEC - 1800)  # retry in 30m if first fetch failed
        return set(_cached_holidays)


def is_nse_holiday(d: datetime.date | None = None) -> bool:
    if d is None:
        d = datetime.datetime.now(TZ_IST).date()
    holidays = fetch_nse_holidays_sync(force=False)
    return d.isoformat() in holidays


def is_trading_day(d: datetime.date | None = None) -> bool:
    """True only on Mon-Fri excluding NSE trading holidays."""
    if d is None:
        d = datetime.datetime.now(TZ_IST).date()
    if d.weekday() >= 5:  # Saturday=5, Sunday=6
        return False
    return not is_nse_holiday(d)


def is_market_hours(now_ist: datetime.datetime | None = None, start_hhmm: int = 915, end_hhmm: int = 1535) -> bool:
    if now_ist is None:
        now_ist = datetime.datetime.now(TZ_IST)
    if not is_trading_day(now_ist.date()):
        return False
    hhmm = now_ist.hour * 100 + now_ist.minute
    return start_hhmm <= hhmm <= end_hhmm
