import os
import sys
sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')
import asyncio
import threading
import queue
from fastapi import FastAPI, Depends, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from contextlib import asynccontextmanager
from datetime import datetime

from database import engine, Base, get_db, SessionLocal
from models import StockMetadata, IntradaySnapshot, BreakoutSignal, IndexSnapshot, MarketOISpurtSnapshot, MarketContractSpurtSnapshot, OneWayMomentumSignal
from websocket_manager import manager
from OptionChainAnalysis import OptionsStockList, run_main_scheduler_loop, run_periodic_indices_loop
from MomentumWorker import momentum_worker_loop
from SpurtsAnalyzer import run_spurts_analyzer_loop, spurts_scoring_worker_loop, spurts_queue

# Queue to pass stock snapshots from scheduler to momentum analyzer
momentum_queue = queue.Queue()

# Share single NSE API instance between threads to conserve memory and maintain shared rate-limiting
shared_nse_list = OptionsStockList()

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup logic
    print("🚀 Initializing database schema...")
    try:
        Base.metadata.create_all(bind=engine)
        print("✅ Database schema verified/created.")
        
        # Ensure new columns exist in breakout_signals (PostgreSQL/SQLite migration helper)
        try:
            from sqlalchemy import text
            
            columns_to_add = [
                ("ce_coi", "INTEGER DEFAULT 0"),
                ("pe_coi", "INTEGER DEFAULT 0"),
                ("vwap", "DOUBLE PRECISION DEFAULT 0.0"),
                ("vwap_status", "VARCHAR DEFAULT 'Consolidated'")
            ]
            for col_name, col_type in columns_to_add:
                try:
                    with engine.begin() as conn:
                        actual_type = "FLOAT" if "DOUBLE PRECISION" in col_type and "sqlite" in str(engine.url) else col_type
                        conn.execute(text(f"ALTER TABLE breakout_signals ADD COLUMN {col_name} {actual_type};"))
                        print(f"Added column {col_name} to breakout_signals.")
                except Exception as col_err:
                    if "42701" not in str(col_err) and "duplicate column" not in str(col_err).lower():
                        print(f"breakout_signals column migration error for {col_name}: {col_err}")
            
            # Migrate oneway_momentum_signals to add volume
            try:
                with engine.begin() as conn:
                    conn.execute(text("ALTER TABLE oneway_momentum_signals ADD COLUMN volume INTEGER DEFAULT 0;"))
                    print("Added column volume to oneway_momentum_signals.")
            except Exception as vol_err:
                if "42701" not in str(vol_err) and "duplicate column" not in str(vol_err).lower():
                    print(f"oneway_momentum_signals column migration error: {vol_err}")
            
            # Migrate oneway_momentum_signals to add tech_indicator_rank
            try:
                with engine.begin() as conn:
                    conn.execute(text("ALTER TABLE oneway_momentum_signals ADD COLUMN tech_indicator_rank VARCHAR DEFAULT 'N/A';"))
                    print("Added column tech_indicator_rank to oneway_momentum_signals.")
            except Exception as tr_err:
                if "42701" not in str(tr_err) and "duplicate column" not in str(tr_err).lower():
                    print(f"oneway_momentum_signals tech_indicator_rank column migration error: {tr_err}")

            # Migrate oneway_momentum_signals to add tech_score_ratio
            try:
                with engine.begin() as conn:
                    conn.execute(text("ALTER TABLE oneway_momentum_signals ADD COLUMN tech_score_ratio VARCHAR DEFAULT 'N/A';"))
                    print("Added column tech_score_ratio to oneway_momentum_signals.")
            except Exception as ts_err:
                if "42701" not in str(ts_err) and "duplicate column" not in str(ts_err).lower():
                    print(f"oneway_momentum_signals tech_score_ratio column migration error: {ts_err}")
            
            # Migrate oneway_momentum_signals to add morning momentum fields
            morning_cols = [
                ("pre_open_gap_pct", "DOUBLE PRECISION DEFAULT 0.0"),
                ("volume_breakout_ratio", "DOUBLE PRECISION DEFAULT 0.0"),
                ("is_52wk_high", "BOOLEAN DEFAULT FALSE"),
                ("market_breadth_ratio", "DOUBLE PRECISION DEFAULT 0.0"),
                ("is_morning_prediction", "BOOLEAN DEFAULT FALSE")
            ]
            for col_name, col_type in morning_cols:
                try:
                    with engine.begin() as conn:
                        actual_type = "FLOAT" if "DOUBLE PRECISION" in col_type and "sqlite" in str(engine.url) else col_type
                        actual_type = "INTEGER" if "BOOLEAN" in col_type and "sqlite" in str(engine.url) else actual_type
                        conn.execute(text(f"ALTER TABLE oneway_momentum_signals ADD COLUMN {col_name} {actual_type};"))
                        print(f"Added column {col_name} to oneway_momentum_signals.")
                except Exception as e:
                    if "42701" not in str(e) and "duplicate column" not in str(e).lower():
                        print(f"oneway_momentum_signals morning column migration error for {col_name}: {e}")
            
            # Migrate intraday_snapshots to add rsi_5m
            try:
                with engine.begin() as conn:
                    conn.execute(text("ALTER TABLE intraday_snapshots ADD COLUMN rsi_5m FLOAT;"))
                    print("Added column rsi_5m to intraday_snapshots.")
            except Exception as rsi_err:
                if "42701" not in str(rsi_err) and "duplicate column" not in str(rsi_err).lower():
                    print(f"intraday_snapshots column migration error: {rsi_err}")

            # Migrate stock_metadata columns
            daily_cols = [
                ("daily_macd_signal", "FLOAT DEFAULT 0.0"),
                ("daily_macd_hist", "FLOAT DEFAULT 0.0"),
                ("daily_bb_upper", "FLOAT DEFAULT 0.0"),
                ("daily_bb_middle", "FLOAT DEFAULT 0.0"),
                ("daily_bb_lower", "FLOAT DEFAULT 0.0"),
                ("daily_ichimoku_tenkan", "FLOAT DEFAULT 0.0"),
                ("daily_ichimoku_kijun", "FLOAT DEFAULT 0.0"),
                ("daily_supertrend", "FLOAT DEFAULT 0.0"),
                ("daily_supertrend_dir", "INTEGER DEFAULT 1"),
                ("daily_ema_9", "FLOAT DEFAULT 0.0"),
                ("daily_ema_21", "FLOAT DEFAULT 0.0"),
                ("daily_ema_50", "FLOAT DEFAULT 0.0"),
                ("daily_ema_200", "FLOAT DEFAULT 0.0"),
                ("daily_camarilla_r1", "FLOAT DEFAULT 0.0"),
                ("daily_camarilla_r2", "FLOAT DEFAULT 0.0"),
                ("daily_camarilla_r3", "FLOAT DEFAULT 0.0"),
                ("daily_camarilla_r4", "FLOAT DEFAULT 0.0"),
                ("daily_camarilla_s1", "FLOAT DEFAULT 0.0"),
                ("daily_camarilla_s2", "FLOAT DEFAULT 0.0"),
                ("daily_camarilla_s3", "FLOAT DEFAULT 0.0"),
                ("daily_camarilla_s4", "FLOAT DEFAULT 0.0"),
                ("daily_pivot_pp", "FLOAT DEFAULT 0.0"),
                ("daily_pivot_r1", "FLOAT DEFAULT 0.0"),
                ("daily_pivot_r2", "FLOAT DEFAULT 0.0"),
                ("daily_pivot_r3", "FLOAT DEFAULT 0.0"),
                ("daily_pivot_s1", "FLOAT DEFAULT 0.0"),
                ("daily_pivot_s2", "FLOAT DEFAULT 0.0"),
                ("daily_pivot_s3", "FLOAT DEFAULT 0.0")
            ]
            for col_name, col_type in daily_cols:
                try:
                    with engine.begin() as conn:
                        conn.execute(text(f"ALTER TABLE stock_metadata ADD COLUMN {col_name} {col_type};"))
                        print(f"Added column {col_name} to stock_metadata.")
                except Exception as e:
                    if "42701" not in str(e) and "duplicate column" not in str(e).lower():
                        print(f"stock_metadata column migration error for {col_name}: {e}")

            # Migrate intraday_snapshots columns
            intraday_cols = [
                ("ema_9_5m", "FLOAT"),
                ("ema_21_5m", "FLOAT"),
                ("ema_50_5m", "FLOAT"),
                ("ema_200_5m", "FLOAT"),
                ("macd_5m", "FLOAT"),
                ("macd_signal_5m", "FLOAT"),
                ("macd_hist_5m", "FLOAT"),
                ("bb_upper_5m", "FLOAT"),
                ("bb_middle_5m", "FLOAT"),
                ("bb_lower_5m", "FLOAT"),
                ("ichimoku_tenkan_5m", "FLOAT"),
                ("ichimoku_kijun_5m", "FLOAT"),
                ("supertrend_5m", "FLOAT"),
                ("supertrend_dir_5m", "INTEGER"),
                ("vwap_upper_band_5m", "FLOAT"),
                ("vwap_lower_band_5m", "FLOAT"),
                ("stoch_rsi_k_5m", "FLOAT"),
                ("stoch_rsi_d_5m", "FLOAT"),
                ("adx_5m", "FLOAT"),
                ("plus_di_5m", "FLOAT"),
                ("minus_di_5m", "FLOAT"),
                ("rvol_5m", "FLOAT"),
                ("cmf_5m", "FLOAT"),
                ("mfi_5m", "FLOAT"),
                ("bb_width_5m", "FLOAT"),
                ("atr_5m", "FLOAT"),
                ("orb_high_15m", "FLOAT"),
                ("orb_low_15m", "FLOAT"),
                ("pcr_5m", "FLOAT")
            ]
            for col_name, col_type in intraday_cols:
                try:
                    with engine.begin() as conn:
                        conn.execute(text(f"ALTER TABLE intraday_snapshots ADD COLUMN {col_name} {col_type};"))
                        print(f"Added column {col_name} to intraday_snapshots.")
                except Exception as e:
                    if "42701" not in str(e) and "duplicate column" not in str(e).lower():
                        print(f"intraday_snapshots column migration error for {col_name}: {e}")
        except Exception as mig_err:
            print(f"Error running column migration: {mig_err}")
        
        # Auto-import today's data at startup if files exist
        try:
            from import_today_data import import_real_data
            today_str = datetime.now().strftime("%Y-%m-%d")
            print(f"🚀 Auto-importing data for today ({today_str}) at startup...")
            import_real_data(today_str)
        except Exception as import_err:
            print(f"⚠️ Error during auto-import at startup: {import_err}")
            
    except Exception as e:
        print(f"❌ Warning: Could not create tables at startup (database might be offline): {e}")

    # Set up threads
    base_folder = os.getenv("BASE_FOLDER", "C:\\Users\\jp\\Desktop\\MomentumStocksFiner")
    os.makedirs(base_folder, exist_ok=True)
    
    # Get current event loop to pass to Momentum Worker for WebSocket broadcasting
    loop = asyncio.get_running_loop()
    
    print("🚀 Starting Momentum Worker Thread...")
    worker_thread = threading.Thread(
        target=momentum_worker_loop,
        args=(momentum_queue, base_folder, shared_nse_list, loop),
        daemon=True
    )
    worker_thread.start()
    
    print("🚀 Starting NSE Scheduler Loop Thread...")
    scheduler_thread = threading.Thread(
        target=run_main_scheduler_loop,
        args=(momentum_queue, base_folder, shared_nse_list),
        daemon=True
    )
    scheduler_thread.start()

    print("🚀 Starting Periodic Index Snapshot Thread...")
    indices_thread = threading.Thread(
        target=run_periodic_indices_loop,
        args=(shared_nse_list,),
        daemon=True
    )
    indices_thread.start()

    print("🚀 Starting Spurts Analyzer Thread...")
    spurts_thread = threading.Thread(
        target=run_spurts_analyzer_loop,
        args=(shared_nse_list, base_folder, loop),
        daemon=True
    )
    spurts_thread.start()

    print("🚀 Starting Spurts Scoring Worker Thread...")
    spurts_worker_thread = threading.Thread(
        target=spurts_scoring_worker_loop,
        args=(spurts_queue, shared_nse_list, loop),
        daemon=True
    )
    spurts_worker_thread.start()
    
    yield
    # Shutdown logic
    print("🛑 Shutting down FastAPI application...")

