import time
import os
import csv
import json
import re
from datetime import datetime
import pandas as pd
import pandas_ta as ta
from OptionChainAnalysis import OptionsStockList
from datetime import timedelta
import sys
sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')

# Database and WebSocket imports
from database import get_db_session
from models import StockMetadata, IntradaySnapshot, BreakoutSignal
from websocket_manager import broadcast_signal_from_thread

def safe_float(val, default=0.0):
    try:
        if val is None or str(val).strip() == "":
            return default
        return float(val)
    except (ValueError, TypeError):
        return default


def get_rolling_15m_range(sub_data, current_time):
    high_15m = 0.0
    low_15m = float('inf')
    
    # scan snapshots up to (but not including) the current one
    for snap in sub_data[:-1]:
        ts_str = snap.get("records", {}).get("timestamp", "")
        if not ts_str:
            continue
        try:
            ts_str = ts_str.strip()
            if len(ts_str) <= 8:  # e.g., "13:57:48"
                today_str = datetime.now().strftime("%d-%b-%Y")
                prev_time = datetime.strptime(f"{today_str} {ts_str}", "%d-%b-%Y %H:%M:%S")
            else:
                prev_time = datetime.strptime(ts_str, "%d-%b-%Y %H:%M:%S")
                
            if current_time - prev_time <= timedelta(minutes=15) and current_time >= prev_time:
                lp = safe_float(snap.get("Stock_info", {}).get("lastPrice", 0.0))
                if lp > 0.0:
                    if lp > high_15m:
                        high_15m = lp
                    if lp < low_15m:
                        low_15m = lp
        except:
            pass
            
    if low_15m == float('inf'):
        low_15m = 0.0
    return high_15m, low_15m



def load_json_robust(file_path, retries=3, delay=0.1):
    """
    Robust JSON loader that retries on JSONDecodeError or PermissionError.
    If it fails after retries, it attempts an elegant state-machine recovery of valid snapshots.
    """
    for attempt in range(retries):
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, PermissionError, IOError) as e:
            if attempt < retries - 1:
                time.sleep(delay)
                continue
            
            # If retries are exhausted, try robust state-machine recovery
            try:
                with open(file_path, "r", encoding="utf-8") as f_rec:
                    content = f_rec.read()
                
                in_string = False
                escape = False
                brace_count = 0
                start_idx = None
                snapshots = []
                
                for idx, char in enumerate(content):
                    if escape:
                        escape = False
                        continue
                    if char == '\\' and in_string:
                        escape = True
                        continue
                    if char == '"':
                        in_string = not in_string
                        continue
                    if in_string:
                        continue
                    if char == '{':
                        if brace_count == 0:
                            start_idx = idx
                        brace_count += 1
                    elif char == '}':
                        brace_count -= 1
                        if brace_count == 0 and start_idx is not None:
                            obj_str = content[start_idx:idx+1]
                            try:
                                snapshots.append(json.loads(obj_str))
                            except:
                                pass
                            start_idx = None
                
                if snapshots:
                    print(f"⚠️ Recovered {len(snapshots)} valid snapshots from corrupted JSON: {file_path}")
                    return snapshots
            except Exception as recovery_error:
                print(f"❌ Recovery failed for {file_path}: {recovery_error}")
            raise e

def load_sr_data(base_folder, _date):
    path = os.path.join(base_folder, str(_date), "sr.json")
    if os.path.exists(path):
        try:
            return load_json_robust(path)
        except:
            pass
    return {}

def load_pre_open_data(base_folder, _date):
    path = os.path.join(base_folder, str(_date), "pre_open_fo.csv")
    if os.path.exists(path):
        try:
            df = pd.read_csv(path)
            if 'SYMBOL ' in df.columns or 'SYMBOL' in df.columns:
                df.columns = df.columns.str.strip()
                df['SYMBOL'] = df['SYMBOL'].astype(str).str.strip()
                return df.set_index('SYMBOL').to_dict(orient='index')
        except Exception as e:
            pass
    return {}

def load_existing_signatures_from_db(date_str):
    signatures = set()
    db = get_db_session()
    try:
        try:
            parsed_date = datetime.strptime(date_str, "%Y-%m-%d")
            day_format = parsed_date.strftime("%d-%b-%Y")
        except Exception:
            day_format = ""
            
        if day_format:
            signals = db.query(BreakoutSignal).filter(
                BreakoutSignal.timestamp.like(f"{day_format}%")
            ).all()
            for s in signals:
                signatures.add((s.symbol, s.timestamp))
    except Exception as e:
        print(f"Error loading signatures from DB: {e}")
    finally:
        db.close()
    return signatures

def save_metadata_to_db(symbol, macro_str, sr_data):
    db = get_db_session()
    try:
        db_meta = db.query(StockMetadata).filter_by(symbol=symbol).first()
        if not db_meta:
            db_meta = StockMetadata(symbol=symbol)
            db.add(db_meta)
        
        db_meta.sector = macro_str
        db_meta.industry = sr_data.get("industry")
        db_meta.daily_support = safe_float(sr_data.get("support", sr_data.get("daily_support", 0)))
        db_meta.daily_resistance = safe_float(sr_data.get("resistance", sr_data.get("daily_resistance", 0)))
        db_meta.daily_atr = safe_float(sr_data.get("ATR_14", 0))
        db_meta.daily_rsi = safe_float(sr_data.get("RSI_14", 50))
        db_meta.daily_adx = safe_float(sr_data.get("ADX_14", 0))
        db_meta.daily_macd = safe_float(sr_data.get("MACD", 0))
        db_meta.daily_macd_signal = safe_float(sr_data.get("MACD_Signal", 0))
        db_meta.daily_macd_hist = safe_float(sr_data.get("MACD_Hist", 0))
        db_meta.daily_bb_upper = safe_float(sr_data.get("daily_bb_upper", 0))
        db_meta.daily_bb_middle = safe_float(sr_data.get("daily_bb_middle", 0))
        db_meta.daily_bb_lower = safe_float(sr_data.get("daily_bb_lower", 0))
        db_meta.daily_ichimoku_tenkan = safe_float(sr_data.get("daily_ichimoku_tenkan", 0))
        db_meta.daily_ichimoku_kijun = safe_float(sr_data.get("daily_ichimoku_kijun", 0))
        db_meta.daily_supertrend = safe_float(sr_data.get("daily_supertrend", 0))
        db_meta.daily_supertrend_dir = int(sr_data.get("daily_supertrend_dir", 1))
        db_meta.daily_ema_9 = safe_float(sr_data.get("daily_ema_9", 0))
        db_meta.daily_ema_21 = safe_float(sr_data.get("daily_ema_21", 0))
        db_meta.daily_ema_50 = safe_float(sr_data.get("daily_ema_50", 0))
        db_meta.daily_ema_200 = safe_float(sr_data.get("daily_ema_200", 0))
        db_meta.daily_camarilla_r1 = safe_float(sr_data.get("daily_camarilla_r1", 0))
        db_meta.daily_camarilla_r2 = safe_float(sr_data.get("daily_camarilla_r2", 0))
        db_meta.daily_camarilla_r3 = safe_float(sr_data.get("daily_camarilla_r3", 0))
        db_meta.daily_camarilla_r4 = safe_float(sr_data.get("daily_camarilla_r4", 0))
        db_meta.daily_camarilla_s1 = safe_float(sr_data.get("daily_camarilla_s1", 0))
        db_meta.daily_camarilla_s2 = safe_float(sr_data.get("daily_camarilla_s2", 0))
        db_meta.daily_camarilla_s3 = safe_float(sr_data.get("daily_camarilla_s3", 0))
        db_meta.daily_camarilla_s4 = safe_float(sr_data.get("daily_camarilla_s4", 0))
        db_meta.daily_pivot_pp = safe_float(sr_data.get("daily_pivot_pp", 0))
        db_meta.daily_pivot_r1 = safe_float(sr_data.get("daily_pivot_r1", 0))
        db_meta.daily_pivot_r2 = safe_float(sr_data.get("daily_pivot_r2", 0))
        db_meta.daily_pivot_r3 = safe_float(sr_data.get("daily_pivot_r3", 0))
        db_meta.daily_pivot_s1 = safe_float(sr_data.get("daily_pivot_s1", 0))
        db_meta.daily_pivot_s2 = safe_float(sr_data.get("daily_pivot_s2", 0))
        db_meta.daily_pivot_s3 = safe_float(sr_data.get("daily_pivot_s3", 0))
        db.commit()
    except Exception as e:
        print(f"Error saving metadata for {symbol}: {e}")
        db.rollback()
    finally:
        db.close()

