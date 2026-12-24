from __future__ import annotations

import asyncio
import csv
import datetime
import io
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.config import settings
from app.database import db
from app.dhan_client import dhan_client
from app.dhan_websocket import dhan_feed
from app.error_logger import log_app_error, read_errors_for_date, write_daily_error_digest
from app.market_calendar import is_market_hours, is_nse_holiday, is_trading_day
from app.paper_trader import paper_trader
from app.playbook_engine import is_valid_fno_symbol
from app.scanner import scanner

STATIC_DIR = Path(__file__).resolve().parent / "static"


class ScanRequest(BaseModel):
    symbols: list[str] | None = None


class OpenPaperTradeRequest(BaseModel):
    setup_id: str | None = None
    symbol: str | None = None
    style: str = "INTRADAY"
    direction: str = "LONG"
    grade: str = "A"
    entry_price: float | None = None
    stop_loss: float | None = None
    tp1: float | None = None
    tp2: float | None = None
    qty: int | None = None
    lot_size: int = 1
    notes: str = ""


class UpdateLevelsRequest(BaseModel):
    stop_loss: float | None = None
    tp1: float | None = None
    tp2: float | None = None


class RiskSettingsRequest(BaseModel):
    initial_capital: float | None = None
    risk_per_trade_inr: float | None = None
    max_sl_pct_intraday: float | None = None
    max_sl_pct_swing: float | None = None
    min_rr_ratio: float | None = None
    auto_paper_trade: bool | None = None


class UpdateTokenRequest(BaseModel):
    client_id: str
    access_token: str


class ConsentRequest(BaseModel):
    client_id: str
    app_id: str = ""
    app_secret: str = ""


class ConsumeConsentRequest(BaseModel):
    token_id: str
    app_id: str = ""
    app_secret: str = ""


async def _mtm_loop() -> None:
    while True:
        await asyncio.sleep(8)
        try:
            if not is_market_hours(start_hhmm=915, end_hhmm=1535):
                continue
            await scanner.refresh_paper_mtm()
        except Exception as exc:
            log_app_error("mtm_loop", "Live paper MTM refresh", exc)


async def _live_5m_candle_sync_loop() -> None:
    """Keeps 5m candles synced to SQLite during NSE trading hours (skips Sat/Sun/NSE holidays)."""
    await asyncio.sleep(2)
    tz_ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    dhan_sem = asyncio.Semaphore(4)
    rr_offset = 0
    ao_backfilled_date = ""
    ao_backfilled_syms: set[str] = set()
    last_ao_hist_ts = 0.0

    async def _sync_one_dhan(sym: str) -> None:
        async with dhan_sem:
            try:
                await asyncio.wait_for(
                    dhan_client.get_candles(sym, "5m", lookback_bars=80, use_cache=False),
                    timeout=15.0,
                )
            except Exception as exc:
                log_app_error("live_5m_sync", f"Fetch 5m candles for {sym}", exc)

    while True:
        try:
            now_ist = datetime.datetime.now(tz_ist)
            if is_market_hours(now_ist, start_hhmm=915, end_hhmm=1535):
                insts = db.get_instruments()
                syms = [
                    str(r["symbol"]).upper()
                    for r in insts
                    if r.get("symbol") and is_valid_fno_symbol(str(r["symbol"]))
                ]
                if syms:
                    auth = await dhan_client.check_auth()
                    if auth.get("connected"):
                        await asyncio.gather(*(_sync_one_dhan(s) for s in syms), return_exceptions=True)
                    else:
                        # AngelOne fallback mode:
                        # 1) Primary: 50-symbol batch getMarketData('FULL') worker -> updates 5m, 1D & breadth for ALL 216 stocks in ~5 calls!
                        from app.angel_batch_worker import angel_batch_worker
                        from Angleone.client import angel_client
                        import time as _time
                        try:
                            await angel_batch_worker.poll_and_persist(syms)
                        except Exception as exc:
                            log_app_error("angel_batch_worker", "50-batch live 5m/1D candle poll", exc)

                        # 2) Secondary: mover-prioritized getCandleData backfill (every ~18s) so morning movers
                        # get exact exchange OHLCV in minutes, then remaining stocks fill in for EOD AI training.
                        today_str = now_ist.date().isoformat()
                        if ao_backfilled_date != today_str:
                            ao_backfilled_date = today_str
                            ao_backfilled_syms.clear()

                        now_mono = _time.monotonic()
                        if now_mono >= getattr(angel_client, "_candle_cooldown_until", 0.0) and (now_mono - last_ao_hist_ts) >= 18.0:
                            last_ao_hist_ts = now_mono
                            q_map = getattr(angel_batch_worker, "last_quotes", {}) or {}
                            pending = [s for s in syms if s not in ao_backfilled_syms]
                            if not pending:
                                ao_backfilled_syms.clear()
                                pending = list(syms)
                            # Prioritize highest intraday movers first
                            pending.sort(
                                key=lambda s: (
                                    abs(float((q_map.get(s) or {}).get("last_price") or 0.0) - float((q_map.get(s) or {}).get("open") or 1.0))
                                    / max(0.01, float((q_map.get(s) or {}).get("open") or 1.0))
                                ),
                                reverse=True,
                            )
                            batch_syms = pending[:4]
                            for s in batch_syms:
                                if not is_market_hours(start_hhmm=915, end_hhmm=1535):
                                    break
                                if _time.monotonic() < getattr(angel_client, "_candle_cooldown_until", 0.0):
                                    break
                                try:
                                    await asyncio.wait_for(
                                        dhan_client.get_candles(s, "5m", lookback_bars=80, use_cache=False),
                                        timeout=16.0,
                                    )
                                    ao_backfilled_syms.add(s)
                                except Exception as exc:
                                    log_app_error("live_5m_sync", f"Fetch 5m candles for {s}", exc)
                                    if "cooldown" in str(exc).lower() or "rate" in str(exc).lower():
                                        break
                                await asyncio.sleep(4.5)
        except Exception as exc:
            log_app_error("live_5m_sync", "Live 5m candle sync loop", exc)
        await asyncio.sleep(6 if is_market_hours(start_hhmm=915, end_hhmm=1535) else 60)