app = FastAPI(
    title="Momentum Stock Finder API",
    description="Real-time stock momentum and options analysis tool with push notifications.",
    version="1.0.0",
    lifespan=lifespan
)

# CORS configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Enable CORS for Vite frontend
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- REST ENDPOINTS ---

@app.get("/")
def read_root():
    return {"status": "running", "message": "Momentum Stock Finder API is online"}

@app.get("/api/v1/market-status")
def get_market_status():
    """Returns the live market open/close status and next trading session start time"""
    status = getattr(shared_nse_list, "market_status", {"is_open": True, "next_trading_time": None})
    now = datetime.now()
    
    # Expose a direct fallback in case market status hasn't initialized or in transition
    if status.get("is_open") and not shared_nse_list.is_market_hours():
        from OptionChainAnalysis import get_next_trading_time
        next_time = get_next_trading_time(now, getattr(shared_nse_list, "holidays", []))
        status = {
            "is_open": False,
            "next_trading_time": next_time.strftime("%d-%b-%Y %H:%M:%S")
        }
        shared_nse_list.market_status = status
        
    return {
        **status,
        "server_time": now.strftime("%Y-%m-%d %H:%M:%S")
    }

@app.get("/api/v1/indices")
def get_indices():
    """Returns cached sectoral indices performance data"""
    return getattr(shared_nse_list, "latest_index_data", {})