def save_snapshot_to_db(symbol, snap):
    if "NIFTY" in symbol.upper():
        return
    info = snap.get("Stock_info", {})
    ts = snap.get("records", {}).get("timestamp", "")
    if not ts or not info.get("lastPrice"):
        return
        
    db = get_db_session()
    try:
        # Check if already exists
        exists = db.query(IntradaySnapshot).filter_by(symbol=symbol, timestamp=ts).first()
        if not exists:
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
                price=safe_float(info.get("lastPrice")),
                volume=volume_val,
                vwap=safe_float(info.get("vwap", info.get("lastPrice"))),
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
            db.commit()
    except Exception as e:
        print(f"Error saving snapshot for {symbol}: {e}")
        db.rollback()
    finally:
        db.close()

def save_breakout_to_db(symbol, result, newly_triggered_strats, future_discount_pct, trading_premium_pct):
    if "NIFTY" in symbol.upper():
        return
    db = get_db_session()
    try:
        for strat in newly_triggered_strats:
            try:
                parts = strat.split(":")
                strat_name = parts[0].strip()
                sub_parts = parts[1].split(" at ")
                sig_type_full = sub_parts[0].strip()
                sig_type = sig_type_full.split(" ")[0]
                
                exists = db.query(BreakoutSignal).filter_by(
                    symbol=symbol,
                    timestamp=result["timestamp"],
                    strategy=strat_name,
                    signal_type=sig_type
                ).first()
                
                if not exists:
                    # Convert possible numpy types to native python types to avoid database serialization errors
                    score_val = int(result["score"]) if result.get("score") is not None else 0
                    price_val = float(result["latest_price"]) if result.get("latest_price") is not None else 0.0
                    sl_val = float(result.get("suggested_sl")) if result.get("suggested_sl") is not None else 0.0
                    tgt_val = float(result.get("suggested_target")) if result.get("suggested_target") is not None else 0.0
                    fut_disc_val = float(round(float(future_discount_pct), 2)) if future_discount_pct is not None else 0.0
                    trad_prem_val = float(round(float(trading_premium_pct), 2)) if trading_premium_pct is not None else 0.0
                    ce_coi_val = int(result.get("ce_coi", 0))
                    pe_coi_val = int(result.get("pe_coi", 0))
                    vwap_val = float(result.get("vwap", 0.0))
                    vwap_status_val = str(result.get("vwap_status", "Consolidated"))

                    new_signal = BreakoutSignal(
                        symbol=symbol,
                        timestamp=result["timestamp"],
                        strategy=strat_name,
                        signal_type=sig_type,
                        score=score_val,
                        price=price_val,
                        suggested_sl=sl_val,
                        suggested_target=tgt_val,
                        reasons=result["reason"],
                        future_discount_pct=fut_disc_val,
                        trading_premium_pct=trad_prem_val,
                        ce_coi=ce_coi_val,
                        pe_coi=pe_coi_val,
                        vwap=vwap_val,
                        vwap_status=vwap_status_val
                    )
                    db.add(new_signal)
            except Exception as parse_err:
                print(f"Error parsing breakout strat {strat}: {parse_err}")
                
        db.commit()
    except Exception as e:
        import traceback
        err_msg = f"Error saving breakout for {symbol}: {e}\n{traceback.format_exc()}\n"
        print(err_msg)
        try:
            log_path = "c:\\Users\\jp\\Desktop\\MomentumStocksFiner\\db_error.log"
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(err_msg)
        except:
            pass
        db.rollback()
    finally:
        db.close()

def load_historical_intraday_data(symbol, base_folder, current_date, days_to_lookback=7):
    historical_snapshots = []
    try:
        # Filter directories to match YYYY-MM-DD pattern to avoid non-date pollution
        folders = sorted([
            f for f in os.listdir(base_folder)
            if os.path.isdir(os.path.join(base_folder, f)) and re.match(r'^\d{4}-\d{2}-\d{2}$', f)
        ])
        folders = [f for f in folders if f < str(current_date)]
        recent_folders = folders[-days_to_lookback:]
        
        for folder in recent_folders:
            # Target the correct 'jsons' subdirectory
            file_path = os.path.join(base_folder, folder, "jsons", f"{symbol}.json")
            if os.path.exists(file_path):
                day_data = load_json_robust(file_path)
                if isinstance(day_data, list):
                    historical_snapshots.extend(day_data)
    except Exception as e:
        pass
    return historical_snapshots

def map_sector_to_index(macro_str, symbol):
    banking_symbols = {"HDFCBANK", "ICICIBANK", "SBIN", "AXISBANK", "KOTAKBANK", "RBLBANK", "BANKBARODA", "FEDERALBNK", "AUBANK", "BANDHANBNK", "IDFCFIRSTB", "PNB", "BANKINDIA", "CANBK", "UNIONBANK"}
    if symbol in banking_symbols:
        return "NIFTY BANK"
        
    financial_symbols = {"RECLTD", "PFC", "CHOLAFIN", "MUTHOOTFIN", "LICHSGFIN", "M&MFIN", "SRTRANSFIN", "HDFCLIFE", "SBILIFE", "ICICIPRULI", "HDFCAMC", "NAM-INDIA", "BSE", "MCX"}
    if symbol in financial_symbols:
        return "NIFTY FINANCIAL SERVICES"

    if not macro_str or macro_str == "Unknown":
        return "NIFTY 50"
        
    macro_upper = str(macro_str).upper()
    
    if "AUTO" in macro_upper:
        return "NIFTY AUTO"
    elif "IT " in macro_upper or "INFORMATION TECH" in macro_upper or "SOFTWARE" in macro_upper:
        return "NIFTY IT"
    elif "PHARMA" in macro_upper or "HEALTH" in macro_upper or "MEDICINE" in macro_upper:
        return "NIFTY PHARMA"
    elif "FMCG" in macro_upper or "CONSUMER GOODS" in macro_upper or "FOOD" in macro_upper or "BEVERAGE" in macro_upper:
        return "NIFTY FMCG"
    elif "METAL" in macro_upper or "MINING" in macro_upper or "STEEL" in macro_upper:
        return "NIFTY METAL"
    elif "REALTY" in macro_upper or "REAL ESTATE" in macro_upper:
        return "NIFTY REALTY"
    elif "OIL" in macro_upper or "GAS" in macro_upper or "FUEL" in macro_upper:
        return "NIFTY OIL & GAS"
    elif "POWER" in macro_upper or "ENERGY" in macro_upper:
        return "NIFTY ENERGY"
    elif "MEDIA" in macro_upper or "ENTERTAINMENT" in macro_upper:
        return "NIFTY MEDIA"
    elif "INFRA" in macro_upper or "CONSTRUCT" in macro_upper or "CAPITAL GOODS" in macro_upper:
        return "NIFTY INFRASTRUCTURE"
    elif "FINAN" in macro_upper:
        return "NIFTY FINANCIAL SERVICES"
    elif "CHEMICAL" in macro_upper:
        return "NIFTY CHEMICALS"
    elif "CONSUMER DURABLE" in macro_upper:
        return "NIFTY CONSUMER DURABLES"
    elif "CEMENT" in macro_upper:
        return "NIFTY CEMENT"
        
    return "NIFTY 50"

