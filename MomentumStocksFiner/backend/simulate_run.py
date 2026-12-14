import os
import sys
from datetime import datetime, timedelta
import random

# Adjust path to import from current directory
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from database import get_db_session, engine, Base
import models
from models import StockMetadata, IntradaySnapshot, BreakoutSignal, IndexSnapshot

def seed_simulation_data():
    print("[SIMULATOR] Initializing database...")
    Base.metadata.create_all(bind=engine)
    
    db = get_db_session()
    
    try:
        # Clear existing data to start fresh
        print("[SIMULATOR] Cleaning old simulation data...")
        db.query(BreakoutSignal).delete()
        db.query(IntradaySnapshot).delete()
        db.query(StockMetadata).delete()
        try:
            db.query(IndexSnapshot).delete()
        except:
            pass
        db.commit()
        
        # 1. Create Stock Metadata
        print("[SIMULATOR] Seeding Stock Metadata...")
        stocks_data = [
            ("RELIANCE", "Energy", "Oil & Gas", 2400.0, 2550.0, 42.5, 62.4, 28.5, 12.4),
            ("TCS", "Technology", "IT Services", 3800.0, 3980.0, 55.0, 38.2, 22.1, -15.2),
            ("INFY", "Technology", "IT Services", 1420.0, 1500.0, 22.4, 45.0, 15.4, -2.1),
            ("HDFCBANK", "Financial Services", "Banking", 1550.0, 1680.0, 25.6, 68.5, 32.0, 8.4),
            ("ICICIBANK", "Financial Services", "Banking", 1080.0, 1150.0, 18.2, 72.1, 35.4, 11.2)
        ]
        
        for symbol, sector, industry, support, resistance, atr, rsi, adx, macd in stocks_data:
            meta = StockMetadata(
                symbol=symbol,
                sector=sector,
                industry=industry,
                daily_support=support,
                daily_resistance=resistance,
                daily_atr=atr,
                daily_rsi=rsi,
                daily_adx=adx,
                daily_macd=macd
            )
            db.add(meta)
        db.commit()
        
        # 2. Create Intraday Price Snapshots (to generate neat sparklines)
        print("[SIMULATOR] Seeding Intraday Price Snapshots...")
        base_time = datetime.now() - timedelta(hours=5)
        
        for symbol, _, _, support, resistance, _, _, _, _ in stocks_data:
            # Generate 30 snapshots with a clean walking price
            current_price = (support + resistance) / 2
            
            for i in range(30):
                snapshot_time = base_time + timedelta(minutes=10 * i)
                timestamp_str = snapshot_time.strftime("%d-%b-%Y %H:%M:%S")
                
                # Small random walk
                change_pct = random.uniform(-0.005, 0.006)
                # Give some stocks positive trends, others negative
                if symbol in ["RELIANCE", "ICICIBANK", "HDFCBANK"]:
                    change_pct += 0.001
                else:
                    change_pct -= 0.001
                    
                current_price = current_price * (1 + change_pct)
                
                snap = IntradaySnapshot(
                    symbol=symbol,
                    timestamp=timestamp_str,
                    price=round(current_price, 2),
                    volume=float(random.randint(5000, 50000)),
                    vwap=round(current_price * random.uniform(0.999, 1.001), 2),
                    future_price=round(current_price * random.uniform(1.001, 1.003), 2),
                    ce_coi=random.randint(100000, 500000),
                    pe_coi=random.randint(100000, 500000),
                    max_ce_strike=round(resistance, 1),
                    max_pe_strike=round(support, 1)
                )
                db.add(snap)
        db.commit()
        
        # 3. Create Breakout Signals
        print("[SIMULATOR] Seeding Breakout Signals...")
        timestamp_now = datetime.now().strftime("%d-%b-%Y %H:%M:%S")
        timestamp_prev1 = (datetime.now() - timedelta(minutes=45)).strftime("%d-%b-%Y %H:%M:%S")
        timestamp_prev2 = (datetime.now() - timedelta(hours=2)).strftime("%d-%b-%Y %H:%M:%S")
        
        signals_data = [
            BreakoutSignal(
                symbol="RELIANCE",
                timestamp=timestamp_now,
                strategy="S1",
                signal_type="BREAKOUT",
                score=1,
                price=2565.40,
                suggested_sl=2522.0,
                suggested_target=2650.0,
                reasons="Intraday 5m RSI > 60 (5m RSI: 62.4) | Daily Resistance Breakout | High CE Short Covering",
                future_discount_pct=0.0,
                trading_premium_pct=0.15
            ),
            BreakoutSignal(
                symbol="TCS",
                timestamp=timestamp_prev1,
                strategy="S2",
                signal_type="BREAKDOWN",
                score=-1,
                price=3782.10,
                suggested_sl=3830.0,
                suggested_target=3680.0,
                reasons="Intraday 5m RSI < 40 (5m RSI: 38.2) | Daily Support Breakdown | PE Short Covering",
                future_discount_pct=0.25,
                trading_premium_pct=0.0
            ),
            BreakoutSignal(
                symbol="ICICIBANK",
                timestamp=timestamp_prev2,
                strategy="S3",
                signal_type="CONTINUATION",
                score=1,
                price=1152.80,
                suggested_sl=1130.0,
                suggested_target=1200.0,
                reasons="Strong ADX Trend | Price above VWAP | Bullish Sector Momentum",
                future_discount_pct=0.0,
                trading_premium_pct=0.08
            )
        ]
        
        for sig in signals_data:
            db.add(sig)
        db.commit()
        
        print("[SIMULATOR] Seeding completed successfully.")
        
    except Exception as e:
        db.rollback()
        print(f"[SIMULATOR] Error seeding database: {e}")
    finally:
        db.close()

if __name__ == "__main__":
    seed_simulation_data()
