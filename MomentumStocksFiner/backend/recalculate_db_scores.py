import os
import sys
import json
from datetime import datetime

# Adjust path to import from current directory
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from database import get_db_session
from models import BreakoutSignal
from MomentumWorker import analyze_momentum, load_sr_data, load_pre_open_data, load_historical_intraday_data

def recalculate_db_scores():
    db = get_db_session()
    base_folder = "C:\\Users\\jp\\Desktop\\MomentumStocksFiner"
    _date = "2026-06-04"
    
    print("[RECALCULATOR] Loading calibration caches...")
    sr_cache = load_sr_data(base_folder, _date)
    pre_open_cache = load_pre_open_data(base_folder, _date)
    
    signals = db.query(BreakoutSignal).all()
    print(f"[RECALCULATOR] Loaded {len(signals)} breakout signals from the database.")
    
    updated_count = 0
    for sig in signals:
        json_path = os.path.join(base_folder, _date, "jsons", f"{sig.symbol}.json")
        if not os.path.exists(json_path):
            # Print a warning but skip
            print(f"[RECALCULATOR] Warning: JSON snapshot file for {sig.symbol} not found at {json_path}")
            continue
            
        try:
            with open(json_path, "r", encoding="utf-8") as f:
                existing_data = json.load(f)
                
            if not isinstance(existing_data, list):
                existing_data = [existing_data]
                
            # Find the snapshot matching the signal's timestamp
            idx = -1
            for i, snap in enumerate(existing_data):
                if snap.get("records", {}).get("timestamp") == sig.timestamp:
                    idx = i
                    break
                    
            if idx == -1:
                # Fallback: check if we have a close match or if it's the last one
                idx = len(existing_data) - 1
                
            sub_data = existing_data[:idx+1]
            
            # Load historical intraday data
            historical_snapshots = load_historical_intraday_data(sig.symbol, base_folder, _date, days_to_lookback=21)
            
            # Run the corrected momentum score calculation
            result = analyze_momentum(sig.symbol, sub_data, sr_cache, historical_snapshots, pre_open_cache, {})
            
            if result:
                sig.score = result["score"]
                sig.reasons = result["reason"]
                sig.suggested_sl = result.get("suggested_sl", 0.0)
                sig.suggested_target = result.get("suggested_target", 0.0)
                
                # Check for futures discount/premium adjustment if futures data is in result
                sig.future_discount_pct = result.get("future_discount_pct", 0.0)
                sig.trading_premium_pct = result.get("trading_premium_pct", 0.0)
                
                updated_count += 1
                print(f"[RECALCULATOR] Updated {sig.symbol} at {sig.timestamp} -> Score: {sig.score}, Reasons: {sig.reasons}")
        except Exception as e:
            print(f"[RECALCULATOR] Error processing {sig.symbol} at {sig.timestamp}: {e}")
            
    try:
        db.commit()
        print(f"[RECALCULATOR] Successfully committed {updated_count} updated breakout signals to the database.")
    except Exception as e:
        db.rollback()
        print(f"[RECALCULATOR] Error committing updates: {e}")
    finally:
        db.close()

if __name__ == "__main__":
    recalculate_db_scores()