def is_after_930(ts_str):
    match = re.search(r'(\d{2}:\d{2}:\d{2})', ts_str)
    if match:
        return match.group(1) > "09:30:00"
    return False

def analyze_momentum(symbol, existing_data, sr_data, historical_snapshots, pre_open_data, index_data=None, five_day_range_pct=0.0):
    """
    Advanced Intraday and Macro momentum analyzer with a dynamic stateless Score System.
    """
    if not existing_data:
        return None
        
    # Combine historical snapshots with today's snapshots to create a continuous 5-min timeframe
    continuous_data = historical_snapshots + existing_data
    
    if len(continuous_data) < 2:
        return None
        
    # 1. Macro Context (From sr.json)
    macro = sr_data.get(symbol, {})
    daily_rsi = macro.get("RSI_14", 50)
    daily_adx = macro.get("ADX_14", 0)
    daily_macd = macro.get("MACD", 0)
    daily_macd_signal = macro.get("MACD_Signal", 0)
    daily_support = macro.get("support", macro.get("daily_support", 0))
    daily_resistance = macro.get("resistance", macro.get("daily_resistance", 0))
    
    # 2. Pre-Open Context
    pre_open_gap_pct = 0.0
    pre_market_fquantity = 0.0
    pre_market_ffm = 0.0
    pre_open_sym_data = pre_open_data.get(symbol, {}) if pre_open_data else {}
    pre_open_val_significant = False
    
    if pre_open_sym_data:
        try:
            pre_open_gap_pct = safe_float(pre_open_sym_data.get("%CHNG", 0))
            val_cr_str = str(pre_open_sym_data.get("VALUE", "0")).replace(',', '')
            if safe_float(val_cr_str) > 25.0:
                pre_open_val_significant = True
                
            qty_key = next((k for k in pre_open_sym_data.keys() if "QUANTITY" in k.upper()), None)
            if qty_key:
                pre_market_fquantity = float(str(pre_open_sym_data[qty_key]).replace(",", "").strip())
        except:
            pass
            
        ffm_key = next((k for k in pre_open_sym_data.keys() if "FFM" in k.upper()), None)
        if ffm_key:
            try:
                pre_market_ffm = float(str(pre_open_sym_data[ffm_key]).replace(",", "").strip())
            except:
                pass

    # 3. Intraday Pandas TA (EMA, RSI, MACD, Volume)
    timeseries = []
    for snapshot in continuous_data:
        info = snapshot.get("Stock_info", {})
        ts = snapshot.get("records", {}).get("timestamp", "")
        trade_info = snapshot.get("trade_info", {}).get("marketDeptOrderBook", {}).get("tradeInfo", {})
        vol = trade_info.get("totalTradedVolume", info.get("volume", 0))
        
        if info.get("lastPrice"):
            timeseries.append({
                "timestamp": ts,
                "close": safe_float(info.get("lastPrice")),
                "volume": safe_float(vol),
                "vwap": safe_float(info.get("vwap", info.get("lastPrice")))
            })
            
    df = pd.DataFrame(timeseries)
    if len(df) < 2:
        return None
        
    # Construct 5m candle approximations from snapshots
    try:
        df['open'] = df['close'].shift(1).fillna(df['close'])
        df['high'] = df[['open', 'close']].max(axis=1)
        df['low'] = df[['open', 'close']].min(axis=1)
        df['volume_diff'] = df['volume'].diff().fillna(df['volume'])
        df['volume_diff'] = df['volume_diff'].apply(lambda x: max(0.0, x))
    except Exception as pre_err:
        print(f"Error preparing DataFrame columns for {symbol}: {pre_err}")

    try:
        # EMAs
        df.ta.ema(length=9, append=True)
        df.ta.ema(length=21, append=True)
        df.ta.ema(length=50, append=True)
        df.ta.ema(length=200, append=True)
        
        # Bollinger Bands
        df.ta.bbands(length=20, std=2, append=True)
        
        # MACD
        df.ta.macd(fast=12, slow=26, signal=9, append=True)
        
        # RSI & Stochastic RSI
        df.ta.rsi(length=14, append=True)
        try:
            df.ta.stochrsi(length=14, rsi_length=14, k=3, d=3, append=True)
        except Exception as st_err:
            pass
            
        # ADX & DMI
        try:
            df.ta.adx(length=14, append=True)
        except Exception as adx_err:
            pass
            
        # CMF & MFI
        try:
            df.ta.cmf(length=20, volume="volume_diff", append=True)
        except Exception as cmf_err:
            pass
        try:
            df.ta.mfi(length=14, volume="volume_diff", append=True)
        except Exception as mfi_err:
            pass
            
        # ATR
        try:
            df.ta.atr(length=14, append=True)
        except Exception as atr_err:
            pass
            
        # Supertrend
        try:
            df.ta.supertrend(length=10, multiplier=3.0, append=True)
        except Exception as se:
            pass
    except Exception as ta_err:
        print(f"Error calculating pandas_ta indicators for {symbol}: {ta_err}")

    # Ichimoku rolling calculations
    try:
        df['tenkan'] = (df['high'].rolling(window=9).max() + df['low'].rolling(window=9).min()) / 2
        df['kijun'] = (df['high'].rolling(window=26).max() + df['low'].rolling(window=26).min()) / 2
    except:
        df['tenkan'] = df['close']
        df['kijun'] = df['close']
        
    # VWAP bands and RVOL calculations
    try:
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
    except Exception as custom_err:
        print(f"Error calculating custom indicators for {symbol}: {custom_err}")

    latest = df.iloc[-1]
    latest_price = latest["close"]
    latest_vwap = latest["vwap"]
    latest_rsi = float(latest.get("RSI_14")) if not pd.isna(latest.get("RSI_14")) else None
    if latest_rsi is None:
        latest_rsi = float(latest.get("rsi_14")) if not pd.isna(latest.get("rsi_14")) else None
    
    # Calculate today's exact open
    first_today_snapshot = existing_data[0]
    first_price_val = safe_float(first_today_snapshot.get("Stock_info", {}).get("lastPrice"))
    first_price_today = first_price_val if first_price_val > 0 else latest_price
    
    price_change_pct = ((latest_price - first_price_today) / first_price_today) * 100

    # Inline Stateless Score Calculation Helper for Trigger Points
    def get_score_for_index(idx):
        snap = existing_data[idx]
        ts = snap.get("records", {}).get("timestamp", "")
        matching_indices = df.index[df["timestamp"] == ts].tolist()
        if not matching_indices:
            df_idx = len(historical_snapshots) + idx
            if df_idx >= len(df):
                df_idx = len(df) - 1
            if df_idx < 0:
                return 0, [], []
        else:
            df_idx = matching_indices[0]
            
        row_df = df.iloc[df_idx]
        price_i = row_df["close"]
        vwap_i = row_df["vwap"]
        
        score_i = 0
        pos_reasons_i = []
        neg_reasons_i = []
        
        # 1. Macro Context (Max +/- 3)
        if daily_rsi > 60:
            score_i += 1
            pos_reasons_i.append("Daily RSI Bullish (>60)")
        elif daily_rsi < 40:
            score_i -= 1
            neg_reasons_i.append("Daily RSI Bearish (<40)")
        if daily_macd > daily_macd_signal:
            score_i += 1
            pos_reasons_i.append("Daily MACD Bullish Crossover")
        elif daily_macd < daily_macd_signal:
            score_i -= 1
            neg_reasons_i.append("Daily MACD Bearish Crossover")
        if daily_adx > 25:
            score_i += 1
            pos_reasons_i.append(f"Strong Trend (ADX={daily_adx})")

        # 2. Pre-Open Context (Max +/- 3)
        if pre_open_gap_pct > 2.0:
            score_i += 1
            pos_reasons_i.append(f"Pre-Open Gap Up >2% ({pre_open_gap_pct:.2f}%)")
        elif pre_open_gap_pct > 1.0:
            score_i += 1
            pos_reasons_i.append(f"Pre-Open Gap Up >1% ({pre_open_gap_pct:.2f}%)")
        elif pre_open_gap_pct < -2.0:
            score_i -= 1
            neg_reasons_i.append(f"Pre-Open Gap Down <-2% ({pre_open_gap_pct:.2f}%)")
        elif pre_open_gap_pct < -1.0:
            score_i -= 1
            neg_reasons_i.append(f"Pre-Open Gap Down <-1% ({pre_open_gap_pct:.2f}%)")
        if pre_open_val_significant:
            if pre_open_gap_pct > 0:
                score_i += 1
                pos_reasons_i.append("High Pre-Open Value - Bullish")
            else:
                score_i -= 1
                neg_reasons_i.append("High Pre-Open Value - Bearish")

        # 3. Intraday TA (Max +/- 4)
        pct_change_i = ((price_i - first_price_today) / first_price_today) * 100
        if pct_change_i > 1.0:
            score_i += 1
            pos_reasons_i.append(f"Intraday Up {pct_change_i:.2f}%")
        elif pct_change_i < -1.0:
            score_i -= 1
            neg_reasons_i.append(f"Intraday Down {abs(pct_change_i):.2f}%")
            
        if price_i > vwap_i:
            score_i += 1
            pos_reasons_i.append("Price > VWAP")
        elif price_i < vwap_i:
            score_i -= 1
            neg_reasons_i.append("Price < VWAP")
            
        ema_9 = row_df.get("EMA_9")
        ema_21 = row_df.get("EMA_21")
        if pd.isna(ema_9) or ema_9 == 0.0:
            ema_9 = row_df.get("ema_9", 0.0)
        if pd.isna(ema_21) or ema_21 == 0.0:
            ema_21 = row_df.get("ema_21", 0.0)
            
        if ema_9 > ema_21 and ema_21 > 0:
            score_i += 1
            pos_reasons_i.append("Intraday 9-EMA > 21-EMA")
        elif ema_9 < ema_21 and ema_9 > 0:
            score_i -= 1
            neg_reasons_i.append("Intraday 9-EMA < 21-EMA")
            
        rsi = row_df.get("RSI_14")
        if pd.isna(rsi) or rsi == 0.0:
            rsi = row_df.get("rsi_14", 50.0)
            
        if rsi > 60:
            score_i += 1
            pos_reasons_i.append(f"Intraday 5m RSI > 60 (5m RSI: {rsi:.1f})")
        elif rsi < 40:
            score_i -= 1
            neg_reasons_i.append(f"Intraday 5m RSI < 40 (5m RSI: {rsi:.1f})")
            
        macd_val = row_df.get("MACD_12_26_9")
        macd_sig = row_df.get("MACDs_12_26_9")
        if not pd.isna(macd_val) and not pd.isna(macd_sig):
            if macd_val > macd_sig:
                score_i += 1
                pos_reasons_i.append("Intraday 5m MACD Bullish")
            elif macd_val < macd_sig:
                score_i -= 1
                neg_reasons_i.append("Intraday 5m MACD Bearish")
                
        # Volume Spike (Max +1)
        if df_idx > 0:
            avg_vol = df["volume"].iloc[max(0, df_idx-7):df_idx].mean()
            vol_spike = (safe_float(row_df["volume"]) / avg_vol) if avg_vol > 0 else 0.0
            if vol_spike >= 1.5:
                score_i += 1
                pos_reasons_i.append(f"Volume Spike >1.5x ({vol_spike:.2f}x)")

        # 4. Options OI Force (Independent Call/Put Forces with 200 contracts threshold) (Max +/- 3)
        records_data_i = snap.get("filtered", {}).get("data")
        if not records_data_i:
            records_data_i = snap.get("records", {}).get("data", [])
            
        total_ce_coi_i = 0
        total_pe_coi_i = 0
        max_ce_oi_i = 0
        max_ce_strike_i = 0.0
        max_pe_oi_i = 0
        max_pe_strike_i = 0.0
        
        for r_row in records_data_i:
            ce = r_row.get("CE") or {}
            pe = r_row.get("PE") or {}
            strike = safe_float(r_row.get("strikePrice", 0))
            
            total_ce_coi_i += ce.get("changeinOpenInterest", 0)
            total_pe_coi_i += pe.get("changeinOpenInterest", 0)
            
            ce_oi = ce.get("openInterest", 0)
            pe_oi = pe.get("openInterest", 0)
            
            if ce_oi > max_ce_oi_i:
                max_ce_oi_i = ce_oi
                max_ce_strike_i = strike
            if pe_oi > max_pe_oi_i:
                max_pe_oi_i = pe_oi
                max_pe_strike_i = strike
                
        # Independent Call force (threshold 200)
        if total_ce_coi_i < -200:
            score_i += 1
            pos_reasons_i.append(f"Call Short Covering ({total_ce_coi_i})")
        elif total_ce_coi_i > 200:
            score_i -= 1
            neg_reasons_i.append(f"Call Writing ({total_ce_coi_i})")
            
        # Independent Put force (threshold 200)
        if total_pe_coi_i > 200:
            score_i += 1
            pos_reasons_i.append(f"Put Writing ({total_pe_coi_i})")
        elif total_pe_coi_i < -200:
            score_i -= 1
            neg_reasons_i.append(f"Put Unwinding ({total_pe_coi_i})")
            
        # OI Strike Breakout or Proximity Warning
        if max_ce_strike_i > 0:
            if price_i > max_ce_strike_i:
                score_i += 1
                pos_reasons_i.append(f"Price > Max CE Strike {max_ce_strike_i}")
            elif 0 < (max_ce_strike_i - price_i) <= (max_ce_strike_i * 0.005):
                score_i -= 1
                neg_reasons_i.append(f"Near Max CE Strike Resistance ({max_ce_strike_i})")

        if max_pe_strike_i > 0:
            if price_i < max_pe_strike_i:
                score_i -= 1
                neg_reasons_i.append(f"Price < Max PE Strike {max_pe_strike_i}")
            elif 0 < (price_i - max_pe_strike_i) <= (max_pe_strike_i * 0.005):
                score_i += 1
                pos_reasons_i.append(f"Near Max PE Strike Support ({max_pe_strike_i})")

        # 5. Futures Data (Max +/- 1)
        future_curr = snap.get("future_data", {}).get("lastPrice", 0)
        if future_curr and price_i > 0:
            if future_curr > price_i:
                score_i += 1
                pos_reasons_i.append("Futures Premium")
            elif future_curr < price_i:
                score_i -= 1
                neg_reasons_i.append("Futures Discount")

        # 6. Index Confluence Filter (Sectoral Index Matching)
        macro_val = snap.get("Stock_info", {}).get("macro") or snap.get("Stock_info", {}).get("sector") or ""
        index_name = map_sector_to_index(macro_val, symbol)
        
        index_pct = 0.0
        if index_data:
            index_pct = index_data.get(index_name, 0.0)

            # Apply confluence checks to final score
            if score_i > 0 and index_pct <= -0.2:
                score_i -= 1
                neg_reasons_i.append(f"Index Trend Conflict ({index_name}: {index_pct:+.2f}%)")
            elif score_i < 0 and index_pct >= 0.2:
                score_i += 1
                pos_reasons_i.append(f"Index Trend Conflict ({index_name}: {index_pct:+.2f}%)")
                
        return score_i, pos_reasons_i, neg_reasons_i

    # Calculate live score and reasons at the latest snapshot
    latest_score, latest_pos_reasons, latest_neg_reasons = get_score_for_index(len(existing_data) - 1)

    macro_str = existing_data[-1].get("Stock_info", {}).get("macro") or\
        existing_data[-1].get("Stock_info", {}).get("sector_data", {}).get("macro") or \
            existing_data[-1].get("Stock_info", {}).get("sector") or \
            existing_data[-1].get("Stock_info", {}).get("sector_data", {}).get("sector") or \
            existing_data[-1].get("Stock_info", {}).get("industry") or \
            "Unknown"

    sectoral_index = map_sector_to_index(macro_str, symbol)

    day_open_price = 0.0
    for snap in existing_data:
        op = safe_float(snap.get("Stock_info", {}).get("lastPrice", 0.0))
        if op > 0.0:
            day_open_price = op
            break

    # Calculate 15-Minute Opening Range
    orb_high = 0.0
    orb_low = float('inf')
    for snap in existing_data:
        ts_str = snap.get("records", {}).get("timestamp", "")
        match = re.search(r'(\d{2}:\d{2}:\d{2})', ts_str)
        if match:
            time_str = match.group(1)
            if time_str <= "09:30:00":
                lp = safe_float(snap.get("Stock_info", {}).get("lastPrice", 0.0))
                if lp > 0.0:
                    if lp > orb_high: orb_high = lp
                    if lp < orb_low: orb_low = lp
    if orb_low == float('inf'):
        orb_low = 0.0

    pdh = safe_float(existing_data[0].get("Stock_info", {}).get("prev_day", {}).get("CH_TRADE_HIGH_PRICE", 0.0))
    pdl = safe_float(existing_data[0].get("Stock_info", {}).get("prev_day", {}).get("CH_TRADE_LOW_PRICE", 0.0))

    daily_res = safe_float(daily_resistance)
    daily_sup = safe_float(daily_support)

    s1_time = ""
    s1_type = ""
    s2_time = ""
    s2_type = ""
    s3_time = ""
    s3_type = ""
    s4_time = ""
    s4_type = ""
    
    triggered_s1 = False
    triggered_s2 = False
    triggered_s3 = False
    triggered_s4 = False

    # Check strategies chronologically
    for i in range(len(existing_data)):
        snap = existing_data[i]
        close_price = safe_float(snap.get("Stock_info", {}).get("lastPrice", 0.0))
        timestamp = snap.get("records", {}).get("timestamp", "")
        if close_price <= 0.0:
            continue

        df_idx = len(historical_snapshots) + i
        score_at_i, _, _ = get_score_for_index(i)

        # --- S1: Structural S/R ---
        if not triggered_s1:
            s1_t_val = None
            if daily_res > 0.0 and day_open_price <= daily_res and close_price > daily_res:
                s1_t_val = "BREAKOUT"
            elif daily_sup > 0.0 and day_open_price >= daily_sup and close_price < daily_sup:
                s1_t_val = "BREAKDOWN"
            if s1_t_val:
                triggered_s1 = True
                s1_time = timestamp
                s1_type = f"{s1_t_val} ({score_at_i})"

        # --- S2: PDH/PDL ---
        if not triggered_s2:
            s2_t_val = None
            if pdh > 0.0 and day_open_price <= pdh and close_price > pdh:
                s2_t_val = "BREAKOUT"
            elif pdl > 0.0 and day_open_price >= pdl and close_price < pdl:
                s2_t_val = "BREAKDOWN"
            if s2_t_val:
                triggered_s2 = True
                s2_time = timestamp
                s2_type = f"{s2_t_val} ({score_at_i})"

        # --- S3: Last 15-Min Confirmation/Reversal ---
        if not triggered_s3 and (triggered_s1 or triggered_s2 or triggered_s4):
            try:
                current_ts_str = timestamp.strip()
                if len(current_ts_str) <= 8:
                    today_str = datetime.now().strftime("%d-%b-%Y")
                    current_time = datetime.strptime(f"{today_str} {current_ts_str}", "%d-%b-%Y %H:%M:%S")
                else:
                    current_time = datetime.strptime(current_ts_str, "%d-%b-%Y %H:%M:%S")
                
                # Get rolling 15m range from snapshots before index i
                high_15m, low_15m = get_rolling_15m_range(existing_data[:i+1], current_time)
                
                if high_15m > 0.0 and low_15m > 0.0:
                    s3_t_val = None
                    
                    is_bullish_breakout = False
                    if triggered_s1 and "BREAKOUT" in s1_type:
                        is_bullish_breakout = True
                    elif triggered_s2 and "BREAKOUT" in s2_type:
                        is_bullish_breakout = True
                    elif triggered_s4 and "BREAKOUT" in s4_type:
                        is_bullish_breakout = True
                        
                    is_bearish_breakdown = False
                    if triggered_s1 and "BREAKDOWN" in s1_type:
                        is_bearish_breakdown = True
                    elif triggered_s2 and "BREAKDOWN" in s2_type:
                        is_bearish_breakdown = True
                    elif triggered_s4 and "BREAKDOWN" in s4_type:
                        is_bearish_breakdown = True
                        
                    if is_bullish_breakout:
                        if close_price > high_15m:
                            s3_t_val = "CONTINUATION"
                        elif close_price < low_15m:
                            s3_t_val = "REVERSAL"
                    elif is_bearish_breakdown:
                        if close_price < low_15m:
                            s3_t_val = "CONTINUATION"
                        elif close_price > high_15m:
                            s3_t_val = "REVERSAL"
                            
                    if s3_t_val:
                        triggered_s3 = True
                        s3_time = timestamp
                        s3_type = f"{s3_t_val} ({score_at_i})"
            except Exception as s3_err:
                print(f"Error evaluating S3 rolling 15m: {s3_err}")

        # --- S4: Option OI Wall ---
        if not triggered_s4:
            records_data_i = snap.get("filtered", {}).get("data")
            if not records_data_i:
                records_data_i = snap.get("records", {}).get("data", [])
            max_ce_oi_i = 0
            max_ce_strike_i = 0.0
            max_pe_oi_i = 0
            max_pe_strike_i = 0.0
            for row in records_data_i:
                ce = row.get("CE") or {}
                pe = row.get("PE") or {}
                strike = safe_float(row.get("strikePrice", 0))
                ce_oi = safe_float(ce.get("openInterest", 0))
                pe_oi = safe_float(pe.get("openInterest", 0))
                if ce_oi > max_ce_oi_i:
                    max_ce_oi_i = ce_oi
                    max_ce_strike_i = strike
                if pe_oi > max_pe_oi_i:
                    max_pe_oi_i = pe_oi
                    max_pe_strike_i = strike

            s4_t_val = None
            if max_ce_strike_i > 0.0 and day_open_price <= max_ce_strike_i and close_price > max_ce_strike_i:
                s4_t_val = "BREAKOUT"
            elif max_pe_strike_i > 0.0 and day_open_price >= max_pe_strike_i and close_price < max_pe_strike_i:
                s4_t_val = "BREAKDOWN"
            if s4_t_val:
                triggered_s4 = True
                s4_time = timestamp
                s4_type = f"{s4_t_val} ({score_at_i})"

        pass

    # Dynamic Trend Classification based on the updated live score
    trend = "NEUTRAL"
    if latest_score >= 5:
        trend = "STRONG_UPTREND"
    elif latest_score <= -5:
        trend = "STRONG_DOWNTREND"
    elif latest_score >= 3:
        trend = "UPTREND"
    elif latest_score <= -3:
        trend = "DOWNTREND"

    # Options writing percentages calculations
    curr_snap = existing_data[-1]
    records_data_latest = curr_snap.get("filtered", {}).get("data")
    if not records_data_latest:
        records_data_latest = curr_snap.get("records", {}).get("data", [])
        
    total_ce_oi = 0
    total_pe_oi = 0
    total_ce_coi = 0
    total_pe_coi = 0
    
    for row in records_data_latest:
        ce = row.get("CE") or {}
        pe = row.get("PE") or {}
        total_ce_oi += ce.get("openInterest", 0)
        total_pe_oi += pe.get("openInterest", 0)
        total_ce_coi += ce.get("changeinOpenInterest", 0)
        total_pe_coi += pe.get("changeinOpenInterest", 0)
        
    ce_writing_pct = 0.0
    if total_ce_oi != 0 and (total_ce_oi - total_ce_coi) != 0:
        ce_writing_pct = (total_ce_coi / (total_ce_oi - total_ce_coi)) * 100

    pe_writing_pct = 0.0
    if total_pe_oi != 0 and (total_pe_oi - total_pe_coi) != 0:
        pe_writing_pct = (total_pe_coi / (total_pe_oi - total_pe_coi)) * 100

    # Get futures details
    future_curr = curr_snap.get("future_data", {}).get("lastPrice", 0)
    future_discount_pct = 0.0
    trading_premium_pct = 0.0
    if future_curr and latest_price > 0:
        if future_curr > latest_price:
            trading_premium_pct = ((future_curr - latest_price) / latest_price) * 100
        elif future_curr < latest_price:
            future_discount_pct = ((latest_price - future_curr) / latest_price) * 100
            
    # Calculate Suggested ATR-based Stop Loss and Target
    daily_atr = safe_float(sr_data.get(symbol, {}).get("ATR_14", 0))
    suggested_sl = 0.0
    suggested_target = 0.0
    
    if daily_atr > 0:
        if trend in ["UPTREND", "STRONG_UPTREND"]:
            suggested_sl = round(latest_price - (1.5 * daily_atr), 2)
            suggested_target = round(latest_price + (2.0 * daily_atr), 2)
        elif trend in ["DOWNTREND", "STRONG_DOWNTREND"]:
            suggested_sl = round(latest_price + (1.5 * daily_atr), 2)
            suggested_target = round(latest_price - (2.0 * daily_atr), 2)

    pos_str = ", ".join(latest_pos_reasons)
    neg_str = ", ".join(latest_neg_reasons)
    reasons_parts = []
    if pos_str:
        reasons_parts.append(f"Positive: {pos_str}")
    if neg_str:
        reasons_parts.append(f"Negative: {neg_str}")

    # Calculate VWAP Confirmation Status
    vwap_status = "Consolidated"
    if trend in ["STRONG_UPTREND", "UPTREND"]:
        if latest_price > latest_vwap:
            vwap_status = "Sustained (Bullish)"
        else:
            vwap_status = "Reverted (Bearish Cross)"
    elif trend in ["STRONG_DOWNTREND", "DOWNTREND"]:
        if latest_price < latest_vwap:
            vwap_status = "Sustained (Bearish)"
        else:
            vwap_status = "Reverted (Bullish Cross)"
    else:
        if latest_price > latest_vwap:
            vwap_status = "Above VWAP"
        elif latest_price < latest_vwap:
            vwap_status = "Below VWAP"

    return {
        "symbol": symbol,
        "macro": sectoral_index,
        "trend": trend,
        "score": latest_score,
        "latest_price": latest_price,
        "intraday_change_pct": round(price_change_pct, 2),
        "pre_open_gap_pct": pre_open_gap_pct,
        "pre_market_ffm": pre_market_ffm,
        "pre_market_fquantity": pre_market_fquantity,
        "daily_rsi": daily_rsi,
        "daily_adx": daily_adx,
        "daily_atr": daily_atr,
        "daily_macd": daily_macd,
        "future_discount_pct": round(future_discount_pct, 2),
        "trading_premium_pct": round(trading_premium_pct, 2),
        "call_writing_pct": round(ce_writing_pct, 2),
        "put_writing_pct": round(pe_writing_pct, 2),
        "s1_time": s1_time,
        "s1_type": s1_type,
        "s2_time": s2_time,
        "s2_type": s2_type,
        "s3_time": s3_time,
        "s3_type": s3_type,
        "s4_time": s4_time,
        "s4_type": s4_type,
        "reason": " | ".join(reasons_parts) if reasons_parts else "None",
        "positive_reasons": latest_pos_reasons,
        "negative_reasons": latest_neg_reasons,
        "suggested_sl": suggested_sl,
        "suggested_target": suggested_target,
        "timestamp": latest["timestamp"] or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "ce_coi": int(total_ce_coi),
        "pe_coi": int(total_pe_coi),
        "vwap": float(latest_vwap),
        "vwap_status": vwap_status,
        "rsi_5m": latest_rsi,
        
        # Planned 5m
        "ema_9_5m": round(float(latest.get('EMA_9', latest_price)), 2),
        "ema_21_5m": round(float(latest.get('EMA_21', latest_price)), 2),
        "ema_50_5m": round(float(latest.get('EMA_50', latest_price)), 2),
        "ema_200_5m": round(float(latest.get('EMA_200', latest_price)), 2),
        "macd_5m": round(float(latest.get('MACD_12_26_9', 0.0)), 2),
        "macd_signal_5m": round(float(latest.get('MACDs_12_26_9', 0.0)), 2),
        "macd_hist_5m": round(float(latest.get('MACDh_12_26_9', 0.0)), 2),
        "bb_upper_5m": round(float(latest.get('BBU_20_2.0', latest_price)), 2),
        "bb_middle_5m": round(float(latest.get('BBM_20_2.0', latest_price)), 2),
        "bb_lower_5m": round(float(latest.get('BBL_20_2.0', latest_price)), 2),
        "ichimoku_tenkan_5m": round(float(latest.get('tenkan', latest_price)), 2),
        "ichimoku_kijun_5m": round(float(latest.get('kijun', latest_price)), 2),
        "supertrend_5m": round(float(latest.get('SUPERT_10_3.0', latest_price)), 2),
        "supertrend_dir_5m": int(latest.get('SUPERTd_10_3.0', 1)),
        "vwap_upper_band_5m": round(float(latest.get('vwap_upper', latest_price)), 2),
        "vwap_lower_band_5m": round(float(latest.get('vwap_lower', latest_price)), 2),
        "stoch_rsi_k_5m": round(float(latest.get('STOCHRSIk_14_14_3_3', 50.0)), 2),
        "stoch_rsi_d_5m": round(float(latest.get('STOCHRSId_14_14_3_3', 50.0)), 2),
        
        # Advanced 5m
        "adx_5m": round(float(latest.get('ADX_14', 0.0)), 2),
        "plus_di_5m": round(float(latest.get('DMP_14', 0.0)), 2),
        "minus_di_5m": round(float(latest.get('DMN_14', 0.0)), 2),
        "rvol_5m": round(float(latest.get('rvol', 1.0)), 2),
        "cmf_5m": round(float(latest.get('CMF_20', 0.0)), 2),
        "mfi_5m": round(float(latest.get('MFI_14', 50.0)), 2),
        "bb_width_5m": round(float(latest.get('bb_width', 0.0)), 4),
        "atr_5m": round(float(latest.get('ATRr_14', 0.0)), 2),
        "orb_high_15m": round(orb_high, 2),
        "orb_low_15m": round(orb_low, 2),
        "pcr_5m": round(total_pe_oi / total_ce_oi, 2) if total_ce_oi > 0 else 0.0
    }