async def _radar_prewarm_loop() -> None:
    """Background worker: when new 5m candles arrive (or cache is missing), recomputes all radars and persists to SQLite."""
    await asyncio.sleep(3)
    while True:
        try:
            from app.liquidity_engine import get_available_liquidity_dates, scan_point_in_time_liquidity_setups
            from app.ai_confluence_engine import scan_ai_sniper_setups
            from app.tradefinder_orderblock_engine import scan_tradefinder_rfactor
            from app.sector_pulse_engine import (
                _get_trading_dates_desc,
                get_coil_radar,
                get_sector_pulse_radar,
                get_smart_money_radar,
            )

            max_ts = await asyncio.to_thread(db.get_max_candle_ts, "5m")
            last_worker_ts = int(await asyncio.to_thread(db.get_job_state, "radar_worker_max_ts", "0") or 0)
            avail = await asyncio.to_thread(get_available_liquidity_dates)
            today_ist = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5, minutes=30))).date().isoformat()
            d = today_ist if today_ist in avail else (avail[0] if avail else today_ist)

            cache_checks = await asyncio.gather(
                *(
                    asyncio.to_thread(db.get_radar_cache, k)
                    for k in (
                        "smart_money:__latest__",
                        "coil_radar:__latest__",
                        "tradefinder:__latest__:10",
                        "sector_pulse:__latest__",
                        "liquidity:__latest__",
                        f"ai_sniper:{d}",
                    )
                )
            )
            missing_any = any(c is None for c in cache_checks)

            if max_ts > last_worker_ts or missing_any:
                await asyncio.to_thread(_get_trading_dates_desc, 30, True)
                await get_smart_money_radar(force_recompute=True)
                await get_coil_radar(force_recompute=True)
                await asyncio.to_thread(scan_tradefinder_rfactor, None, 10, True)
                await get_sector_pulse_radar(include_options=is_market_hours(start_hhmm=915, end_hhmm=1535), force_recompute=True)
                await asyncio.to_thread(scan_point_in_time_liquidity_setups, d, 2.0, 10.0, None, True)
                await asyncio.to_thread(scan_ai_sniper_setups, d, 70, 100.0, True)
                await asyncio.to_thread(db.set_job_state, "radar_worker_max_ts", str(max_ts))
        except Exception as exc:
            log_app_error("radar_prewarm", "Pre-warming HTF/AI/TradeFinder/Coil/SmartMoney caches", exc)
        await asyncio.sleep(15 if is_market_hours(start_hhmm=915, end_hhmm=1535) else 300)


