import os
import sys
import json
import re
import pandas as pd
import pandas_ta as ta
from datetime import datetime, date, timedelta
from database import get_db_session
from models import StockMetadata, IntradaySnapshot
from MomentumWorker import load_historical_intraday_data, safe_float, load_sr_data, load_pre_open_data

def recalculate_indicators():
    db = get_db_session()
    base_folder = "C:\\Users\\jp\\Desktop\\MomentumStocksFiner"
    _date = sys.argv[1] if len(sys.argv) > 1 else datetime.now().strftime("%Y-%m-%d")
    
    print(f"🚀 Starting indicator recalculation for date {_date}...")
    
    # 1. Update Daily Standard Pivots for StockMetadata
    print("Recalculating daily indicators and Standard Pivot Points...")
    sr_cache = load_sr_data(base_folder, _date)
    pre_open_cache = load_pre_open_data(base_folder, _date)
    
    # Get all symbols in StockMetadata
    symbols_meta = db.query(StockMetadata).all()
    print(f"Found {len(symbols_meta)} stocks in StockMetadata.")
    
    for s in symbols_meta:
        sr_data = sr_cache.get(s.symbol, {})
        if sr_data:
            s.daily_support = safe_float(sr_data.get("support", sr_data.get("daily_support", 0)))
            s.daily_resistance = safe_float(sr_data.get("resistance", sr_data.get("daily_resistance", 0)))
            s.daily_atr = safe_float(sr_data.get("ATR_14", 0))
            s.daily_rsi = safe_float(sr_data.get("RSI_14", 50))
            s.daily_adx = safe_float(sr_data.get("ADX_14", 0))
            s.daily_macd = safe_float(sr_data.get("MACD", 0))
            s.daily_macd_signal = safe_float(sr_data.get("MACD_Signal", 0))
            s.daily_macd_hist = safe_float(sr_data.get("MACD_Hist", 0))
            s.daily_bb_upper = safe_float(sr_data.get("daily_bb_upper", 0))
            s.daily_bb_middle = safe_float(sr_data.get("daily_bb_middle", 0))
            s.daily_bb_lower = safe_float(sr_data.get("daily_bb_lower", 0))
            s.daily_ichimoku_tenkan = safe_float(sr_data.get("daily_ichimoku_tenkan", 0))
            s.daily_ichimoku_kijun = safe_float(sr_data.get("daily_ichimoku_kijun", 0))
            s.daily_supertrend = safe_float(sr_data.get("daily_supertrend", 0))
            s.daily_supertrend_dir = int(sr_data.get("daily_supertrend_dir", 1))
            s.daily_ema_9 = safe_float(sr_data.get("daily_ema_9", 0))
            s.daily_ema_21 = safe_float(sr_data.get("daily_ema_21", 0))
            s.daily_ema_50 = safe_float(sr_data.get("daily_ema_50", 0))
            s.daily_ema_200 = safe_float(sr_data.get("daily_ema_200", 0))
            s.daily_camarilla_r1 = safe_float(sr_data.get("daily_camarilla_r1", 0))
            s.daily_camarilla_r2 = safe_float(sr_data.get("daily_camarilla_r2", 0))
            s.daily_camarilla_r3 = safe_float(sr_data.get("daily_camarilla_r3", 0))
            s.daily_camarilla_r4 = safe_float(sr_data.get("daily_camarilla_r4", 0))
            s.daily_camarilla_s1 = safe_float(sr_data.get("daily_camarilla_s1", 0))
            s.daily_camarilla_s2 = safe_float(sr_data.get("daily_camarilla_s2", 0))
            s.daily_camarilla_s3 = safe_float(sr_data.get("daily_camarilla_s3", 0))
            s.daily_camarilla_s4 = safe_float(sr_data.get("daily_camarilla_s4", 0))
            
            s.daily_pivot_pp = safe_float(sr_data.get("daily_pivot_pp", 0))
            s.daily_pivot_r1 = safe_float(sr_data.get("daily_pivot_r1", 0))
            s.daily_pivot_r2 = safe_float(sr_data.get("daily_pivot_r2", 0))
            s.daily_pivot_r3 = safe_float(sr_data.get("daily_pivot_r3", 0))
            s.daily_pivot_s1 = safe_float(sr_data.get("daily_pivot_s1", 0))
            s.daily_pivot_s2 = safe_float(sr_data.get("daily_pivot_s2", 0))
            s.daily_pivot_s3 = safe_float(sr_data.get("daily_pivot_s3", 0))

    db.commit()
    print("✅ Daily metadata indicators updated in StockMetadata table.")
    
    # 2. Recalculate 5-minute technical indicators for today's snapshots
    try:
        parsed_date = datetime.strptime(_date, "%Y-%m-%d")
        day_format = parsed_date.strftime("%d-%b-%Y")
    except Exception as e:
        print(f"Error parsing date: {e}")
        return
        
    symbols = [r[0] for r in db.query(IntradaySnapshot.symbol).filter(
        IntradaySnapshot.timestamp.like(f"{day_format}%")
    ).distinct().all()]
    
    print(f"Found {len(symbols)} symbols with intraday snapshots today.")
    updated_snapshots = 0
    
    for idx, symbol in enumerate(symbols):
        # Load historical snapshots
        historical_snapshots = load_historical_intraday_data(symbol, base_folder, _date, days_to_lookback=21)
        
        # Get today's snapshots from DB, ordered chronologically
        db_snaps = db.query(IntradaySnapshot).filter(
            IntradaySnapshot.symbol == symbol,
            IntradaySnapshot.timestamp.like(f"{day_format}%")
        ).order_by(IntradaySnapshot.id.asc()).all()
        
        if not db_snaps:
            continue
            
        # Compile timeseries for calculations
        timeseries = []
        for snap in historical_snapshots:
            info = snap.get("Stock_info", {})
            ts = snap.get("records", {}).get("timestamp", "")
            trade_info = snap.get("trade_info", {}).get("marketDeptOrderBook", {}).get("tradeInfo", {})
            vol = trade_info.get("totalTradedVolume", info.get("volume", 0))
            if info.get("lastPrice"):
                timeseries.append({
                    "timestamp": ts,
                    "close": safe_float(info.get("lastPrice")),
                    "volume": safe_float(vol),
                    "vwap": safe_float(info.get("vwap", info.get("lastPrice")))
                })
                
        # Append today's database snapshots
        for snap in db_snaps:
            timeseries.append({
                "timestamp": snap.timestamp,
                "close": snap.price,
                "volume": snap.volume,
                "vwap": snap.vwap
            })
            
        df = pd.DataFrame(timeseries)
        if len(df) < 2:
            continue
            
        # Calculate indicators exactly like the background worker
        try:
            df['open'] = df['close'].shift(1).fillna(df['close'])
            df['high'] = df[['open', 'close']].max(axis=1)
            df['low'] = df[['open', 'close']].min(axis=1)
            df['volume_diff'] = df['volume'].diff().fillna(df['volume'])
            df['volume_diff'] = df['volume_diff'].apply(lambda x: max(0.0, x))
            
            # pandas_ta calculations
            df.ta.ema(length=9, append=True)
            df.ta.ema(length=21, append=True)
            df.ta.ema(length=50, append=True)
            df.ta.ema(length=200, append=True)
            df.ta.bbands(length=20, std=2, append=True)
            df.ta.macd(fast=12, slow=26, signal=9, append=True)
            df.ta.rsi(length=14, append=True)
            try:
                df.ta.stochrsi(length=14, rsi_length=14, k=3, d=3, append=True)
            except:
                pass
            try:
                df.ta.adx(length=14, append=True)
            except:
                pass
            try:
                df.ta.cmf(length=20, volume="volume_diff", append=True)
            except:
                pass
            try:
                df.ta.mfi(length=14, volume="volume_diff", append=True)
            except:
                pass
            try:
                df.ta.atr(length=14, append=True)
            except:
                pass
            try:
                df.ta.supertrend(length=10, multiplier=3.0, append=True)
            except:
                pass
                
            # Ichimoku rolling calculations
            df['tenkan'] = (df['high'].rolling(window=9).max() + df['low'].rolling(window=9).min()) / 2
            df['kijun'] = (df['high'].rolling(window=26).max() + df['low'].rolling(window=26).min()) / 2
            
            # Custom indicators
            std_20 = df['close'].rolling(window=20).std().fillna(0.0)
            df['vwap_upper'] = df['vwap'] + 1.5 * std_20
            df['vwap_lower'] = df['vwap'] - 1.5 * std_20
            
            rolling_vol_avg = df['volume_diff'].rolling(window=20).mean().fillna(1.0)
            df['rvol'] = df['volume_diff'] / rolling_vol_avg.replace(0, 1)
            
            # Bollinger Band Width
            bbu = df.get('BBU_20_2.0')
            bbm = df.get('BBM_20_2.0')
            bbl = df.get('BBL_20_2.0')
            if bbu is not None and bbl is not None and bbm is not None:
                df['bb_width'] = (bbu - bbl) / bbm.replace(0, 1)
            else:
                df['bb_width'] = 0.0
                
            # Align calculations back to today's database rows
            offset = len(timeseries) - len(db_snaps)
            
            # Opening Range High/Low calculation from today's db snapshots
            orb_high = 0.0
            orb_low = float('inf')
            for snap in db_snaps:
                ts_str = snap.timestamp
                match = re.search(r'(\d{2}:\d{2}:\d{2})', ts_str)
                if match:
                    time_str = match.group(1)
                    if time_str <= "09:30:00":
                        lp = snap.price
                        if lp > 0.0:
                            if lp > orb_high: orb_high = lp
                            if lp < orb_low: orb_low = lp
            if orb_low == float('inf'):
                orb_low = 0.0
                
            for i, snap in enumerate(db_snaps):
                row = df.iloc[offset + i]
                
                # Fetch columns dynamically with safe fallback defaults
                snap.rsi_5m = float(row.get('RSI_14', 50.0)) if not pd.isna(row.get('RSI_14')) else None
                snap.ema_9_5m = float(row.get('EMA_9', snap.price)) if not pd.isna(row.get('EMA_9')) else None
                snap.ema_21_5m = float(row.get('EMA_21', snap.price)) if not pd.isna(row.get('EMA_21')) else None
                snap.ema_50_5m = float(row.get('EMA_50', snap.price)) if not pd.isna(row.get('EMA_50')) else None
                snap.ema_200_5m = float(row.get('EMA_200', snap.price)) if not pd.isna(row.get('EMA_200')) else None
                snap.macd_5m = float(row.get('MACD_12_26_9', 0.0)) if not pd.isna(row.get('MACD_12_26_9')) else None
                snap.macd_signal_5m = float(row.get('MACDs_12_26_9', 0.0)) if not pd.isna(row.get('MACDs_12_26_9')) else None
                snap.macd_hist_5m = float(row.get('MACDh_12_26_9', 0.0)) if not pd.isna(row.get('MACDh_12_26_9')) else None
                snap.bb_upper_5m = float(row.get('BBU_20_2.0', snap.price)) if not pd.isna(row.get('BBU_20_2.0')) else None
                snap.bb_middle_5m = float(row.get('BBM_20_2.0', snap.price)) if not pd.isna(row.get('BBM_20_2.0')) else None
                snap.bb_lower_5m = float(row.get('BBL_20_2.0', snap.price)) if not pd.isna(row.get('BBL_20_2.0')) else None
                snap.ichimoku_tenkan_5m = float(row.get('tenkan', snap.price)) if not pd.isna(row.get('tenkan')) else None
                snap.ichimoku_kijun_5m = float(row.get('kijun', snap.price)) if not pd.isna(row.get('kijun')) else None
                snap.supertrend_5m = float(row.get('SUPERT_10_3.0', snap.price)) if not pd.isna(row.get('SUPERT_10_3.0')) else None
                snap.supertrend_dir_5m = int(row.get('SUPERTd_10_3.0', 1)) if not pd.isna(row.get('SUPERTd_10_3.0')) else None
                snap.vwap_upper_band_5m = float(row.get('vwap_upper', snap.price)) if not pd.isna(row.get('vwap_upper')) else None
                snap.vwap_lower_band_5m = float(row.get('vwap_lower', snap.price)) if not pd.isna(row.get('vwap_lower')) else None
                snap.stoch_rsi_k_5m = float(row.get('STOCHRSIk_14_14_3_3', 50.0)) if not pd.isna(row.get('STOCHRSIk_14_14_3_3')) else None
                snap.stoch_rsi_d_5m = float(row.get('STOCHRSId_14_14_3_3', 50.0)) if not pd.isna(row.get('STOCHRSId_14_14_3_3')) else None
                
                # Advanced 5m
                snap.adx_5m = float(row.get('ADX_14', 0.0)) if not pd.isna(row.get('ADX_14')) else None
                snap.plus_di_5m = float(row.get('DMP_14', 0.0)) if not pd.isna(row.get('DMP_14')) else None
                snap.minus_di_5m = float(row.get('DMN_14', 0.0)) if not pd.isna(row.get('DMN_14')) else None
                snap.rvol_5m = float(row.get('rvol', 1.0)) if not pd.isna(row.get('rvol')) else None
                snap.cmf_5m = float(row.get('CMF_20', 0.0)) if not pd.isna(row.get('CMF_20')) else None
                snap.mfi_5m = float(row.get('MFI_14', 50.0)) if not pd.isna(row.get('MFI_14')) else None
                snap.bb_width_5m = float(row.get('bb_width', 0.0)) if not pd.isna(row.get('bb_width')) else None
                snap.atr_5m = float(row.get('ATRr_14', 0.0)) if not pd.isna(row.get('ATRr_14')) else None
                snap.orb_high_15m = float(orb_high)
                snap.orb_low_15m = float(orb_low)
                snap.pcr_5m = float(snap.pe_coi / snap.ce_coi) if snap.ce_coi > 0 else 0.0
                
                updated_snapshots += 1
                
        except Exception as err:
            print(f"Error calculating technicals for {symbol}: {err}")
            
        if (idx + 1) % 50 == 0:
            db.commit()
            print(f"Processed {idx + 1} / {len(symbols)} symbols...")
            
    db.commit()
    db.close()
    print(f"✅ Indicator Recalculation complete. Seeding total {updated_snapshots} database rows with all 5m indicator columns.")

if __name__ == "__main__":
    recalculate_indicators()