def momentum_worker_loop(data_queue, base_folder, shared_nse_list=None, loop=None):
    """
    Background worker that continuously reads from the data_queue
    and predicts momentum using macro and intraday context.
    """
    print("🚀 Momentum Worker thread started (Advanced Engine).")
    
    detected_momentum_cache = {}
    processed_count = 0
    
    sr_cache = {}
    pre_open_cache = {}
    last_sr_load = 0
    
    written_momentum_signatures = set()
    historical_cache = {}  # In-memory cache for 21-day historical intraday snapshots
    last_loaded_date = None
    
    if shared_nse_list is not None:
        nseList = shared_nse_list
    else:
        nseList = OptionsStockList()
    
    while True:
        try:
            item = data_queue.get()
            if item is None:
                break
                
            symbol = item["symbol"]
            existing_data = item["existing_data"]
            _date = item["date"]
            index_data = item.get("index_data")
            
            # Reload sr.json every 5 minutes
            now = time.time()
            if now - last_sr_load > 300:
                sr_cache = load_sr_data(base_folder, _date)
                pre_open_cache = load_pre_open_data(base_folder, _date)
                last_sr_load = now
                
            # Upsert StockMetadata to DB
            save_metadata_to_db(symbol, existing_data[-1].get("Stock_info", {}).get("macro") or existing_data[-1].get("Stock_info", {}).get("sector") or "Unknown", sr_cache.get(symbol, {}))
                
            current_date_str = str(_date)
            if current_date_str != last_loaded_date:
                written_momentum_signatures = load_existing_signatures_from_db(current_date_str)
                historical_cache = {}  # Clear historical cache on calendar date transitions
                last_loaded_date = current_date_str

            cache_key = f"{_date}_{symbol}"
            if cache_key not in detected_momentum_cache:
                detected_momentum_cache[cache_key] = {
                    "last_processed_idx": -1,
                    "prev_trend": None,
                    "breakouts": set()
                }
                
            cache_entry = detected_momentum_cache[cache_key]
            
            # Fetch historical snapshots from in-memory cache if available to prevent massive disk read overhead
            if symbol not in historical_cache:
                historical_cache[symbol] = load_historical_intraday_data(symbol, base_folder, _date, days_to_lookback=21)
            historical_snapshots = historical_cache[symbol]
            
            # Chronological processing of all new snapshots in existing_data
            start_idx = cache_entry["last_processed_idx"] + 1
            for idx in range(start_idx, len(existing_data)):
                # Note: raw snapshot is already saved to DB in process_symbol during fetch round, so it is skipped here.
                
                sub_data = existing_data[:idx+1]
                result = analyze_momentum(symbol, sub_data, sr_cache, historical_snapshots, pre_open_cache, index_data, 0.0)
                
                if result:
                    # Update database snapshot with calculated indicators
                    try:
                        db_sess = get_db_session()
                        db_snap = db_sess.query(IntradaySnapshot).filter_by(
                            symbol=symbol,
                            timestamp=result["timestamp"]
                        ).first()
                        if db_snap:
                            db_snap.rsi_5m = result.get("rsi_5m")
                            db_snap.ema_9_5m = result.get("ema_9_5m")
                            db_snap.ema_21_5m = result.get("ema_21_5m")
                            db_snap.ema_50_5m = result.get("ema_50_5m")
                            db_snap.ema_200_5m = result.get("ema_200_5m")
                            db_snap.macd_5m = result.get("macd_5m")
                            db_snap.macd_signal_5m = result.get("macd_signal_5m")
                            db_snap.macd_hist_5m = result.get("macd_hist_5m")
                            db_snap.bb_upper_5m = result.get("bb_upper_5m")
                            db_snap.bb_middle_5m = result.get("bb_middle_5m")
                            db_snap.bb_lower_5m = result.get("bb_lower_5m")
                            db_snap.ichimoku_tenkan_5m = result.get("ichimoku_tenkan_5m")
                            db_snap.ichimoku_kijun_5m = result.get("ichimoku_kijun_5m")
                            db_snap.supertrend_5m = result.get("supertrend_5m")
                            db_snap.supertrend_dir_5m = result.get("supertrend_dir_5m")
                            db_snap.vwap_upper_band_5m = result.get("vwap_upper_band_5m")
                            db_snap.vwap_lower_band_5m = result.get("vwap_lower_band_5m")
                            db_snap.stoch_rsi_k_5m = result.get("stoch_rsi_k_5m")
                            db_snap.stoch_rsi_d_5m = result.get("stoch_rsi_d_5m")
                            
                            # Advanced 5m
                            db_snap.adx_5m = result.get("adx_5m")
                            db_snap.plus_di_5m = result.get("plus_di_5m")
                            db_snap.minus_di_5m = result.get("minus_di_5m")
                            db_snap.rvol_5m = result.get("rvol_5m")
                            db_snap.cmf_5m = result.get("cmf_5m")
                            db_snap.mfi_5m = result.get("mfi_5m")
                            db_snap.bb_width_5m = result.get("bb_width_5m")
                            db_snap.atr_5m = result.get("atr_5m")
                            db_snap.orb_high_15m = result.get("orb_high_15m")
                            db_snap.orb_low_15m = result.get("orb_low_15m")
                            db_snap.pcr_5m = result.get("pcr_5m")
                            
                            db_sess.commit()
                    except Exception as rsi_err:
                        print(f"⚠️ Error persisting indicators to snapshot for {symbol}: {rsi_err}")
                        db_sess.rollback()
                    finally:
                        db_sess.close()

                    processed_count += 1
                    if processed_count % 50 == 0:
                        print(f"[{datetime.now().strftime('%H:%M:%S')}] ⚙️ Momentum Worker alive. Analyzed {processed_count} symbol updates. Last Score: {result['score']}")
                        
                    sig = (symbol, result["timestamp"])
                    
                    # Check 1: Trend Change
                    trend_changed = False
                    current_trend = result["trend"]
                    if cache_entry["prev_trend"] != current_trend:
                        trend_changed = True
                        cache_entry["prev_trend"] = current_trend

                    # Check 2: Breakouts
                    new_breakout_detected = False
                    newly_triggered_strats = []
                    
                    # Helper to check if this stock has had any S1, S2, or S4 breakout today
                    def check_has_breakout():
                        if any(b[0] in ["S1", "S2", "S4"] for b in cache_entry["breakouts"]):
                            return True
                        if any(s.startswith("S1:") or s.startswith("S2:") or s.startswith("S4:") for s in newly_triggered_strats):
                            return True
                        return False

                    strategies = [
                        ("S1", "s1_time", "s1_type"),
                        ("S2", "s2_time", "s2_type"),
                        ("S3", "s3_time", "s3_type"),
                        ("S4", "s4_time", "s4_type")
                    ]

                    for strat_name, time_key, type_key in strategies:
                        strat_time = result.get(time_key, "")
                        strat_type = result.get(type_key, "")
                        if strat_time:
                            is_valid = False
                            if strat_name in ["S1", "S2", "S4"]:
                                if any(x in strat_type for x in ["BREAKOUT", "BREAKDOWN"]):
                                    is_valid = True
                            elif strat_name == "S3":
                                # S3 CONTINUATION and REVERSAL trigger ONLY if there is already an S1, S2, or S4 breakout today
                                if any(x in strat_type for x in ["CONTINUATION", "REVERSAL"]) and check_has_breakout():
                                    is_valid = True
                                
                            if is_valid:
                                strat_event = (strat_name, strat_time)
                                if strat_event not in cache_entry["breakouts"]:
                                    new_breakout_detected = True
                                    newly_triggered_strats.append(f"{strat_name}: {strat_type} at {strat_time}")
                                    cache_entry["breakouts"].add(strat_event)

                    # Check 3: Trend Change for breakout stocks
                    if trend_changed and check_has_breakout():
                        newly_triggered_strats.append(f"Trend: {current_trend} at {result['timestamp']}")
                        new_breakout_detected = True

                    # Write only if a new breakout strategy was detected in this snapshot
                    if new_breakout_detected:
                        if sig not in written_momentum_signatures:
                            # 🔹 ON-DEMAND LIVE FUTURES FETCH FOR CONFIRMATION
                            future_discount_pct = 0.0
                            trading_premium_pct = 0.0
                            future_curr = 0.0
                            
                            try:
                                if nseList:
                                    live_fut = nseList.get_live_futures_data(symbol) or {}
                                    future_curr = safe_float(live_fut.get("lastPrice", 0.0))
                            except Exception as fut_err:
                                print(f"⚠️ Failed to fetch live futures: {fut_err}")
                                
                            latest_price = result["latest_price"]
                            if future_curr > 0.0 and latest_price > 0.0:
                                if future_curr > latest_price:
                                    trading_premium_pct = ((future_curr - latest_price) / latest_price) * 100
                                    # Adjust score and reasons
                                    result["score"] += 1
                                    if "positive_reasons" in result:
                                        if "Futures Premium" not in result["positive_reasons"]:
                                            result["positive_reasons"].append("Futures Premium")
                                    else:
                                        result["positive_reasons"] = ["Futures Premium"]
                                elif future_curr < latest_price:
                                    future_discount_pct = ((latest_price - future_curr) / latest_price) * 100
                                    # Adjust score and reasons
                                    result["score"] -= 1
                                    if "negative_reasons" in result:
                                        if "Futures Discount" not in result["negative_reasons"]:
                                            result["negative_reasons"].append("Futures Discount")
                                    else:
                                        result["negative_reasons"] = ["Futures Discount"]
                                        
                            result["future_discount_pct"] = future_discount_pct
                            result["trading_premium_pct"] = trading_premium_pct
                            
                            # Reconstruct result["reason"] using the updated lists
                            pos_str = ", ".join(result.get("positive_reasons", []))
                            neg_str = ", ".join(result.get("negative_reasons", []))
                            reasons_parts = []
                            if pos_str:
                                reasons_parts.append(f"Positive: {pos_str}")
                            if neg_str:
                                reasons_parts.append(f"Negative: {neg_str}")
                            result["reason"] = " | ".join(reasons_parts) if reasons_parts else "None"

                            try:
                                # Save breakout to database
                                save_breakout_to_db(symbol, result, newly_triggered_strats, future_discount_pct, trading_premium_pct)
                                
                                # Save breakout to CSV
                                try:
                                    csv_folder = os.path.join(base_folder, current_date_str)
                                    os.makedirs(csv_folder, exist_ok=True)
                                    csv_file_path = os.path.join(csv_folder, "momentum_stocks.csv")
                                    write_header = not os.path.exists(csv_file_path)
                                    
                                    row_data = {
                                        "Date": current_date_str,
                                        "Timestamp": result["timestamp"],
                                        "Symbol": result["symbol"],
                                        "Macro": result.get("macro", "Unknown"),
                                        "Latest_Price": result["latest_price"],
                                        "Intraday_Change_%": result["intraday_change_pct"],
                                        "PreOpen_Gap_%": result.get("pre_open_gap_pct", 0),
                                        "pre_market_ffm": result.get("pre_market_ffm", 0.0),
                                        "pre_market_fquantity": result.get("pre_market_fquantity", 0.0),
                                        "Daily_RSI": result["daily_rsi"],
                                        "Daily_ADX": result["daily_adx"],
                                        "Daily_ATR": result["daily_atr"],
                                        "Daily_MACD": result["daily_macd"],
                                        "Future_Discount_%": round(future_discount_pct, 2),
                                        "Trading_Premium_%": round(trading_premium_pct, 2),
                                        "Call_Writing_%": result.get("call_writing_pct", 0),
                                        "Put_Writing_%": result.get("put_writing_pct", 0),
                                        "Trend": result["trend"],
                                        "Score": result["score"],
                                        "Suggested_SL": result.get("suggested_sl", 0.0),
                                        "Suggested_Target": result.get("suggested_target", 0.0),
                                        "PDH/PDL Type": result.get("s2_type", ""),
                                        "PDH/PDL Time": result.get("s2_time", ""),
                                        "Structural S/R Type": result.get("s1_type", ""),
                                        "Structural S/R Time": result.get("s1_time", ""),
                                        "Option OI Wall Type": result.get("s4_type", ""),
                                        "Option OI Wall Time": result.get("s4_time", ""),
                                        "Last 15-Min Conf Type": result.get("s3_type", ""),
                                        "Last 15-Min Conf Time": result.get("s3_time", ""),
                                        "Reason": result["reason"],
                                        "Call_OI_Change": int(result.get("ce_coi", 0)),
                                        "Put_OI_Change": int(result.get("pe_coi", 0)),
                                        "5m_VWAP": float(result.get("vwap", 0.0)),
                                        "VWAP_Status": str(result.get("vwap_status", "Consolidated"))
                                    }
                                    
                                    with open(csv_file_path, "a", newline="", encoding="utf-8") as csvfile:
                                        writer = csv.DictWriter(csvfile, fieldnames=row_data.keys())
                                        if write_header:
                                            writer.writeheader()
                                        writer.writerow(row_data)
                                except Exception as csv_err:
                                    print(f"Error writing to momentum_stocks.csv: {csv_err}")

                                written_momentum_signatures.add(sig)
                                
                                # Format dynamic console message
                                triggers = []
                                if newly_triggered_strats:
                                    triggers.append(f"Breakouts: {', '.join(newly_triggered_strats)}")
                                if trend_changed:
                                    triggers.append(f"Trend Changed to: {current_trend}")
                                    
                                print(f"\n[{datetime.now().strftime('%H:%M:%S')}] 🔥 SIGNAL DETECTED: {symbol} ({' | '.join(triggers)}) 🔥\nReason: {result['reason']}\nSuggested SL: {result.get('suggested_sl')} | Target: {result.get('suggested_target')}\n")
                                
                                # Broadcast to WebSocket clients
                                ws_payload = {
                                    "event": "new_breakout",
                                    "data": {
                                        "symbol": symbol,
                                        "timestamp": result["timestamp"],
                                        "latest_price": result["latest_price"],
                                        "trend": result["trend"],
                                        "score": result["score"],
                                        "reasons": result["reason"],
                                        "suggested_sl": result.get("suggested_sl", 0.0),
                                        "suggested_target": result.get("suggested_target", 0.0),
                                        "future_discount_pct": round(future_discount_pct, 2),
                                        "trading_premium_pct": round(trading_premium_pct, 2),
                                        "triggers": triggers,
                                        "ce_coi": int(result.get("ce_coi", 0)),
                                        "pe_coi": int(result.get("pe_coi", 0)),
                                        "vwap": float(result.get("vwap", 0.0)),
                                        "vwap_status": str(result.get("vwap_status", "Consolidated"))
                                    }
                                }
                                # Broadcast to WebSocket clients only for the latest live snapshot
                                if loop is not None and idx == len(existing_data) - 1:
                                    broadcast_signal_from_thread(loop, ws_payload)
                            except Exception as db_err:
                                print(f"Error recording breakout in DB: {db_err}")
                
                cache_entry["last_processed_idx"] = idx
            
            time.sleep(1.5)
            data_queue.task_done()
            
        except Exception as e:
            print(f"Error in Momentum Worker: {e}")
            time.sleep(1)
if __name__ == "__main__":
    from queue import Queue

    q = Queue()
    base_folder = "data"

    momentum_worker_loop(q, base_folder)