async def _auto_retrain_loop() -> None:
    """Runs incremental post-market self-learning & LightGBM retrain once per NSE trading day after 15:45 IST."""
    await asyncio.sleep(30)
    tz_ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    while True:
        try:
            now_ist = datetime.datetime.now(tz_ist)
            today_ist = now_ist.date().isoformat()
            last_retrained_date = await asyncio.to_thread(db.get_job_state, "last_retrained_date", "")
            after_close = (now_ist.hour > 15) or (now_ist.hour == 15 and now_ist.minute >= 45)
            if is_trading_day(now_ist.date()) and after_close and last_retrained_date != today_ist:
                from app.liquidity_engine import get_available_liquidity_dates
                from app.self_learning_engine import run_daily_pipeline

                avail = await asyncio.to_thread(get_available_liquidity_dates)
                if today_ist in avail:
                    await asyncio.to_thread(run_daily_pipeline, trade_date=today_ist, auto_retrain=True)
                    await asyncio.to_thread(write_daily_error_digest, today_ist)
                    await asyncio.to_thread(db.set_job_state, "last_retrained_date", today_ist)
        except Exception as exc:
            log_app_error("auto_retrain", "Post-market AI self-learning & LightGBM retrain", exc)
        await asyncio.sleep(900)


async def _market_snapshot_recorder_loop() -> None:
    """Records 15-minute Nifty50, Sector trends, Top-10 Gainers/Losers, and Option Chain snapshots on trading days."""
    await asyncio.sleep(20)
    tz_ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    last_bucket = ""
    while True:
        try:
            now_ist = datetime.datetime.now(tz_ist)
            if is_market_hours(now_ist, start_hhmm=915, end_hhmm=1530):
                bucket = f"{now_ist.date().isoformat()}_{now_ist.hour:02d}_{(now_ist.minute // 15) * 15:02d}"
                if bucket != last_bucket:
                    from app.market_recorder import record_15m_market_snapshot
                    await record_15m_market_snapshot()
                    last_bucket = bucket
        except Exception as exc:
            log_app_error("market_recorder", "15m market/sector/option snapshot loop", exc)
        await asyncio.sleep(60)


async def _startup_warm_task() -> None:
    try:
        await asyncio.sleep(5)
        await scanner.build_watchlist(top_n=40)
        await scanner.refresh_live_momentum()
    except Exception as exc:
        log_app_error("startup_warm", "Background watchlist/momentum warmup", exc)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    await dhan_client.sync_fno_universe(force=False)
    await dhan_feed.start()
    warm_task = asyncio.create_task(_startup_warm_task())
    sync_5m_task = asyncio.create_task(_live_5m_candle_sync_loop())
    mtm_task = asyncio.create_task(_mtm_loop())
    prewarm_task = asyncio.create_task(_radar_prewarm_loop())
    retrain_task = asyncio.create_task(_auto_retrain_loop())
    recorder_task = asyncio.create_task(_market_snapshot_recorder_loop())
    try:
        yield
    finally:
        warm_task.cancel()
        sync_5m_task.cancel()
        mtm_task.cancel()
        prewarm_task.cancel()
        retrain_task.cancel()
        recorder_task.cancel()
        await dhan_feed.stop()


app = FastAPI(title="Dhan SMC & Price Action Setup Desk", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.exception_handler(Exception)
async def _global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    log_app_error("fastapi_http", f"{request.method} {request.url.path}", exc)
    return JSONResponse(status_code=500, content={"detail": str(exc)})


@app.get("/api/errors/today")
async def get_errors_today(date: str | None = None) -> dict[str, Any]:
    errors = read_errors_for_date(date)
    return {
        "ok": True,
        "date": date or datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5, minutes=30))).date().isoformat(),
        "is_trading_day": is_trading_day(),
        "is_nse_holiday": is_nse_holiday(),
        "count": len(errors),
        "errors": errors,
    }


@app.get("/api/market/snapshots")
async def get_market_snapshots(trade_date: str | None = None) -> dict[str, Any]:
    d = trade_date or datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5, minutes=30))).date().isoformat()
    with db.connect() as conn:
        breadth_rows = [dict(r) for r in conn.execute("SELECT * FROM market_breadth_snapshots WHERE trade_date=? ORDER BY ts DESC", (d,)).fetchall()]
        sector_rows = [dict(r) for r in conn.execute("SELECT * FROM sector_trend_snapshots WHERE trade_date=? ORDER BY ts DESC, sector_pct DESC", (d,)).fetchall()]
    return {"ok": True, "trade_date": d, "breadth_snapshots": breadth_rows, "sector_snapshots": sector_rows}


