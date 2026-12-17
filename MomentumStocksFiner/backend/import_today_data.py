import os
import sys
import json
import csv
import re
from datetime import datetime

# Adjust path to import from current directory
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from database import get_db_session, engine, Base
import models
from models import StockMetadata, IntradaySnapshot, BreakoutSignal

def safe_float(val, default=0.0):
    try:
        if val is None or str(val).strip() == "":
            return default
        return float(str(val).replace(",", "").strip())
    except (ValueError, TypeError):
        return default

def safe_int(val, default=0):
    try:
        if val is None or str(val).strip() == "":
            return default
        return int(float(str(val).replace(",", "").strip()))
    except (ValueError, TypeError):
        return default

def import_real_data(target_date=None):
    base_folder = "C:\\Users\\jp\\Desktop\\MomentumStocksFiner"
    
    if not target_date:
        if len(sys.argv) > 1:
            target_date = sys.argv[1].strip()
        else:
            target_date = datetime.now().strftime("%Y-%m-%d")
            
    print(f"[IMPORTER] Target import date set to: {target_date}")
    date_path = os.path.join(base_folder, target_date)
    
    if not os.path.exists(date_path):
        print(f"[IMPORTER] Error: Target date folder {date_path} does not exist.")
        return
        
    print(f"[IMPORTER] Initializing database schema...")
    Base.metadata.create_all(bind=engine)
    
    db = get_db_session()
    
    try:
        parsed_date = datetime.strptime(target_date, "%Y-%m-%d")
        day_format = parsed_date.strftime("%d-%b-%Y")
        
        # Clear existing tables first for ONLY the target date to avoid duplicates
        print(f"[IMPORTER] Clearing existing signals and snapshots for {day_format} in database...")
        db.query(BreakoutSignal).filter(BreakoutSignal.timestamp.like(f"{day_format}%")).delete(synchronize_session=False)
        db.query(IntradaySnapshot).filter(IntradaySnapshot.timestamp.like(f"{day_format}%")).delete(synchronize_session=False)
        db.commit()
        
        # 1. Load sector map
        sector_map_path = os.path.join(base_folder, "backend", "symbol_sector_map.json")
        if not os.path.exists(sector_map_path):
            sector_map_path = os.path.join(base_folder, "symbol_sector_map.json")
            
        symbol_sector_map = {}
        if os.path.exists(sector_map_path):
            print(f"[IMPORTER] Loading sector maps from {sector_map_path}...")
            with open(sector_map_path, "r", encoding="utf-8") as f:
                symbol_sector_map = json.load(f)
                
        # 2. Load and seed sr.json -> StockMetadata
        sr_json_path = os.path.join(date_path, "sr.json")
        if os.path.exists(sr_json_path):
            print(f"[IMPORTER] Loading Support/Resistance calibrations from {sr_json_path}...")
            with open(sr_json_path, "r", encoding="utf-8") as f:
                sr_data = json.load(f)
                
            print(f"[IMPORTER] Seeding/Updating {len(sr_data)} stock profiles...")
            for symbol, details in sr_data.items():
                symbol_upper = symbol.upper().strip()
                sector = symbol_sector_map.get(symbol_upper, "Unknown")
                
                # Check if stock exists, if so update it, otherwise create
                meta = db.query(StockMetadata).filter_by(symbol=symbol_upper).first()
                if not meta:
                    meta = StockMetadata(
                        symbol=symbol_upper,
                        sector=sector,
                        industry=sector,
                        daily_support=safe_float(details.get("support")),
                        daily_resistance=safe_float(details.get("resistance")),
                        daily_atr=safe_float(details.get("ATR_14")),
                        daily_rsi=safe_float(details.get("RSI_14"), 50.0),
                        daily_adx=safe_float(details.get("ADX_14")),
                        daily_macd=safe_float(details.get("MACD"))
                    )
                    db.add(meta)
                else:
                    meta.sector = sector
                    meta.industry = sector
                    meta.daily_support = safe_float(details.get("support"))
                    meta.daily_resistance = safe_float(details.get("resistance"))
                    meta.daily_atr = safe_float(details.get("ATR_14"))
                    meta.daily_rsi = safe_float(details.get("RSI_14"), 50.0)
                    meta.daily_adx = safe_float(details.get("ADX_14"))
                    meta.daily_macd = safe_float(details.get("MACD"))
            db.commit()
            print("[IMPORTER] StockMetadata loaded/updated.")
        else:
            print(f"[IMPORTER] Warning: sr.json not found at {sr_json_path}")
            
        # 3. Load all JSON snapshots from jsons/ folder -> IntradaySnapshot
        jsons_dir = os.path.join(date_path, "jsons")
        if os.path.exists(jsons_dir):
            json_files = [f for f in os.listdir(jsons_dir) if f.endswith(".json")]
            print(f"[IMPORTER] Processing {len(json_files)} stock JSON snapshot files...")
            
            snapshot_count = 0
            for idx, jfile in enumerate(json_files):
                symbol = jfile.replace(".json", "").upper().strip()
                if "NIFTY" in symbol:
                    continue
                file_path = os.path.join(jsons_dir, jfile)
                
                # Check if stock exists in metadata
                meta_exists = db.query(StockMetadata).filter_by(symbol=symbol).first()
                if not meta_exists:
                    # Create dummy metadata if it was missing in sr.json
                    meta = StockMetadata(symbol=symbol, sector="Unknown", industry="Unknown")
                    db.add(meta)
                    db.commit()
                
                try:
                    with open(file_path, "r", encoding="utf-8") as f:
                        snapshots_list = json.load(f)
                        
                    if not isinstance(snapshots_list, list):
                        snapshots_list = [snapshots_list]
                        
                    for snap in snapshots_list:
                        ts = snap.get("records", {}).get("timestamp", "")
                        if not ts:
                            continue
                            
                        # Calculate Option metrics (CE/PE COI, strikes)
                        records_data = snap.get("filtered", {}).get("data")
                        if not records_data:
                            records_data = snap.get("records", {}).get("data", [])
                            
                        total_ce_coi = 0
                        total_pe_coi = 0
                        max_ce_oi = 0
                        max_ce_strike = 0.0
                        max_pe_oi = 0
                        max_pe_strike = 0.0
                        
                        for row in records_data:
                            ce = row.get("CE") or {}
                            pe = row.get("PE") or {}
                            strike = safe_float(row.get("strikePrice", 0))
                            
                            total_ce_coi += ce.get("changeinOpenInterest", 0)
                            total_pe_coi += pe.get("changeinOpenInterest", 0)
                            
                            ce_oi = ce.get("openInterest", 0)
                            pe_oi = pe.get("openInterest", 0)
                            
                            if ce_oi > max_ce_oi:
                                max_ce_oi = ce_oi
                                max_ce_strike = strike
                            if pe_oi > max_pe_oi:
                                max_pe_oi = pe_oi
                                max_pe_strike = strike
                                
                        info = snap.get("Stock_info", {})
                        price = safe_float(info.get("lastPrice"))
                        if price == 0.0:
                            price = safe_float(snap.get("records", {}).get("underlyingValue"))
                            
                        fut_price = safe_float(snap.get("future_data", {}).get("lastPrice", 0))
                        
                        # Extract trade book and delivery data
                        t_info = snap.get("trade_info", {})
                        market_dept = t_info.get("marketDeptOrderBook", {})
                        sec_dp = t_info.get("securityWiseDP", {})
                        
                        total_buy = safe_float(market_dept.get("totalBuyQuantity"))
                        total_sell = safe_float(market_dept.get("totalSellQuantity"))
                        delivery_qty = safe_float(sec_dp.get("quantityTraded"))
                        delivery_pct = safe_float(sec_dp.get("deliveryToTradedQuantity"))
                        
                        # Extract high/low with robust fallback
                        day_high = safe_float(info.get("dayHigh") or info.get("high") or info.get("intraDayHighLow", {}).get("max"))
                        day_low = safe_float(info.get("dayLow") or info.get("low") or info.get("intraDayHighLow", {}).get("min"))
                        week_high = safe_float(info.get("weekHighLow", {}).get("max"))
                        week_low = safe_float(info.get("weekHighLow", {}).get("min"))
                        
                        trade_info_inner = market_dept.get("tradeInfo", {}) if market_dept else {}
                        volume_val = safe_float(info.get("volume") or info.get("totalTradedVolume") or trade_info_inner.get("totalTradedVolume"))
                        
                        db_snap = IntradaySnapshot(
                            symbol=symbol,
                            timestamp=ts,
                            price=price,
                            volume=volume_val,
                            vwap=safe_float(info.get("vwap", price)),
                            future_price=fut_price,
                            ce_coi=total_ce_coi,
                            pe_coi=total_pe_coi,
                            max_ce_strike=max_ce_strike,
                            max_pe_strike=max_pe_strike,
                            
                            # Extended Quote fields
                            open=safe_float(info.get("open")),
                            high=day_high,
                            low=day_low,
                            prev_close=safe_float(info.get("previousClose") or info.get("prevClose")),
                            change=safe_float(info.get("change")),
                            p_change=safe_float(info.get("pChange")),
                            fifty_two_week_high=week_high,
                            fifty_two_week_low=week_low,
                            
                            # Order Book & Delivery fields
                            total_buy_qty=total_buy,
                            total_sell_qty=total_sell,
                            delivery_qty=delivery_qty,
                            delivery_pct=delivery_pct
                        )
                        db.add(db_snap)
                        snapshot_count += 1
                        
                except Exception as snap_err:
                    print(f"[IMPORTER] Error loading file {jfile}: {snap_err}")
                
                if (idx + 1) % 50 == 0:
                    print(f"[IMPORTER] Imported snapshots for {idx + 1} / {len(json_files)} symbols...")
                    db.commit()
            
            db.commit()
            print(f"[IMPORTER] Successfully imported {snapshot_count} intraday price snapshots.")
        else:
            print(f"[IMPORTER] Warning: jsons directory not found at {jsons_dir}")
            
        # 4. Load breakout signals from momentum_stocks.csv -> BreakoutSignal
        csv_path = os.path.join(date_path, "momentum_stocks.csv")
        if os.path.exists(csv_path):
            print(f"[IMPORTER] Loading breakout signals from {csv_path}...")
            
            signal_count = 0
            with open(csv_path, "r", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    symbol = row.get("Symbol", "").upper().strip()
                    timestamp = row.get("Timestamp", "")
                    
                    if not symbol or not timestamp or "NIFTY" in symbol:
                        continue
                        
                    # Check if stock exists in metadata
                    meta_exists = db.query(StockMetadata).filter_by(symbol=symbol).first()
                    if not meta_exists:
                        meta = StockMetadata(symbol=symbol, sector="Unknown", industry="Unknown")
                        db.add(meta)
                        db.commit()
                        
                    # Find which strategy was newly triggered in this row at this timestamp
                    strategies = [
                        ("S1", "Structural S/R Time", "Structural S/R Type"),
                        ("S2", "PDH/PDL Time", "PDH/PDL Type"),
                        ("S3", "15-Min ORB Time", "15-Min ORB Type"),
                        ("S3", "Last 15-Min Conf Time", "Last 15-Min Conf Type"), # support both headers
                        ("S4", "Option OI Wall Time", "Option OI Wall Type")
                    ]
                    
                    for strat_code, time_col, type_col in strategies:
                        trigger_time = row.get(time_col)
                        trigger_type_raw = row.get(type_col)
                        
                        if trigger_time == timestamp and trigger_type_raw:
                            # Clean breakout type from parentheses, e.g. "BREAKOUT (3)" -> "BREAKOUT"
                            clean_type = trigger_type_raw.split(" ")[0].strip()
                            
                            # Check if already added
                            exists = db.query(BreakoutSignal).filter_by(
                                symbol=symbol,
                                timestamp=timestamp,
                                strategy=strat_code,
                                signal_type=clean_type
                            ).first()
                            
                            if not exists:
                                signal = BreakoutSignal(
                                    symbol=symbol,
                                    timestamp=timestamp,
                                    strategy=strat_code,
                                    signal_type=clean_type,
                                    score=safe_int(row.get("Score")),
                                    price=safe_float(row.get("Latest_Price")),
                                    suggested_sl=safe_float(row.get("Suggested_SL")),
                                    suggested_target=safe_float(row.get("Suggested_Target")),
                                    reasons=row.get("Reason"),
                                    future_discount_pct=safe_float(row.get("Future_Discount_%")),
                                    trading_premium_pct=safe_float(row.get("Trading_Premium_%")),
                                    ce_coi=safe_int(row.get("Call_OI_Change", 0)),
                                    pe_coi=safe_int(row.get("Put_OI_Change", 0)),
                                    vwap=safe_float(row.get("5m_VWAP", 0.0)),
                                    vwap_status=row.get("VWAP_Status", "Consolidated")
                                )
                                db.add(signal)
                                signal_count += 1
            
            db.commit()
            print(f"[IMPORTER] Successfully imported {signal_count} breakout signal triggers.")
        else:
            print(f"[IMPORTER] Warning: momentum_stocks.csv not found at {csv_path}")
            
        print("[IMPORTER] Today's real data dump completed successfully.")
        
    except Exception as e:
        db.rollback()
        print(f"[IMPORTER] Critical error during data dump: {e}")
    finally:
        db.close()

if __name__ == "__main__":
    import_real_data()