@app.get("/api/v1/stocks")
def get_stocks(db: Session = Depends(get_db)):
    """Fetch all monitored stocks and their metadata, including latest price and change"""
    stocks = db.query(StockMetadata).order_by(StockMetadata.symbol).all()
    result = []
    for s in stocks:
        latest_snap = db.query(IntradaySnapshot).filter(
            IntradaySnapshot.symbol == s.symbol
        ).order_by(IntradaySnapshot.id.desc()).first()
        
        result.append({
            "symbol": s.symbol,
            "sector": s.sector,
            "industry": s.industry,
            "daily_support": s.daily_support,
            "daily_resistance": s.daily_resistance,
            "daily_atr": s.daily_atr,
            "daily_rsi": s.daily_rsi,
            "daily_adx": s.daily_adx,
            "daily_macd": s.daily_macd,
            "daily_macd_signal": s.daily_macd_signal,
            "daily_macd_hist": s.daily_macd_hist,
            "daily_bb_upper": s.daily_bb_upper,
            "daily_bb_middle": s.daily_bb_middle,
            "daily_bb_lower": s.daily_bb_lower,
            "daily_ichimoku_tenkan": s.daily_ichimoku_tenkan,
            "daily_ichimoku_kijun": s.daily_ichimoku_kijun,
            "daily_supertrend": s.daily_supertrend,
            "daily_supertrend_dir": s.daily_supertrend_dir,
            "daily_ema_9": s.daily_ema_9,
            "daily_ema_21": s.daily_ema_21,
            "daily_ema_50": s.daily_ema_50,
            "daily_ema_200": s.daily_ema_200,
            "daily_camarilla_r1": s.daily_camarilla_r1,
            "daily_camarilla_r2": s.daily_camarilla_r2,
            "daily_camarilla_r3": s.daily_camarilla_r3,
            "daily_camarilla_r4": s.daily_camarilla_r4,
            "daily_camarilla_s1": s.daily_camarilla_s1,
            "daily_camarilla_s2": s.daily_camarilla_s2,
            "daily_camarilla_s3": s.daily_camarilla_s3,
            "daily_camarilla_s4": s.daily_camarilla_s4,
            "daily_pivot_pp": s.daily_pivot_pp,
            "daily_pivot_r1": s.daily_pivot_r1,
            "daily_pivot_r2": s.daily_pivot_r2,
            "daily_pivot_r3": s.daily_pivot_r3,
            "daily_pivot_s1": s.daily_pivot_s1,
            "daily_pivot_s2": s.daily_pivot_s2,
            "daily_pivot_s3": s.daily_pivot_s3,
            "last_updated": s.last_updated,
            "price": latest_snap.price if latest_snap else 0.0,
            "change": latest_snap.change if latest_snap else 0.0,
            "p_change": latest_snap.p_change if latest_snap else 0.0
        })
    return result

