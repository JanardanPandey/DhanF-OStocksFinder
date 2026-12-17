import time
import os
import sys
import json
import pandas as pd
from datetime import datetime, timedelta
from database import get_db_session
from models import MarketOISpurtSnapshot, MarketContractSpurtSnapshot, OneWayMomentumSignal, IntradaySnapshot, StockMetadata
from websocket_manager import broadcast_signal_from_thread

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

def safe_float(val, default=0.0):
    try:
        if val is None or str(val).strip() == "":
            return default
        return float(val)
    except (ValueError, TypeError):
        return default

import queue

spurts_queue = queue.Queue()

CONGLOMERATE_SYMBOLS = {
    "ADANIPORTS", "ADANIENT", "AMBUJACEM", "ACC",
    "ABCAPITAL", "ABFRL", "GRASIM", "HINDALCO", "ULTRACEMCO"
}

def spurts_scoring_worker_loop(spurts_queue, nse_list=None, loop=None):
    print("🚀 Spurts Scoring Worker thread started (Asynchronous Engine).")
    while True:
        try:
            item = spurts_queue.get()
            if item is None:
                break
            
            timestamp = item["timestamp"]
            underlying_data = item["underlying_data"]
            category_map = item["category_map"]
            
            # Restrict scanning to >= 09:30:00 AM
            try:
                time_part = timestamp.split()[1] if len(timestamp.split()) > 1 else ""
                if time_part:
                    h, m, sec = map(int, time_part.split(':'))
                    total_secs = h * 3600 + m * 60 + sec
                    if total_secs < 9.5 * 3600:  # Before 9:30 AM
                        print(f"⏰ Skipping signal generation for snapshot {timestamp} before 09:30 AM.")
                        continue
            except Exception as e:
                print(f"⚠️ Error checking timestamp time: {e}")
                
            db = get_db_session()
            try:
                # 1. Sort underlyings by turnover value descending for Liquidity Rank
                underlying_sorted = sorted(underlying_data, key=lambda x: safe_float(x.get("total", 0.0)), reverse=True)
                symbol_rank = {item.get("symbol", "").upper().strip(): idx for idx, item in enumerate(underlying_sorted)}
                
                # Retrieve date string from timestamp to load correct pre-open data
                base_folder = os.getenv("BASE_FOLDER", "C:\\Users\\jp\\Desktop\\MomentumStocksFiner")
                _date = datetime.now().strftime("%Y-%m-%d")
                try:
                    dt = datetime.strptime(timestamp, "%d-%b-%Y %H:%M:%S")
                    _date = dt.strftime("%Y-%m-%d")
                except Exception:
                    pass
                
                pre_open_cache = load_pre_open_data(base_folder, _date)
                
                signals_count = 0
                for idx, stock in enumerate(underlying_data):
                    symbol = stock.get("symbol", "").upper().strip()
                    if "NIFTY" in symbol:
                        continue
                    oi_spurt_pct = safe_float(stock.get("avgInOI", 0.0))
                    spot_price = safe_float(stock.get("underlyingValue", 0.0))
                    total_value = safe_float(stock.get("total", 0.0))
                    
                    # Fetch daily ATR from StockMetadata
                    meta = db.query(StockMetadata).filter(StockMetadata.symbol == symbol).first()
                    atr = safe_float(meta.daily_atr) if meta else 0.0
                    
                    # Query latest intraday snapshot for this stock to get VWAP, Open, and cumulative Volume till time
                    snap = db.query(IntradaySnapshot).filter(
                        IntradaySnapshot.symbol == symbol
                    ).order_by(IntradaySnapshot.id.desc()).first()
                    
                    volume = int(snap.volume) if snap and snap.volume else int(stock.get("volume", 0))
                    
                    score = 0.0
                    reasons = []
                    
                    # A. OI Spurt points (Max 3 pts)
                    if oi_spurt_pct >= 10.0:
                           score += 3.0
                           reasons.append(f"OI Spurt +{oi_spurt_pct:.1f}%")
                    elif oi_spurt_pct >= 5.0:
                           score += 2.0
                           reasons.append(f"OI Spurt +{oi_spurt_pct:.1f}%")
                    elif oi_spurt_pct >= 2.0:
                           score += 1.0
                           reasons.append(f"OI Spurt +{oi_spurt_pct:.1f}%")
                           
                    # B. Liquidity Points (Max 2 pts)
                    rank = symbol_rank.get(symbol, 999)
                    if rank < 30:
                        score += 2.0
                        reasons.append("Top 30 Liquidity")
                    elif rank < 60:
                        score += 1.0
                        reasons.append("Top 60 Liquidity")
                        
                    # C. Price trend confirmation (Max 3 pts)
                    direction = "NEUTRAL"
                    vwap = 0.0
                    vwap_status = "Consolidated"
                    
                    if snap:
                        vwap = safe_float(snap.vwap)
                        open_price = safe_float(snap.open)
                        prev_close = safe_float(snap.prev_close)
                        
                        atr_pct = (atr / prev_close * 100) if (prev_close > 0 and atr > 0) else 0.0
                        min_return_req = max(0.80, 0.30 * atr_pct)
                        
                        if spot_price > 0.0:
                            return_from_open = (spot_price - open_price) / open_price * 100 if open_price > 0 else 0.0
                            if spot_price > vwap and spot_price > open_price and spot_price > prev_close and return_from_open >= min_return_req:
                                direction = "BULLISH"
                                score += 3.0
                                reasons.append(f"Price ₹{spot_price:.2f} above VWAP (₹{vwap:.2f}) and Open (₹{open_price:.2f}) with momentum ({return_from_open:+.2f}%)")
                            elif spot_price < vwap and spot_price < open_price and spot_price < prev_close and return_from_open <= -min_return_req:
                                direction = "BEARISH"
                                score += 3.0
                                reasons.append(f"Price ₹{spot_price:.2f} below VWAP (₹{vwap:.2f}) and Open (₹{open_price:.2f}) with momentum ({return_from_open:+.2f}%)")
                                
                    # D. Option force points (Max 2 pts)
                    if direction == "BULLISH":
                        bullish_count = 0
                        # Call covering
                        for c in category_map.get("Slide-in-OI-Rise", []):
                            if c.get("symbol", "").upper().strip() == symbol and c.get("optionType") == "Call":
                                bullish_count += 1
                        # Put writing or Call buying
                        for c in category_map.get("Rise-in-OI-Rise", []):
                            if c.get("symbol", "").upper().strip() == symbol and c.get("optionType") == "Call":
                                bullish_count += 1
                        for c in category_map.get("Rise-in-OI-Slide", []):
                            if c.get("symbol", "").upper().strip() == symbol and c.get("optionType") == "Put":
                                bullish_count += 1
                                
                        if bullish_count >= 2:
                            score += 2.0
                            reasons.append(f"Strong Call Squeeze/Put Support (Rating: {bullish_count})")
                        elif bullish_count >= 1:
                            score += 1.0
                            reasons.append(f"Mild Call Squeeze/Put Support (Rating: {bullish_count})")
                            
                    elif direction == "BEARISH":
                        bearish_count = 0
                        # Put covering or Put buying
                        for c in category_map.get("Slide-in-OI-Rise", []):
                            if c.get("symbol", "").upper().strip() == symbol and c.get("optionType") == "Put":
                                bearish_count += 1
                        for c in category_map.get("Rise-in-OI-Rise", []):
                            if c.get("symbol", "").upper().strip() == symbol and c.get("optionType") == "Put":
                                bearish_count += 1
                        # Call writing
                        for c in category_map.get("Rise-in-OI-Slide", []):
                            if c.get("symbol", "").upper().strip() == symbol and c.get("optionType") == "Call":
                                bearish_count += 1
                                
                        if bearish_count >= 2:
                            score += 2.0
                            reasons.append(f"Strong Put Squeeze/Call Writing resistance (Rating: {bearish_count})")
                        elif bearish_count >= 1:
                            score += 1.0
                            reasons.append(f"Mild Put Squeeze/Call Writing resistance (Rating: {bearish_count})")
                            
                    # E. Morning Confirmation Points (Max 4 pts)
                    pre_open_gap = 0.0
                    pre_open_value = 0.0
                    volume_breakout_ratio = 0.0
                    is_52wk_high = False
                    market_breadth_ratio = 0.0

                    # 1. Pre-open Gap & Value
                    if pre_open_cache and symbol in pre_open_cache:
                        sym_data = pre_open_cache[symbol]
                        pre_open_gap = safe_float(sym_data.get("%CHNG", 0.0))
                        val_str = str(sym_data.get("VALUE", "0")).replace(",", "")
                        pre_open_value = safe_float(val_str)
                        
                    # 2. Volume Breakout Ratio
                    if nse_list and hasattr(nse_list, "latest_volume_gainers"):
                        vg_info = nse_list.latest_volume_gainers.get(symbol)
                        if vg_info:
                            volume_breakout_ratio = max(
                                safe_float(vg_info.get("week1volChange")),
                                safe_float(vg_info.get("week2volChange"))
                            )
                            
                    # 3. 52-Week High Breakout
                    if nse_list and hasattr(nse_list, "latest_52week_highs"):
                        is_52wk_high = symbol in nse_list.latest_52week_highs
                        
                    # 4. Market Breadth Ratio
                    if nse_list and hasattr(nse_list, "latest_market_breadth"):
                        mb = nse_list.latest_market_breadth
                        mb_total = mb.get("total", 0)
                        if mb_total > 0:
                            market_breadth_ratio = mb.get("advances", 0) / mb_total

                    morning_points = 0.0
                    morning_rules_checked = 0
                    
                    # Rule M2: Volume Breakout
                    if volume_breakout_ratio >= 2.0:
                        morning_points += 1.0
                        reasons.append(f"Volume Breakout ({volume_breakout_ratio:.1f}x)")
                        morning_rules_checked += 1
                    elif volume_breakout_ratio >= 1.2:
                        morning_points += 0.5
                        reasons.append(f"Mild Vol Breakout ({volume_breakout_ratio:.1f}x)")
                        morning_rules_checked += 1
                    elif volume_breakout_ratio > 0.0:
                        morning_rules_checked += 1

                    score += morning_points
                    
                    # E. Technical indicators rank confirmation
                    tech_indicator_rank = "N/A"
                    tech_score_ratio = "N/A"
                    if snap and meta:
                        has_daily_pivots = meta.daily_pivot_pp > 0.0
                        has_intraday_indicators = snap.rsi_5m is not None
                        
                        if has_daily_pivots or has_intraday_indicators:
                            bullish_rules = 0
                            bearish_rules = 0
                            total_checked_rules = 0
                            
                            # Rule 1: Daily Pivot PP
                            if meta.daily_pivot_pp is not None and meta.daily_pivot_pp > 0.0:
                                total_checked_rules += 1
                                if spot_price > meta.daily_pivot_pp:
                                    bullish_rules += 1
                                elif spot_price < meta.daily_pivot_pp:
                                    bearish_rules += 1
                                    
                            # Rule 2: Daily Supertrend
                            if meta.daily_supertrend is not None and meta.daily_supertrend > 0.0 and meta.daily_supertrend_dir is not None:
                                total_checked_rules += 1
                                if meta.daily_supertrend_dir == 1:
                                    bullish_rules += 1
                                elif meta.daily_supertrend_dir == -1:
                                    bearish_rules += 1
                                    
                            # Rule 3: 5m EMA Cross
                            if snap.ema_9_5m is not None and snap.ema_21_5m is not None:
                                total_checked_rules += 1
                                if snap.ema_9_5m > snap.ema_21_5m:
                                    bullish_rules += 1
                                elif snap.ema_9_5m < snap.ema_21_5m:
                                    bearish_rules += 1
                                    
                            # Rule 4: Daily EMA 21
                            if meta.daily_ema_21 is not None and meta.daily_ema_21 > 0.0:
                                total_checked_rules += 1
                                if spot_price > meta.daily_ema_21:
                                    bullish_rules += 1
                                elif spot_price < meta.daily_ema_21:
                                    bearish_rules += 1

                            # Rule 5: Daily Bollinger Band Middle (Basis)
                            if meta.daily_bb_middle is not None and meta.daily_bb_middle > 0.0:
                                total_checked_rules += 1
                                if spot_price > meta.daily_bb_middle:
                                    bullish_rules += 1
                                elif spot_price < meta.daily_bb_middle:
                                    bearish_rules += 1

                            # Rule 6: 5m Bollinger Band Middle (Basis)
                            if snap.bb_middle_5m is not None and snap.bb_middle_5m > 0.0:
                                total_checked_rules += 1
                                if spot_price > snap.bb_middle_5m:
                                    bullish_rules += 1
                                elif spot_price < snap.bb_middle_5m:
                                    bearish_rules += 1

                            # Rule 7: 5m Bollinger Band Upper/Lower Breakout
                            if direction == "BULLISH":
                                if snap.bb_upper_5m is not None and snap.bb_upper_5m > 0.0:
                                    total_checked_rules += 1
                                    if spot_price > snap.bb_upper_5m:
                                        bullish_rules += 1
                            elif direction == "BEARISH":
                                if snap.bb_lower_5m is not None and snap.bb_lower_5m > 0.0:
                                    total_checked_rules += 1
                                    if spot_price < snap.bb_lower_5m:
                                        bearish_rules += 1

                            # Rule 8: 15m Opening Range Breakout (ORB)
                            if direction == "BULLISH":
                                if snap.orb_high_15m is not None and snap.orb_high_15m > 0.0:
                                    total_checked_rules += 1
                                    if spot_price > snap.orb_high_15m:
                                        bullish_rules += 1
                            elif direction == "BEARISH":
                                if snap.orb_low_15m is not None and snap.orb_low_15m > 0.0:
                                    total_checked_rules += 1
                                    if spot_price < snap.orb_low_15m:
                                        bearish_rules += 1

                            # Rule 9: 5m ADX & DMI Trend Strength
                            if snap.adx_5m is not None and snap.plus_di_5m is not None and snap.minus_di_5m is not None:
                                total_checked_rules += 1
                                if direction == "BULLISH":
                                    if snap.plus_di_5m > snap.minus_di_5m and snap.adx_5m > 20.0:
                                        bullish_rules += 1
                                elif direction == "BEARISH":
                                    if snap.minus_di_5m > snap.plus_di_5m and snap.adx_5m > 20.0:
                                        bearish_rules += 1

                            # Rule 10: 5m Relative Volume (RVOL) Confirmation
                            if snap.rvol_5m is not None and snap.rvol_5m > 0.0:
                                total_checked_rules += 1
                                if snap.rvol_5m > 1.5:
                                    if direction == "BULLISH":
                                        bullish_rules += 1
                                    elif direction == "BEARISH":
                                        bearish_rules += 1

                            # Rule 11: 5m Money Flow (CMF)
                            if snap.cmf_5m is not None:
                                total_checked_rules += 1
                                if direction == "BULLISH" and snap.cmf_5m > 0.0:
                                    bullish_rules += 1
                                elif direction == "BEARISH" and snap.cmf_5m < 0.0:
                                    bearish_rules += 1

                            # Rule 12: 5m Moving Average Stack
                            if snap.ema_9_5m is not None and snap.ema_21_5m is not None and snap.ema_50_5m is not None:
                                total_checked_rules += 1
                                if direction == "BULLISH":
                                    if snap.ema_9_5m > snap.ema_21_5m and snap.ema_21_5m > snap.ema_50_5m:
                                        bullish_rules += 1
                                elif direction == "BEARISH":
                                    if snap.ema_9_5m < snap.ema_21_5m and snap.ema_21_5m < snap.ema_50_5m:
                                        bearish_rules += 1

                            if total_checked_rules > 0:
                                ratio = 0.0
                                if direction == "BULLISH":
                                    ratio = bullish_rules / total_checked_rules
                                    tech_indicator_rank = f"Bullish ({bullish_rules}/{total_checked_rules})"
                                elif direction == "BEARISH":
                                    ratio = bearish_rules / total_checked_rules
                                    tech_indicator_rank = f"Bearish ({bearish_rules}/{total_checked_rules})"
                                else:
                                    tech_indicator_rank = f"Neutral ({bullish_rules}/{total_checked_rules})"
                                    
                                if direction != "NEUTRAL":
                                    if ratio >= 0.70:
                                        score += 1.0
                                        reasons.append(f"Strong Tech Indicators ({ratio*100:.0f}%)")
                                    elif ratio >= 0.50:
                                        score += 0.5
                                        reasons.append(f"Moderate Tech Indicators ({ratio*100:.0f}%)")
                                        
                                tech_score_ratio = f"{int(score)}/{10 + morning_rules_checked}"
                            else:
                                tech_indicator_rank = "N/A"
                                tech_score_ratio = f"{int(score)}/{10 + morning_rules_checked}"

                    # F. Trigger signal if score >= 6.5 (5.0 for Conglomerates)
                    score_threshold = 5.0 if symbol in CONGLOMERATE_SYMBOLS else 6.5
                    if score >= score_threshold:
                        # Apply market breadth filter
                        if market_breadth_ratio > 0.0:
                            if direction == "BEARISH" and market_breadth_ratio >= 0.60:
                                print(f"🚫 Blocking BEARISH signal for {symbol} due to strong market breadth ({market_breadth_ratio:.2f})")
                                continue
                            if direction == "BULLISH" and market_breadth_ratio <= 0.40:
                                print(f"🚫 Blocking BULLISH signal for {symbol} due to weak market breadth ({market_breadth_ratio:.2f})")
                                continue

                        # Apply dual-condition pre-open gap filter: max(1.0%, 0.30 * ATR%)
                        gap_limit = 1.0
                        if meta and meta.daily_atr > 0:
                            prev_close = spot_price / (1.0 + pre_open_gap / 100.0) if spot_price > 0 else 1.0
                            atr_pct = (meta.daily_atr / prev_close) * 100 if prev_close > 0 else 0.0
                            gap_limit = 0.50 * atr_pct
                            
                        if abs(pre_open_gap) >= gap_limit:
                            continue

                        vwap_status = f"Above VWAP (Sustained)" if direction == "BULLISH" else f"Below VWAP (Sustained)"
                        
                        # Check duplicate
                        exists = db.query(OneWayMomentumSignal).filter_by(
                            symbol=symbol,
                            timestamp=timestamp
                        ).first()
                        if not exists:
                            reasons_str = " | ".join(reasons)
                            sig = OneWayMomentumSignal(
                                symbol=symbol,
                                timestamp=timestamp,
                                score=int(score),
                                price=spot_price,
                                vwap=vwap,
                                vwap_status=vwap_status,
                                oi_spurt_pct=oi_spurt_pct,
                                turnover=total_value,
                                volume=volume,
                                direction=direction,
                                reasons=reasons_str,
                                tech_indicator_rank=tech_indicator_rank,
                                tech_score_ratio=tech_score_ratio,
                                pre_open_gap_pct=pre_open_gap,
                                volume_breakout_ratio=float(volume_breakout_ratio),
                                is_52wk_high=is_52wk_high,
                                market_breadth_ratio=float(market_breadth_ratio)
                            )
                            db.add(sig)
                            signals_count += 1
                            
                            # WebSocket Broadcast
                            ws_payload = {
                                "event": "oneway_momentum",
                                "data": {
                                    "symbol": symbol,
                                    "timestamp": timestamp,
                                    "score": int(score),
                                    "price": spot_price,
                                    "vwap": vwap,
                                    "vwap_status": vwap_status,
                                    "oi_spurt_pct": oi_spurt_pct,
                                    "turnover": total_value,
                                    "volume": volume,
                                    "direction": direction,
                                    "reasons": reasons_str,
                                    "tech_indicator_rank": tech_indicator_rank,
                                    "tech_score_ratio": tech_score_ratio,
                                    "pre_open_gap_pct": pre_open_gap,
                                    "volume_breakout_ratio": float(volume_breakout_ratio),
                                    "is_52wk_high": is_52wk_high,
                                    "market_breadth_ratio": float(market_breadth_ratio)
                                }
                            }
                            if loop:
                                broadcast_signal_from_thread(loop, ws_payload)
                
                db.commit()
                if signals_count > 0:
                    print(f"📊 Asynchronous momentum scoring complete. Generated {signals_count} signals.")
            except Exception as worker_err:
                db.rollback()
                print(f"❌ Error in spurts worker calculation: {worker_err}")
            finally:
                db.close()
        except Exception as q_err:
            print(f"⚠️ Error inside spurts_scoring_worker_loop: {q_err}")
            time.sleep(1)


