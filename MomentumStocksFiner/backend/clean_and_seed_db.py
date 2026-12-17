import os
import sys
import json

# Adjust path to import database/models
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from database import get_db_session, engine, Base
from models import StockMetadata, IntradaySnapshot, BreakoutSignal

def clean_and_seed():
    print("[CLEANER] Initializing database schema...")
    Base.metadata.create_all(bind=engine)
    
    db = get_db_session()
    try:
        print("[CLEANER] Cleaning existing tables...")
        db.query(BreakoutSignal).delete()
        db.query(IntradaySnapshot).delete()
        db.query(StockMetadata).delete()
        db.commit()
        print("[CLEANER] Tables cleaned successfully.")
        
        # Seed StockMetadata from sr.json if available
        base_folder = "C:\\Users\\jp\\Desktop\\MomentumStocksFiner"
        target_date = "2026-06-04"
        sr_path = os.path.join(base_folder, target_date, "sr.json")
        sector_map_path = os.path.join(base_folder, "backend", "symbol_sector_map.json")
        
        symbol_sector_map = {}
        if os.path.exists(sector_map_path):
            with open(sector_map_path, "r", encoding="utf-8") as f:
                symbol_sector_map = json.load(f)
                
        if os.path.exists(sr_path):
            print(f"[CLEANER] Seeding StockMetadata from {sr_path}...")
            with open(sr_path, "r", encoding="utf-8") as f:
                sr_data = json.load(f)
                
            for symbol, details in sr_data.items():
                sector = symbol_sector_map.get(symbol.upper().strip(), "Unknown")
                meta = StockMetadata(
                    symbol=symbol,
                    sector=sector,
                    industry=sector,
                    daily_support=float(details.get("support", 0.0)),
                    daily_resistance=float(details.get("resistance", 0.0)),
                    daily_atr=float(details.get("ATR_14", 0.0)),
                    daily_rsi=float(details.get("RSI_14", 50.0)),
                    daily_adx=float(details.get("ADX_14", 0.0)),
                    daily_macd=float(details.get("MACD", 0.0))
                )
                db.add(meta)
            db.commit()
            print(f"[CLEANER] Successfully seeded {len(sr_data)} StockMetadata entries.")
        else:
            print(f"[CLEANER] Warning: sr.json not found at {sr_path}. StockMetadata is empty.")
    except Exception as e:
        db.rollback()
        print(f"[CLEANER] Error: {e}")
    finally:
        db.close()

if __name__ == "__main__":
    clean_and_seed()