@app.get("/api/v1/breakouts")
def get_breakouts(symbol: str = None, date: str = None, limit: int = 100, db: Session = Depends(get_db)):
    """Fetch breakout signals with optional date and symbol filtering"""
    query = db.query(BreakoutSignal)
    if symbol:
        query = query.filter(BreakoutSignal.symbol == symbol.upper().strip())
    if date:
        try:
            parsed_date = datetime.strptime(date, "%Y-%m-%d")
            day_format = parsed_date.strftime("%d-%b-%Y")
            query = query.filter(BreakoutSignal.timestamp.like(f"{day_format}%"))
        except Exception:
            query = query.filter(BreakoutSignal.timestamp.like(f"{date}%"))
            
    if date:
        signals = query.order_by(BreakoutSignal.id.desc()).all()
    else:
        signals = query.order_by(BreakoutSignal.id.desc()).limit(limit).all()
        
    return [
        {
            "id": s.id,
            "symbol": s.symbol,
            "timestamp": s.timestamp,
            "strategy": s.strategy,
            "signal_type": s.signal_type,
            "score": s.score,
            "price": s.price,
            "suggested_sl": s.suggested_sl,
            "suggested_target": s.suggested_target,
            "reasons": s.reasons,
            "future_discount_pct": s.future_discount_pct,
            "trading_premium_pct": s.trading_premium_pct,
            "ce_coi": s.ce_coi,
            "pe_coi": s.pe_coi,
            "vwap": s.vwap,
            "vwap_status": s.vwap_status
        }
        for s in signals
    ]