def run_morning_scanner(nse_list, base_folder, date_str, loop=None):
    print(f"⏰ [Morning Scanner] Starting early morning prediction scanner for {date_str}...")
    db = get_db_session()
    try:
        # Calculate market breadth ratio
        market_breadth_ratio = 0.0
        if nse_list and hasattr(nse_list, "latest_market_breadth"):
            mb = nse_list.latest_market_breadth
            mb_total = mb.get("total", 0)
            if mb_total > 0:
                market_breadth_ratio = mb.get("advances", 0) / mb_total
                
        # Convert date_str (YYYY-MM-DD) to DB format (DD-Mmm-YYYY)
        dt = datetime.strptime(date_str, "%Y-%m-%d")
        db_date_str = dt.strftime("%d-%b-%Y")
        
        jsons_path = os.path.join(base_folder, date_str, "jsons")
        if not os.path.exists(jsons_path):
            print(f"⚠️ [Morning Scanner] jsons folder not found: {jsons_path}")
            return
            
        # Load pre-open gap map
        pre_open_cache = load_pre_open_data(base_folder, date_str)
        
        # Get daily ATR map from StockMetadata
        meta_rows = db.query(StockMetadata).all()
        atr_map = {m.symbol.upper().strip(): safe_float(m.daily_atr) for m in meta_rows}
        
        # Get futures snapshots closest to 09:30
        oi_rows = db.query(MarketOISpurtSnapshot).filter(
            MarketOISpurtSnapshot.timestamp.like(f"{db_date_str}%")
        ).all()
        
        fut_oi_map = {}
        for r in oi_rows:
            sym = r.symbol.upper().strip()
            ts = r.timestamp
            time_part = ts.split()[1] if len(ts.split()) > 1 else ""
            if time_part:
                try:
                    h, m, sec = map(int, time_part.split(':'))
                    total_secs = h * 3600 + m * 60 + sec
                    diff = abs(total_secs - 9.5 * 3600)
                    if sym not in fut_oi_map or diff < fut_oi_map[sym]["diff"]:
                        fut_oi_map[sym] = {
                            "pct_change_in_oi": safe_float(r.pct_change_in_oi),
                            "diff": diff
                        }
                except:
                    pass

        # Load first and 09:30 AM snapshots for each symbol from JSON files
        stock_files = [sf for sf in os.listdir(jsons_path) if sf.endswith('.json')]
        
        parsed_stocks = {}
        day_morning_volumes = {}
        
        for sf in stock_files:
            symbol = sf.replace('.json', '').upper().strip()
            file_path = os.path.join(jsons_path, sf)
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    snaps = json.load(f)
            except:
                continue
                
            valid = [s for s in snaps if 'Stock_info' in s and s['Stock_info'] and 'lastPrice' in s['Stock_info']]
            if len(valid) < 2:
                continue
                
            valid = sorted(valid, key=lambda x: x.get('records', {}).get('timestamp', ''))
            
            snap_first = valid[0]
            snap_0930 = None
            min_diff = 99999
            for s in valid:
                ts = s.get('records', {}).get('timestamp', '')
                time_part = ts.split()[1] if len(ts.split()) > 1 else ""
                if time_part:
                    try:
                        h, m, sec = map(int, time_part.split(':'))
                        total_secs = h * 3600 + m * 60 + sec
                        diff = abs(total_secs - 9.5 * 3600)
                        if diff < min_diff:
                            min_diff = diff
                            snap_0930 = s
                    except:
                        pass
            if not snap_0930:
                snap_0930 = valid[min(1, len(valid)-1)]
                
            vol = safe_float(snap_0930.get('trade_info', {}).get('marketDeptOrderBook', {}).get('tradeInfo', {}).get('totalTradedVolume', 0))
            if vol > 0:
                day_morning_volumes[symbol] = vol
                
            parsed_stocks[symbol] = {
                "snap_first": snap_first,
                "snap_0930": snap_0930
            }
            
        if not day_morning_volumes:
            print("⚠️ [Morning Scanner] No morning volumes found for median calculation.")
            return
            
        import statistics
        median_vol = statistics.median(list(day_morning_volumes.values()))
        print(f"📊 [Morning Scanner] Peer F&O Median Traded Volume at 09:30: {median_vol:,.0f} shares.")
        
        signals_count = 0
        for symbol, info in parsed_stocks.items():
            snap_first = info["snap_first"]
            snap_0930 = info["snap_0930"]
            
            open_p = safe_float(snap_first.get('Stock_info', {}).get('open'))
            prev_close = safe_float(snap_first.get('Stock_info', {}).get('previousClose'))
            if open_p == 0:
                open_p = safe_float(snap_first.get('Stock_info', {}).get('lastPrice'))
            if prev_close == 0:
                prev_close = open_p
                
            p_0930 = safe_float(snap_0930.get('Stock_info', {}).get('lastPrice'))
            v_0930 = safe_float(snap_0930.get('Stock_info', {}).get('vwap', p_0930))
            
            m_return = ((p_0930 - open_p) / open_p) * 100
            m_vwap_dist = ((p_0930 - v_0930) / v_0930) * 100
            
            ce_oi_first = safe_float(snap_first.get('filtered', {}).get('CE', {}).get('totOI', 0))
            pe_oi_first = safe_float(snap_first.get('filtered', {}).get('PE', {}).get('totOI', 0))
            ce_oi_0930 = safe_float(snap_0930.get('filtered', {}).get('CE', {}).get('totOI', 0))
            pe_oi_0930 = safe_float(snap_0930.get('filtered', {}).get('PE', {}).get('totOI', 0))
            
            pe_oi_chg = ((pe_oi_0930 - pe_oi_first) / pe_oi_first * 100) if pe_oi_first > 0 else 0.0
            
            pre_open_gap = 0.0
            if pre_open_cache and symbol in pre_open_cache:
                pre_open_gap = safe_float(pre_open_cache[symbol].get("%CHNG", 0.0))
            else:
                pre_open_gap = ((open_p - prev_close)/prev_close * 100)
                
            vol = day_morning_volumes.get(symbol, 0)
            vol_ratio = vol / median_vol
            
            fut_oi_chg = fut_oi_map.get(symbol, {}).get("pct_change_in_oi", 0.0)
            
            atr = atr_map.get(symbol, 0.0)
            atr_pct = (atr / prev_close) * 100 if prev_close > 0 else 0.0
            gap_limit = 0.50 * atr_pct
            
            # Wipro Catching Settings (Lower Vol threshold for Conglomerates)
            vol_threshold = 1.0 if symbol in CONGLOMERATE_SYMBOLS else 10.0
            rule_vol = vol_ratio >= vol_threshold
            rule_gap = abs(pre_open_gap) < gap_limit if gap_limit > 0 else True
            
            is_bull = False
            is_bear = False
            reasons = ["[MORNING PREDICTION]"]
            
            if rule_vol and rule_gap:
                # Bullish
                if m_return >= 0.50 and m_vwap_dist >= 0.05 and fut_oi_chg >= -0.1 and pe_oi_chg >= 0.5:
                    is_bull = True
                    reasons.append(f"Morning Bullish Return {m_return:+.2f}%")
                    reasons.append(f"Volume Breakout {vol_ratio:.1f}x")
                    reasons.append(f"Futures Short Covering / Long Build-up {fut_oi_chg:+.2f}%")
                    reasons.append(f"Put OI Writing Support {pe_oi_chg:+.1f}%")
                # Bearish
                elif m_return <= -0.50 and m_vwap_dist <= -0.05 and fut_oi_chg >= -0.1 and pe_oi_chg < 0.1:
                    is_bear = True
                    reasons.append(f"Morning Bearish Return {m_return:+.2f}%")
                    reasons.append(f"Volume Breakout {vol_ratio:.1f}x")
                    reasons.append(f"Futures Short Build-up / Long Unwinding {fut_oi_chg:+.2f}%")
                    reasons.append(f"Put OI Capitulation {pe_oi_chg:+.1f}%")
                    
            if is_bull or is_bear:
                # Apply market breadth filter to morning predictions
                if market_breadth_ratio > 0.0:
                    if is_bear and market_breadth_ratio >= 0.60:
                        print(f"🚫 [Morning Scanner] Blocking BEARISH morning signal for {symbol} due to strong market breadth ({market_breadth_ratio:.2f})")
                        continue
                    if is_bull and market_breadth_ratio <= 0.40:
                        print(f"🚫 [Morning Scanner] Blocking BULLISH morning signal for {symbol} due to weak market breadth ({market_breadth_ratio:.2f})")
                        continue

                # Check duplicate
                ts_str = snap_0930.get('records', {}).get('timestamp', '')
                exists = db.query(OneWayMomentumSignal).filter_by(
                    symbol=symbol,
                    timestamp=ts_str,
                    is_morning_prediction=True
                ).first()
                
                if not exists:
                    reasons_str = " | ".join(reasons)
                    direction = "BULLISH" if is_bull else "BEARISH"
                    vwap_status = "Above VWAP (Sustained)" if is_bull else "Below VWAP (Sustained)"
                    
                    sig = OneWayMomentumSignal(
                        symbol=symbol,
                        timestamp=ts_str,
                        score=10,
                        price=p_0930,
                        vwap=v_0930,
                        vwap_status=vwap_status,
                        oi_spurt_pct=0.0,
                        turnover=0.0,
                        volume=int(vol),
                        direction=direction,
                        reasons=reasons_str,
                        tech_indicator_rank="Strong Tech Indicators (Morning)",
                        tech_score_ratio="10/10",
                        pre_open_gap_pct=pre_open_gap,
                        volume_breakout_ratio=float(vol_ratio),
                        is_52wk_high=False,
                        market_breadth_ratio=float(market_breadth_ratio),
                        is_morning_prediction=True
                    )
                    db.add(sig)
                    signals_count += 1
                    
                    # WebSocket Broadcast
                    ws_payload = {
                        "event": "oneway_momentum",
                        "data": {
                            "symbol": symbol,
                            "timestamp": ts_str,
                            "score": 10,
                            "price": p_0930,
                            "vwap": v_0930,
                            "vwap_status": vwap_status,
                            "oi_spurt_pct": 0.0,
                            "turnover": 0.0,
                            "volume": int(vol),
                            "direction": direction,
                            "reasons": reasons_str,
                            "tech_indicator_rank": "Strong Tech Indicators (Morning)",
                            "tech_score_ratio": "10/10",
                            "pre_open_gap_pct": pre_open_gap,
                            "volume_breakout_ratio": float(vol_ratio),
                            "is_52wk_high": False,
                            "market_breadth_ratio": float(market_breadth_ratio),
                            "is_morning_prediction": True
                        }
                    }
                    if loop:
                        broadcast_signal_from_thread(loop, ws_payload)
                        
        db.commit()
        if signals_count > 0:
            print(f"📊 [Morning Scanner] Generated {signals_count} morning predictions.")
        else:
            print("📊 [Morning Scanner] No morning predictions triggered.")
            
    except Exception as err:
        db.rollback()
        print(f"❌ [Morning Scanner] Error inside run_morning_scanner: {err}")
    finally:
        db.close()