@app.get("/api/sector-pulse/radar")
async def get_sector_pulse_radar_api(trade_date: str | None = None, include_options: bool = True) -> dict[str, Any]:
    from app.sector_pulse_engine import get_sector_pulse_radar
    return await get_sector_pulse_radar(target_date=trade_date, include_options=include_options)


@app.get("/api/coil/radar")
async def get_coil_radar_api(trade_date: str | None = None) -> dict[str, Any]:
    from app.sector_pulse_engine import get_coil_radar
    return await get_coil_radar(target_date=trade_date)


@app.get("/api/smart-money/radar")
async def get_smart_money_radar_api(trade_date: str | None = None) -> dict[str, Any]:
    from app.sector_pulse_engine import get_smart_money_radar
    return await get_smart_money_radar(target_date=trade_date)


@app.get("/api/liquidity/htf-monitor")
async def get_htf_monitor_api(trade_date: str | None = None) -> dict[str, Any]:
    from app.sector_pulse_engine import get_htf_pullback_monitor
    return await get_htf_pullback_monitor(target_date=trade_date)


@app.get("/api/ai/stock-character")
async def get_stock_character_api(symbol: str | None = None) -> dict[str, Any]:
    with db.connect() as conn:
        if symbol:
            rows = conn.execute(
                "SELECT * FROM stock_behavior_dna WHERE symbol = ?",
                (symbol.upper().strip(),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM stock_behavior_dna ORDER BY trend_continuation_pct DESC, sessions_analyzed DESC"
            ).fetchall()
    return {"ok": True, "items": [dict(r) for r in rows]}


@app.get("/api/iv/snapshots")
async def get_iv_snapshots_api(trade_date: str | None = None, symbol: str | None = None) -> dict[str, Any]:
    with db.connect() as conn:
        if symbol:
            rows = conn.execute(
                "SELECT * FROM stock_iv_snapshots WHERE symbol = ? ORDER BY ts DESC LIMIT 100",
                (symbol.upper().strip(),),
            ).fetchall()
        elif trade_date:
            rows = conn.execute(
                "SELECT * FROM stock_iv_snapshots WHERE trade_date = ? ORDER BY ts DESC, avg_iv DESC",
                (trade_date,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM stock_iv_snapshots ORDER BY ts DESC, avg_iv DESC LIMIT 150"
            ).fetchall()
    return {"ok": True, "items": [dict(r) for r in rows]}


@app.get("/api/oi/daily-analysis")
async def get_oi_daily_analysis_api(trade_date: str | None = None) -> dict[str, Any]:
    from app.market_recorder import analyze_daily_oi_vs_setups_sync
    return await asyncio.to_thread(analyze_daily_oi_vs_setups_sync, trade_date)


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/api/health")
async def health() -> dict[str, Any]:
    auth = await dhan_client.check_auth()
    from Angleone.client import angel_client
    from app.angel_batch_worker import angel_batch_worker
    angel_configured = bool(angel_client.api_key and angel_client.client_code and angel_client.pin and angel_client.totp_secret)
    angel_connected = bool(angel_client._smart and angel_client._jwt_token)
    instruments = [i for i in db.get_instruments() if is_valid_fno_symbol(i["symbol"])]
    return {
        "auth": auth,
        "angel": {
            "configured": angel_configured,
            "connected": angel_connected,
            "batch_worker": {
                "last_run_at": angel_batch_worker.last_run_at,
                "last_symbol_count": angel_batch_worker.last_symbol_count,
            },
        },
        "scanner": scanner.status,
        "universe_count": len(instruments),
        "setups_count": len(db.get_setups()),
        "breadth": db.get_market_breadth(),
        "watchlist_dates": db.list_watchlist_dates(),
    }


@app.get("/api/universe")
async def get_universe(q: str = "") -> dict[str, Any]:
    items = [i for i in await dhan_client.sync_fno_universe() if is_valid_fno_symbol(i["symbol"])]
    if q.strip():
        needle = q.strip().upper()
        items = [i for i in items if needle in i["symbol"] or needle in i["name"].upper()]
    return {"items": items, "total": len(items)}


@app.post("/api/universe/sync")
async def sync_universe() -> dict[str, Any]:
    items = [i for i in await dhan_client.sync_fno_universe(force=True) if is_valid_fno_symbol(i["symbol"])]
    return {"total": len(items)}


@app.post("/api/scan")
async def run_scan(req: ScanRequest | None = None) -> dict[str, Any]:
    symbols = req.symbols if req else None
    return await scanner.scan_universe(symbols=symbols)


@app.get("/api/setups")
async def list_setups(
    style: str = Query(default="ALL"),
    direction: str = Query(default="ALL"),
    grade: str = Query(default="ALL"),
    playbook: str = Query(default="ALL"),
) -> dict[str, Any]:
    setups = db.get_setups()
    if style != "ALL":
        setups = [s for s in setups if s["style"] == style.upper()]
    if direction != "ALL":
        setups = [s for s in setups if s["direction"] == direction.upper()]
    if grade != "ALL":
        setups = [s for s in setups if s["grade"] == grade.upper()]
    if playbook != "ALL":
        pb = playbook.upper()
        if pb == "MONSTER":
            setups = [s for s in setups if s.get("monster_runner")]
        else:
            setups = [s for s in setups if str(s.get("playbook_tag", "")).upper() == pb]
    return {
        "items": setups,
        "total": len(setups),
        "scanner": scanner.status,
        "breadth": db.get_market_breadth(),
    }


@app.get("/api/breadth")
async def get_breadth() -> dict[str, Any]:
    b = db.get_market_breadth()
    if not b:
        b = await scanner.refresh_breadth()
    return b


@app.post("/api/breadth/refresh")
async def refresh_breadth() -> dict[str, Any]:
    return await scanner.refresh_breadth()


@app.get("/api/watchlist")
async def get_watchlist(
    target_date: str | None = Query(default=None),
    bias: str = Query(default="ALL"),
) -> dict[str, Any]:
    dates = db.list_watchlist_dates()
    if not dates:
        await scanner.build_watchlist()
        dates = db.list_watchlist_dates()
    resolved_date = target_date or (dates[0]["target_date"] if dates else None)
    items = db.get_daily_watchlist(resolved_date) if resolved_date else []
    if bias != "ALL":
        b = bias.upper()
        if b == "MONSTER":
            items = [i for i in items if "MONSTER" in str(i.get("tags", "")).upper()]
        else:
            items = [i for i in items if str(i.get("bias_hint", "")).upper() == b]
    copy_text = ", ".join(f"NSE:{i['symbol']}" for i in items)
    return {
        "target_date": resolved_date,
        "t1_date": items[0].get("t1_date") if items else None,
        "items": items,
        "total": len(items),
        "dates": dates,
        "copy_text": copy_text,
        "breadth": db.get_market_breadth(),
    }


@app.post("/api/watchlist/build")
async def build_watchlist(top_n: int = Query(default=40, ge=5, le=100)) -> dict[str, Any]:
    res = await scanner.build_watchlist(top_n=top_n)
    dates = db.list_watchlist_dates()
    items = res.get("items", [])
    return {
        "target_date": res.get("target_date"),
        "t1_date": res.get("t1_date"),
        "items": items,
        "total": len(items),
        "dates": dates,
        "copy_text": ", ".join(f"NSE:{i['symbol']}" for i in items),
    }


@app.get("/api/watchlist/live")
async def get_live_momentum_watchlist(bias: str = Query(default="OPTION_READY")) -> dict[str, Any]:
    items = db.get_live_momentum()
    if not items or "early_bar_eff" not in items[0]:
        res = await scanner.refresh_live_momentum()
        items = res.get("items", [])
    if bias != "ALL":
        b = bias.upper()
        if b == "OPTION_READY":
            items = [i for i in items if i.get("option_safe")]
        elif b == "WL":
            items = [i for i in items if i.get("in_watchlist")]
        elif b == "MONSTER":
            items = [i for i in items if i.get("monster_runner")]
        else:
            items = [i for i in items if str(i.get("direction", "")).upper() == b]
    breadth = db.get_market_breadth()
    return {
        "trade_date": breadth.get("trade_date") if breadth else None,
        "items": items,
        "total": len(items),
        "breadth": breadth,
    }


@app.post("/api/watchlist/live/refresh")
async def refresh_live_momentum_watchlist() -> dict[str, Any]:
    return await scanner.refresh_live_momentum()


@app.get("/api/alerts/live")
def get_live_alerts_feed(
    trade_date: str | None = Query(default=None),
    event_type: str | None = Query(default=None),
    limit: int = Query(default=250, ge=1, le=1000),
) -> dict[str, Any]:
    tz_ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    today_str = datetime.datetime.now(tz_ist).date().isoformat()

    with db.connect() as conn:
        date_rows = conn.execute(
            "SELECT DISTINCT trade_date FROM live_alerts ORDER BY trade_date DESC LIMIT 30"
        ).fetchall()
    avail_dates = [r["trade_date"] for r in date_rows if r["trade_date"]]
    if today_str not in avail_dates:
        avail_dates.insert(0, today_str)

    active_date = trade_date or avail_dates[0]
    alerts = db.get_live_alerts(trade_date=active_date, limit=limit)
    if event_type and event_type != "ALL":
        ev_u = event_type.upper()
        if ev_u == "BREAKOUTS":
            alerts = [a for a in alerts if a.get("event_type") in ("OB_BREAKOUT", "MOMENTUM_EXPANSION")]
        elif ev_u == "EXITS":
            alerts = [a for a in alerts if "EXIT" in str(a.get("event_type", "")) or a.get("event_type") == "TARGET_R1_HIT"]
        elif ev_u == "SMC":
            alerts = [
                a
                for a in alerts
                if a.get("event_type") in ("OB_BREAKOUT", "OB_RETEST_BOUNCE", "NEW_HIGHER_OB", "NEW_LOWER_OB")
            ]
        elif ev_u == "SQUEEZE":
            alerts = [a for a in alerts if a.get("event_type") == "INSTITUTIONAL_SQUEEZE"]
        else:
            alerts = [a for a in alerts if str(a.get("event_type", "")).upper() == ev_u]
    return {
        "total": len(alerts),
        "trade_date": active_date,
        "available_dates": avail_dates,
        "today_date": today_str,
        "alerts": alerts,
    }


@app.post("/api/alerts/clear")
async def clear_live_alerts(trade_date: str | None = Query(default=None)) -> dict[str, Any]:
    # Alert deletion permanently disabled to protect historical audit trail
    return {"ok": False, "message": "Alert deletion is permanently disabled to preserve audit history"}


@app.get("/api/liquidity/radar")
def get_liquidity_radar(
    trade_date: str | None = Query(default=None),
    min_rr: float = Query(default=2.0),
    min_reward_pts: float = Query(default=10.0),
    outcome: str | None = Query(default=None),
) -> dict[str, Any]:
    from app.liquidity_engine import scan_point_in_time_liquidity_setups, get_available_liquidity_dates
    from datetime import datetime, timezone, timedelta
    avail = get_available_liquidity_dates()
    today_ist = datetime.now(timezone(timedelta(hours=5, minutes=30))).date().isoformat()
    d = trade_date or (today_ist if today_ist in avail else (avail[0] if avail else today_ist))
    setups = scan_point_in_time_liquidity_setups(d, min_rr=min_rr, min_reward_pts=min_reward_pts, outcome_filter=outcome)
    return {
        "ok": True,
        "trade_date": str(d),
        "today_date": today_ist,
        "available_dates": avail,
        "count": len(setups),
        "setups": setups,
    }


@app.get("/api/option-chain/{symbol}")
async def get_symbol_option_chain(symbol: str) -> dict[str, Any]:
    sym_u = symbol.upper()
    if not is_valid_fno_symbol(sym_u):
        raise HTTPException(status_code=400, detail=f"Invalid F&O symbol: {symbol}")
    return await dhan_client.get_option_chain(sym_u)


@app.get("/api/websocket/status")
async def get_websocket_feed_status() -> dict[str, Any]:
    return dhan_feed.get_status()


@app.get("/api/ai/model-info")
async def get_ai_model_info() -> dict[str, Any]:
    from app.ai_confluence_engine import get_confluence_model
    bundle = get_confluence_model()
    if not bundle:
        return {"status": "unloaded", "model": None}
    return {
        "status": "loaded",
        "trained_at": bundle.get("trained_at"),
        "metrics": bundle.get("metrics"),
        "top_features": bundle.get("top_features"),
        "feature_count": len(bundle.get("feature_names", [])),
    }


@app.post("/api/ai/reload-model")
async def reload_ai_model() -> dict[str, Any]:
    from app.ai_confluence_engine import reload_confluence_model
    bundle = reload_confluence_model()
    return {
        "status": "success" if bundle else "error",
        "trained_at": bundle.get("trained_at") if bundle else None,
        "metrics": bundle.get("metrics") if bundle else None,
    }


@app.get("/api/ai/self-learning/status")
async def get_self_learning_status() -> dict[str, Any]:
    from app.self_learning_engine import load_learning_registry
    return load_learning_registry()


@app.post("/api/ai/self-learning/run")
async def trigger_self_learning(
    date: str | None = Query(default=None),
    no_retrain: bool = Query(default=False),
) -> dict[str, Any]:
    from app.self_learning_engine import run_daily_pipeline
    return run_daily_pipeline(trade_date=date, auto_retrain=not no_retrain)


@app.get("/api/ai/walk-forward-report")
async def get_walk_forward_report() -> dict[str, Any]:
    from app.walk_forward_learning_engine import get_wf_learning_report
    return get_wf_learning_report()


@app.get("/api/ai/setups")
def get_ai_sniper_setups(trade_date: str | None = Query(default=None)) -> dict[str, Any]:
    from app.ai_confluence_engine import scan_ai_sniper_setups
    from app.liquidity_engine import get_available_liquidity_dates
    from datetime import datetime, timezone, timedelta
    avail = get_available_liquidity_dates()
    today_ist = datetime.now(timezone(timedelta(hours=5, minutes=30))).date().isoformat()
    d = trade_date or (today_ist if today_ist in avail else (avail[0] if avail else today_ist))
    setups = scan_ai_sniper_setups(d)
    return {
        "ok": True,
        "trade_date": str(d),
        "today_date": today_ist,
        "available_dates": avail,
        "count": len(setups),
        "setups": setups,
    }


@app.get("/api/tradefinder/radar")
def get_tradefinder_radar(
    trade_date: str | None = Query(default=None),
    top_n: int = Query(default=10, ge=1, le=20),
) -> dict[str, Any]:
    from app.tradefinder_orderblock_engine import scan_tradefinder_rfactor
    return {"ok": True, **scan_tradefinder_rfactor(trade_date=trade_date, top_n=top_n)}


@app.post("/api/ai/walk-forward/run")
async def run_walk_forward_endpoint(lookback_days: int = Query(default=500, ge=90, le=1200)) -> dict[str, Any]:
    from app.walk_forward_learning_engine import run_multi_window_walk_forward
    return run_multi_window_walk_forward(lookback_days=lookback_days)


@app.get("/api/watchlist/csv")
async def export_watchlist_csv(target_date: str | None = Query(default=None)) -> Response:
    dates = db.list_watchlist_dates()
    resolved_date = target_date or (dates[0]["target_date"] if dates else None)
    items = db.get_daily_watchlist(resolved_date) if resolved_date else []
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Rank",
            "Symbol",
            "ExchangeSymbol",
            "TargetDate",
            "T1Date",
            "Bias",
            "Score",
            "TriggerTime",
            "Tags",
            "PM_RelVol",
            "T1_CLV",
            "ATR_Pct",
            "AntiChasing",
            "Reasons",
        ]
    )
    for row in items:
        writer.writerow(
            [
                row.get("rank", ""),
                row.get("symbol", ""),
                f"NSE:{row.get('symbol', '')}",
                row.get("target_date", resolved_date or ""),
                row.get("t1_date", ""),
                row.get("bias_hint", ""),
                row.get("score", ""),
                row.get("trigger_time", ""),
                row.get("tags", ""),
                row.get("pm_rv", ""),
                row.get("t1_clv", ""),
                row.get("atr_pct", ""),
                "YES" if row.get("anti_chasing") else "NO",
                " | ".join(row.get("reasons", [])),
            ]
        )
    filename = f"dhan_watchlist_{resolved_date or 'latest'}.csv"
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/chart/{symbol}")
async def get_chart(symbol: str, timeframe: str = Query(default="15m")) -> dict[str, Any]:
    return await scanner.get_chart_bundle(symbol=symbol, timeframe=timeframe)