@app.get("/api/v1/breakouts/dates")
def get_breakout_dates(db: Session = Depends(get_db)):
    """Returns a list of distinct dates that have breakout signals, sorted descending"""
    timestamps = db.query(BreakoutSignal.timestamp).distinct().all()
    dates = set()
    for (ts,) in timestamps:
        if ts and len(ts) >= 11:
            date_part = ts[:11] # e.g. "05-Jun-2026"
            try:
                dt = datetime.strptime(date_part, "%d-%b-%Y")
                dates.add(dt.strftime("%Y-%m-%d"))
            except Exception:
                pass
    return sorted(list(dates), reverse=True)

@app.get("/api/v1/indices/history")
def get_indices_history(index_name: str = None, date: str = None, limit: int = 500, db: Session = Depends(get_db)):
    """Fetch historical index snapshots with optional index name and date filtering"""
    query = db.query(IndexSnapshot)
    if index_name:
        query = query.filter(IndexSnapshot.index_name == index_name.upper().strip())
    if date:
        try:
            parsed_date = datetime.strptime(date, "%Y-%m-%d")
            day_format = parsed_date.strftime("%d-%b-%Y")
            query = query.filter(IndexSnapshot.timestamp.like(f"{day_format}%"))
        except Exception:
            query = query.filter(IndexSnapshot.timestamp.like(f"{date}%"))
            
    snapshots = query.order_by(IndexSnapshot.id.desc()).limit(limit).all()
    # Reverse to return chronological order
    snapshots.reverse()
    return [
        {
            "id": s.id,
            "index_name": s.index_name,
            "timestamp": s.timestamp,
            "last_price": s.last_price,
            "percent_change": s.percent_change,
            "open": s.open,
            "high": s.high,
            "low": s.low,
            "prev_close": s.prev_close
        }
        for s in snapshots
    ]