def run_spurts_analyzer_loop(nse_list, base_folder, loop=None):
    print("🚀 Starting Spurts Analyzer background loop (3 min interval)...")
    last_morning_run_date = None
    
    while True:
        try:
            # 1. Check if market is active or FORCE_RUN is set
            is_active = nse_list.is_market_hours() or os.getenv("FORCE_RUN") == "true"
            if not is_active:
                print("⏰ Market closed. Spurts Analyzer sleeping for 60s...")
                time.sleep(60)
                continue
                
            # Check morning prediction scanner
            now = datetime.now()
            today_str = now.strftime("%Y-%m-%d")
            # If time is 09:30 AM or later and we haven't run it today yet
            if now.hour == 9 and now.minute >= 30 and today_str != last_morning_run_date:
                try:
                    run_morning_scanner(nse_list, base_folder, today_str, loop)
                    last_morning_run_date = today_str
                except Exception as morning_err:
                    print(f"❌ Error running morning scanner: {morning_err}")
                
            print("📅 [Spurts Analyzer] Fetching live spurts from NSE...")
            timestamp = datetime.now().strftime("%d-%b-%Y %H:%M:%S")
            
            # Fetch stock spurts
            underlying_data = nse_list.fetch_oi_spurts_underlyings()
            time.sleep(1.5)  # Safe delay between calls to avoid WAF W-block
            
            # Fetch contract spurts
            contracts_data = nse_list.fetch_oi_spurts_contracts()
            
            if not underlying_data:
                print("⚠️ No underlying spurts returned (rate-limited or closed). Waiting 60s...")
                time.sleep(60)
                continue
                
            db = get_db_session()
            try:
                # 2. Save raw underlyings to database
                for item in underlying_data:
                    sym = item.get("symbol", "").upper().strip()
                    if "NIFTY" in sym:
                        continue
                    snapshot = MarketOISpurtSnapshot(
                        timestamp=timestamp,
                        symbol=sym,
                        latest_oi=int(item.get("latestOI", 0)),
                        prev_oi=int(item.get("prevOI", 0)),
                        change_in_oi=int(item.get("changeInOI", 0)),
                        pct_change_in_oi=safe_float(item.get("avgInOI", 0.0)),
                        volume=int(item.get("volume", 0)),
                        fut_value=safe_float(item.get("futValue", 0.0)),
                        opt_value=safe_float(item.get("optValue", 0.0)),
                        prem_value=safe_float(item.get("premValue", 0.0)),
                        total_value=safe_float(item.get("total", 0.0)),
                        underlying_value=safe_float(item.get("underlyingValue", 0.0))
                    )
                    db.add(snapshot)
                
                # 3. Save raw contracts to database
                category_map = {}
                for cat_item in contracts_data:
                    for category_name, contracts_list in cat_item.items():
                        category_map[category_name] = contracts_list
                        for contract in contracts_list:
                            sym = contract.get("symbol", "").upper().strip()
                            if "NIFTY" in sym:
                                continue
                            c_snap = MarketContractSpurtSnapshot(
                                timestamp=timestamp,
                                symbol=sym,
                                expiry_date=contract.get("expiryDate"),
                                instrument=contract.get("instrument"),
                                option_type=contract.get("optionType"),
                                strike_price=safe_float(contract.get("strikePrice", 0.0)),
                                ltp=safe_float(contract.get("ltp", 0.0)),
                                p_change=safe_float(contract.get("pChange", 0.0)),
                                prev_close=safe_float(contract.get("prevClose", 0.0)),
                                prev_oi=int(contract.get("prevOI", 0)),
                                latest_oi=int(contract.get("latestOI", 0)),
                                change_in_oi=int(contract.get("changeInOI", 0)),
                                p_change_in_oi=safe_float(contract.get("pChangeInOI", 0.0)),
                                volume=int(contract.get("volume", 0)),
                                turnover=safe_float(contract.get("turnover", 0.0)),
                                prem_turnover=safe_float(contract.get("premTurnover", 0.0)),
                                spurt_type=category_name
                            )
                            db.add(c_snap)
                
                db.commit()
                print(f"✅ Saved raw spurts to DB. Underlyings count: {len(underlying_data)}")
                
                # Put raw snapshots on queue for async scoring worker
                spurts_queue.put({
                    "timestamp": timestamp,
                    "underlying_data": underlying_data,
                    "category_map": category_map
                })
                
            except Exception as dberr:
                db.rollback()
                print(f"❌ Database error saving raw spurts: {dberr}")
            finally:
                db.close()
                
            # Sleep for 3 minutes (180 seconds)
            time.sleep(180)
            
        except Exception as e:
            print(f"🔥 Critical error in Spurts Analyzer main loop: {e}")
            time.sleep(30)