@app.get("/api/paper/portfolio")
async def get_paper_portfolio() -> dict[str, Any]:
    return {
        "portfolio": paper_trader.get_portfolio_summary(),
        "positions": paper_trader.list_positions(status="OPEN"),
        "trades": paper_trader.list_trades(limit=100),
    }


@app.post("/api/paper/open")
async def open_paper_trade(req: OpenPaperTradeRequest) -> dict[str, Any]:
    try:
        if req.setup_id:
            setup = db.get_setup(req.setup_id)
            if not setup:
                raise ValueError("Setup not found; re-run scan or enter custom values.")
            pos = paper_trader.open_trade(
                symbol=setup["symbol"],
                style=setup["style"],
                direction=setup["direction"],
                grade=setup["grade"],
                entry_price=req.entry_price or setup["entry_price"],
                stop_loss=req.stop_loss or setup["stop_loss"],
                tp1=req.tp1 or setup["tp1"],
                tp2=req.tp2 or setup["tp2"],
                qty=req.qty or setup["suggested_qty"],
                lot_size=setup["lot_size"],
                setup_id=setup["id"],
                notes=req.notes or ", ".join(setup["reasons"][:3]),
            )
        else:
            if not req.symbol or req.entry_price is None or req.stop_loss is None:
                raise ValueError("symbol, entry_price, and stop_loss are required.")
            risk = abs(req.entry_price - req.stop_loss)
            mult = 1.0 if req.direction.upper() == "LONG" else -1.0
            tp1 = req.tp1 or round(req.entry_price + mult * risk * 1.5, 2)
            tp2 = req.tp2 or round(req.entry_price + mult * risk * 2.5, 2)
            inst = db.get_instrument(req.symbol.upper())
            pos = paper_trader.open_trade(
                symbol=req.symbol,
                style=req.style,
                direction=req.direction,
                grade=req.grade,
                entry_price=req.entry_price,
                stop_loss=req.stop_loss,
                tp1=tp1,
                tp2=tp2,
                qty=req.qty,
                lot_size=int(inst["fno_lot_size"]) if inst else req.lot_size,
                notes=req.notes,
            )
        return {"position": pos, "portfolio": paper_trader.get_portfolio_summary()}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/paper/positions/{pos_id}/close")