@app.get("/api/v1/stocks/{symbol}/history")
def get_stock_history(symbol: str, limit: int = 500, db: Session = Depends(get_db)):
    """Fetch recent intraday snapshots for a specific stock"""
    snapshots = db.query(IntradaySnapshot).filter(
        IntradaySnapshot.symbol == symbol.upper().strip()
    ).order_by(IntradaySnapshot.id.desc()).limit(limit).all()
    
    # Reverse to return chronological order
    snapshots.reverse()
    return [
        {
            "id": snap.id,
            "symbol": snap.symbol,
            "timestamp": snap.timestamp,
            "price": snap.price,
            "volume": snap.volume,
            "vwap": snap.vwap,
            "future_price": snap.future_price,
            "ce_coi": snap.ce_coi,
            "pe_coi": snap.pe_coi,
            "max_ce_strike": snap.max_ce_strike,
            "max_pe_strike": snap.max_pe_strike,
            
            # Extended Quote & Trade fields
            "open": snap.open,
            "high": snap.high,
            "low": snap.low,
            "prev_close": snap.prev_close,
            "change": snap.change,
            "p_change": snap.p_change,
            "fifty_two_week_high": snap.fifty_two_week_high,
            "fifty_two_week_low": snap.fifty_two_week_low,
            "total_buy_qty": snap.total_buy_qty,
            "total_sell_qty": snap.total_sell_qty,
            "delivery_qty": snap.delivery_qty,
            "delivery_pct": snap.delivery_pct,
            "rsi_5m": snap.rsi_5m,
            
            # Planned 5m Technical Indicators
            "ema_9_5m": snap.ema_9_5m,
            "ema_21_5m": snap.ema_21_5m,
            "ema_50_5m": snap.ema_50_5m,
            "ema_200_5m": snap.ema_200_5m,
            "macd_5m": snap.macd_5m,
            "macd_signal_5m": snap.macd_signal_5m,
            "macd_hist_5m": snap.macd_hist_5m,
            "bb_upper_5m": snap.bb_upper_5m,
            "bb_middle_5m": snap.bb_middle_5m,
            "bb_lower_5m": snap.bb_lower_5m,
            "ichimoku_tenkan_5m": snap.ichimoku_tenkan_5m,
            "ichimoku_kijun_5m": snap.ichimoku_kijun_5m,
            "supertrend_5m": snap.supertrend_5m,
            "supertrend_dir_5m": snap.supertrend_dir_5m,
            "vwap_upper_band_5m": snap.vwap_upper_band_5m,
            "vwap_lower_band_5m": snap.vwap_lower_band_5m,
            "stoch_rsi_k_5m": snap.stoch_rsi_k_5m,
            "stoch_rsi_d_5m": snap.stoch_rsi_d_5m,
            
            # Advanced 5m Technical Indicators
            "adx_5m": snap.adx_5m,
            "plus_di_5m": snap.plus_di_5m,
            "minus_di_5m": snap.minus_di_5m,
            "rvol_5m": snap.rvol_5m,
            "cmf_5m": snap.cmf_5m,
            "mfi_5m": snap.mfi_5m,
            "bb_width_5m": snap.bb_width_5m,
            "atr_5m": snap.atr_5m,
            "orb_high_15m": snap.orb_high_15m,
            "orb_low_15m": snap.orb_low_15m,
            "pcr_5m": snap.pcr_5m
        }
        for snap in snapshots
    ]

# --- WEBSOCKET ENDPOINT ---

@app.websocket("/ws/alerts")
async def websocket_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        # Keep connection open and await any client messages (or ping-pong)
        while True:
            # We can read data sent by client if needed, or simply wait
            data = await websocket.receive_text()
            # Respond to client messages if they ping
            if data == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        manager.disconnect(websocket)
    except Exception as e:
        print(f"⚠️ WebSocket connection error: {e}")
        manager.disconnect(websocket)

# --- ONE-WAY MOMENTUM ENDPOINTS ---

