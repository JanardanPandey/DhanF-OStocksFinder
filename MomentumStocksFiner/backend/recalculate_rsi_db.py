import os
import sys
import json
import pandas as pd
import pandas_ta as ta
from datetime import datetime
from database import get_db_session
from models import IntradaySnapshot
from MomentumWorker import load_historical_intraday_data, safe_float

def recalculate_rsi_for_today():
    db = get_db_session()
    base_folder = "C:\\Users\\jp\\Desktop\\MomentumStocksFiner"
    _date = datetime.now().strftime("%Y-%m-%d")
    
    print(f"🚀 Recalculating RSI for date {_date}...")
    
    # Get all unique symbols from today's snapshots in the DB
    try:
        parsed_date = datetime.strptime(_date, "%Y-%m-%d")
        day_format = parsed_date.strftime("%d-%b-%Y")
    except Exception as e:
        print(f"Error parsing date: {e}")
        return
        
    symbols = [r[0] for r in db.query(IntradaySnapshot.symbol).filter(
        IntradaySnapshot.timestamp.like(f"{day_format}%")
    ).distinct().all()]
    
    print(f"Found {len(symbols)} symbols with snapshots today.")
    
    updated_total = 0
    
    for idx, symbol in enumerate(symbols):
        # 1. Load historical snapshots
        historical_snapshots = load_historical_intraday_data(symbol, base_folder, _date, days_to_lookback=21)
        
        # 2. Get today's snapshots from DB, ordered chronologically
        db_snaps = db.query(IntradaySnapshot).filter(
            IntradaySnapshot.symbol == symbol,
            IntradaySnapshot.timestamp.like(f"{day_format}%")
        ).order_by(IntradaySnapshot.id.asc()).all()
        
        if not db_snaps:
            continue
            
        # Combine historical with today's db snapshots
        timeseries = []
        for snap in historical_snapshots:
            info = snap.get("Stock_info", {})
            ts = snap.get("records", {}).get("timestamp", "")
            trade_info = snap.get("trade_info", {}).get("marketDeptOrderBook", {}).get("tradeInfo", {})
            vol = trade_info.get("totalTradedVolume", info.get("volume", 0))
            if info.get("lastPrice"):
                timeseries.append({
                    "close": safe_float(info.get("lastPrice")),
                    "volume": safe_float(vol),
                    "vwap": safe_float(info.get("vwap", info.get("lastPrice")))
                })
                
        # Append today's database snapshots
        for snap in db_snaps:
            timeseries.append({
                "close": snap.price,
                "volume": snap.volume,
                "vwap": snap.vwap
            })
            
        df = pd.DataFrame(timeseries)
        if len(df) < 2:
            continue
            
        try:
            df.ta.rsi(length=14, append=True)
            rsi_col = next((col for col in df.columns if "RSI" in col or "rsi" in col), None)
            if rsi_col:
                # Align the computed RSI back to db_snaps
                # db_snaps index corresponds to df index from len(historical_snapshots) to the end
                offset = len(timeseries) - len(db_snaps)
                for i, snap in enumerate(db_snaps):
                    val = df.iloc[offset + i][rsi_col]
                    if not pd.isna(val):
                        snap.rsi_5m = float(val)
                        updated_total += 1
        except Exception as err:
            print(f"Error calculating RSI for {symbol}: {err}")
            
        if (idx + 1) % 50 == 0:
            db.commit()
            print(f"Processed {idx + 1} / {len(symbols)} symbols...")
            
    db.commit()
    db.close()
    print(f"✅ Recalculation complete. Updated {updated_total} snapshot rows with RSI values.")

if __name__ == "__main__":
    recalculate_rsi_for_today()