async def close_paper_position(pos_id: str) -> dict[str, Any]:
    try:
        res = paper_trader.close_position(pos_id)
        return {"result": res, "portfolio": paper_trader.get_portfolio_summary()}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/paper/positions/{pos_id}/breakeven")
async def move_breakeven(pos_id: str) -> dict[str, Any]:
    try:
        pos = paper_trader.move_sl_to_breakeven(pos_id)
        return {"position": pos}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/paper/positions/{pos_id}/levels")
async def update_levels(pos_id: str, req: UpdateLevelsRequest) -> dict[str, Any]:
    try:
        pos = paper_trader.update_sl_tp(pos_id, req.stop_loss, req.tp1, req.tp2)
        return {"position": pos}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/paper/refresh-mtm")
async def refresh_mtm() -> dict[str, Any]:
    return await scanner.refresh_paper_mtm()


@app.post("/api/paper/reset")
async def reset_paper() -> dict[str, Any]:
    return {"portfolio": paper_trader.reset_account()}


@app.post("/api/settings/risk")
async def update_risk(req: RiskSettingsRequest) -> dict[str, Any]:
    updated = db.update_risk_settings(req.model_dump())
    return {"settings": updated, "portfolio": paper_trader.get_portfolio_summary()}


@app.post("/api/dhan/auth/update-token")
async def update_dhan_token(req: UpdateTokenRequest) -> dict[str, Any]:
    dhan_client.update_credentials(client_id=req.client_id, access_token=req.access_token)
    auth = await dhan_client.check_auth(force=True)
    return {"auth": auth}


@app.post("/api/dhan/auth/generate-consent")
async def generate_dhan_consent(req: ConsentRequest) -> dict[str, Any]:
    try:
        return await dhan_client.generate_consent(req.client_id, req.app_id, req.app_secret)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/dhan/auth/consume-consent")
async def consume_dhan_consent(req: ConsumeConsentRequest) -> dict[str, Any]:
    try:
        data = await dhan_client.consume_consent(req.token_id, req.app_id, req.app_secret)
        auth = await dhan_client.check_auth(force=True)
        return {"auth": auth, "expiryTime": data.get("expiryTime")}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/dhan/callback")
async def dhan_oauth_callback(tokenId: str = Query(default="")) -> RedirectResponse:
    if tokenId.strip():
        try:
            await dhan_client.consume_consent(tokenId.strip())
        except Exception:
            pass
    return RedirectResponse(url="/")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=settings.app_host, port=settings.app_port, reload=False)