def calculate_oneway_metrics(db: Session, symbol: str, date_str: str, current_ts: str):
    # Fetch snapshots for this symbol on this date up to current_ts
    snaps = db.query(IntradaySnapshot).filter(
        IntradaySnapshot.symbol == symbol,
        IntradaySnapshot.timestamp.like(f"{date_str}%"),
        IntradaySnapshot.timestamp <= current_ts
    ).order_by(IntradaySnapshot.timestamp.asc()).all()
    
    if len(snaps) < 4:
        return False, 0.0, 0.0, 0.0
        
    prices = [s.price for s in snaps if s.price is not None]
    if len(prices) < 4:
        return False, 0.0, 0.0, 0.0
        
    vwaps = [s.vwap if (s.vwap and s.vwap > 0) else s.price for s in snaps]
    opens = [s.open if (s.open and s.open > 0) else prices[0] for s in snaps]
    
    start_p = opens[0]
    end_p = prices[-1]
    
    pct_change = (end_p - start_p) / start_p * 100
    direction = "BULLISH" if pct_change > 0 else "BEARISH"
    
    # 1. Price-Time Correlation (R)
    n = len(prices)
    x = list(range(n))
    y = prices
    
    mean_x = sum(x) / n
    mean_y = sum(y) / n
    num = sum((x[i] - mean_x) * (y[i] - mean_y) for i in range(n))
    den_x = sum((x[i] - mean_x) ** 2 for i in range(n))
    den_y = sum((y[i] - mean_y) ** 2 for i in range(n))
    
    if den_x > 0 and den_y > 0:
        corr = num / ((den_x * den_y) ** 0.5)
    else:
        corr = 0.0
        
    # 2. VWAP Adherence
    if direction == "BULLISH":
        vwap_adh = sum(1 for i in range(n) if prices[i] > vwaps[i]) / n
    else:
        vwap_adh = sum(1 for i in range(n) if prices[i] < vwaps[i]) / n
        
    # 3. Maximum Drawdown/Runup
    max_drawdown = 0.0
    if direction == "BULLISH":
        running_high = prices[0]
        for p in prices:
            if p > running_high:
                running_high = p
            dd = (running_high - p) / running_high * 100
            if dd > max_drawdown:
                max_drawdown = dd
    else:
        running_low = prices[0]
        for p in prices:
            if p < running_low:
                running_low = p
            ru = (p - running_low) / running_low * 100
            if ru > max_drawdown:
                max_drawdown = ru
                
    is_oneway = abs(corr) >= 0.80 and vwap_adh >= 0.80 and max_drawdown <= 2.0
    return is_oneway, corr, vwap_adh, max_drawdown

@app.get("/api/v1/momentum/signals")
def get_momentum_signals(date: str = None, limit: int = 100, db: Session = Depends(get_db)):
    """Fetch computed one-way momentum signals with optional date filtering"""
    query = db.query(OneWayMomentumSignal)
    if date:
        try:
            parsed_date = datetime.strptime(date, "%Y-%m-%d")
            day_format = parsed_date.strftime("%d-%b-%Y")
            query = query.filter(OneWayMomentumSignal.timestamp.like(f"{day_format}%"))
        except Exception:
            query = query.filter(OneWayMomentumSignal.timestamp.like(f"{date}%"))
            
    if date:
        signals = query.order_by(OneWayMomentumSignal.id.desc()).all()
    else:
        signals = query.order_by(OneWayMomentumSignal.id.desc()).limit(limit).all()
        
    # Apply dual-condition pre-open gap filter: max(1.0%, 0.30 * ATR%)
    metadata_list = db.query(StockMetadata).all()
    meta_map = {m.symbol.upper().strip(): m for m in metadata_list}
    
    filtered_signals = []
    for s in signals:
        symbol = s.symbol.upper().strip()
        gap = s.pre_open_gap_pct or 0.0
        
        gap_limit = 1.0
        meta = meta_map.get(symbol)
        if meta and meta.daily_atr > 0:
            # Estimate prev close using price and gap to get accurate ATR%
            prev_close = s.price / (1.0 + gap / 100.0) if s.price > 0 else 1.0
            atr_pct = (meta.daily_atr / prev_close) * 100 if prev_close > 0 else 0.0
            gap_limit = 0.50 * atr_pct
            
        if abs(gap) < gap_limit:
            filtered_signals.append(s)
        
    results = []
    for s in filtered_signals:
        sig_date = s.timestamp[:11] # e.g. "24-Jun-2026"
        is_oneway, corr, vwap_adh, max_dd = calculate_oneway_metrics(db, s.symbol, sig_date, s.timestamp)
        
        results.append({
            "id": s.id,
            "symbol": s.symbol,
            "timestamp": s.timestamp,
            "score": s.score,
            "price": s.price,
            "vwap": s.vwap,
            "vwap_status": s.vwap_status,
            "oi_spurt_pct": s.oi_spurt_pct,
            "turnover": s.turnover,
            "volume": s.volume,
            "direction": s.direction,
            "reasons": s.reasons,
            "tech_indicator_rank": s.tech_indicator_rank,
            "tech_score_ratio": s.tech_score_ratio,
            "pre_open_gap_pct": s.pre_open_gap_pct,
            "volume_breakout_ratio": s.volume_breakout_ratio,
            "is_52wk_high": s.is_52wk_high,
            "market_breadth_ratio": s.market_breadth_ratio,
            "is_morning_prediction": s.is_morning_prediction,
            "is_oneway_trend": is_oneway,
            "oneway_correlation": round(corr, 3),
            "oneway_vwap_adherence": round(vwap_adh, 3),
            "oneway_max_drawdown": round(max_dd, 3)
        })
        
    return results

@app.get("/api/v1/momentum/dates")
def get_momentum_dates(db: Session = Depends(get_db)):
    """Returns a list of distinct dates that have momentum signals, sorted descending"""
    timestamps = db.query(OneWayMomentumSignal.timestamp).distinct().all()
    dates = set()
    for (ts,) in timestamps:
        if ts and len(ts) >= 11:
            date_part = ts[:11] # e.g. "05-Jun-2026"
            try:
                dt = datetime.strptime(date_part, "%d-%b-%Y")
                dates.add(dt.strftime("%Y-%m-%d"))
            except Exception:
                pass
    return sorted(list(dates), reverse=True)

@app.get("/api/v1/momentum/spurts")
def get_latest_spurts(limit: int = 100, db: Session = Depends(get_db)):
    """Returns the latest underlying spurts snapshot to display raw market analysis stats"""
    latest_snap = db.query(MarketOISpurtSnapshot.timestamp).order_by(MarketOISpurtSnapshot.id.desc()).first()
    if not latest_snap:
        return []
    
    timestamp = latest_snap[0]
    spurts = db.query(MarketOISpurtSnapshot).filter(
        MarketOISpurtSnapshot.timestamp == timestamp
    ).order_by(MarketOISpurtSnapshot.total_value.desc()).limit(limit).all()
    
    return [
        {
            "id": s.id,
            "timestamp": s.timestamp,
            "symbol": s.symbol,
            "latest_oi": s.latest_oi,
            "prev_oi": s.prev_oi,
            "change_in_oi": s.change_in_oi,
            "pct_change_in_oi": s.pct_change_in_oi,
            "volume": s.volume,
            "fut_value": s.fut_value,
            "opt_value": s.opt_value,
            "prem_value": s.prem_value,
            "total_value": s.total_value,
            "underlying_value": s.underlying_value
        }
        for s in spurts
    ]

# Helper to get previous trading dates from database
def get_previous_trading_dates(db: Session, date_str: str):
    timestamps = db.query(OneWayMomentumSignal.timestamp).distinct().all()
    dates_set = set()
    for (ts,) in timestamps:
        if ts and len(ts) >= 11:
            date_part = ts[:11] # e.g. "24-Jun-2026"
            try:
                dt = datetime.strptime(date_part, "%d-%b-%Y")
                dates_set.add(dt.strftime("%Y-%m-%d"))
            except Exception:
                pass
    sorted_dates = sorted(list(dates_set), reverse=True)
    
    if date_str not in sorted_dates:
        sorted_dates = [date_str] + [d for d in sorted_dates if d < date_str]
        
    try:
        idx = sorted_dates.index(date_str)
        day_minus_1 = sorted_dates[idx+1] if idx + 1 < len(sorted_dates) else None
        day_minus_2 = sorted_dates[idx+2] if idx + 2 < len(sorted_dates) else None
        return day_minus_1, day_minus_2
    except ValueError:
        return None, None

def safe_float(val, default=0.0):
    try:
        if val is None or str(val).strip() == "":
            return default
        return float(str(val).replace(",", "").strip())
    except:
        return default



if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=False)

