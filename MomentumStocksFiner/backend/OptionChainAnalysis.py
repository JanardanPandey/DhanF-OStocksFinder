from curl_cffi import requests
from curl_cffi.requests.errors import RequestsError as RequestException
import time, os, json, csv, re, urllib.parse
from datetime import datetime, timedelta
import pandas
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading
import queue

from processdata import *
from utils import *
from database import get_db_session
from models import IndexSnapshot, IntradaySnapshot


def safe_float(val, default=0.0):
    try:
        if val is None or str(val).strip() == "":
            return default
        return float(val)
    except (ValueError, TypeError):
        return default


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


class OptionsStockList:
    def __init__(self):
        self.thread_local = threading.local()
        self.base_url = "https://www.nseindia.com"
        self.masterquote_url = "https://www.nseindia.com/api/master-quote"
        self.contract_info_url = "https://www.nseindia.com/api/option-chain-contract-info"
        self.stock_meta_data_url = "https://www.nseindia.com/api/quote-derivative"
        self.stock_detail_url = "https://www.nseindia.com/api/quote-equity"
        self.prev_day_stock_detail_url = "https://www.nseindia.com/api/historicalOR/cm/equity?series=[%22EQ%22]"
        self.stock_trade_info_url = "https://www.nseindia.com/api/quote-equity?section=trade_info"
        self.stock_future_url = "https://www.nseindia.com/api/NextApi/apiClient/GetQuoteApi?functionName=getSymbolDerivativesData&instrumentType=FUT"
        self.cookie_lock = threading.Lock()
        self.request_lock = threading.Lock()
        self.last_request_time = time.time()
        self.min_delay = 0.45 # 450ms delay between requests to be safe (accelerated via WAF cache)
        
        # Dedicated sessions map and lock to allow thread-safe access
        self.sessions = {}
        self.sessions_lock = threading.Lock()

        # Thread-safe NIFTY 500 Cache & Locks
        self.nifty500_cache = {}
        self.nifty500_last_update = 0.0
        self.nifty500_lock = threading.Lock()
        self.symbol_sector_map = {}
        self.holidays = []
        self.latest_index_data = {}
        self.market_status = {"is_open": True, "next_trading_time": None}
        
        # Live analysis caches for morning momentum confirmation
        self.latest_volume_gainers = {}
        self.latest_52week_highs = set()
        self.latest_market_breadth = {"advances": 0, "declines": 0, "unchanged": 0, "total": 0}

        # Self-initialize cookies for the main thread session
        self._refresh_cookies()
        
        # Load local cached files if they exist (to avoid API hits outside market hours)
        self._load_cached_data_from_file()
        
        # Load today's live analysis caches from saved daily JSONs if available
        self._load_today_live_analysis_cache()
        
        # Pre-initialize NIFTY 500 constituents cache and sector map
        self._update_nifty500_cache()
        self._update_sector_map()

    def _create_new_session(self, symbol=None, perform_handshake=True):
        session = requests.Session(impersonate="chrome124")
        if perform_handshake:
            self._refresh_cookies_for_session(session, symbol=symbol, force=True)
        return session

    def get_session_for_symbol(self, symbol=None):
        if not hasattr(self.thread_local, "default_session"):
            self.thread_local.default_session = self._create_new_session(symbol=None, perform_handshake=True)
        return self.thread_local.default_session

    @property
    def session(self):
        return self.get_session_for_symbol(None)

    def _refresh_cookies_for_session(self, session, symbol=None, force=False):
        is_market_active = self.is_market_hours() or os.getenv("FORCE_RUN") == "true"
        if not is_market_active:
            if session.cookies:
                return True
            # Let it run once if cookies are empty to perform startup index handshakes
        now = time.time()
        last_refresh = getattr(session, '_last_cookie_refresh', 0.0)
        last_symbol = getattr(session, '_cookie_symbol', None)
        if not force and (now - last_refresh < 300) and (last_symbol == symbol):
            return True
            
        with self.cookie_lock:
            # Double check after acquiring the lock to see if another thread refreshed it while we waited
            now = time.time()
            last_refresh = getattr(session, '_last_cookie_refresh', 0.0)
            last_symbol = getattr(session, '_cookie_symbol', None)
            if not force and (now - last_refresh < 300) and (last_symbol == symbol):
                return True
                
            try:
                # Clear cookies to get a completely fresh set
                session.cookies.clear()
                
                # Step 1: Hit main homepage with Google referer to get base cookies
                headers = dict(session.headers)
                headers["Referer"] = "https://www.google.com/"
                headers["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8"
                resp = session.get(self.base_url, headers=headers, timeout=20)
                if not resp.ok:
                    print(f"⚠️ Failed to refresh base cookies: Status {resp.status_code}")
                    return False
                    
                time.sleep(1.0)
                
                # Step 2: Hit target page to establish cookies for the symbol/option-chain context
                if symbol:
                    import urllib.parse
                    encoded_sym = urllib.parse.quote(symbol)
                    target_url = f"https://www.nseindia.com/get-quotes/equity?symbol={encoded_sym}"
                else:
                    target_url = f"{self.base_url}/option-chain"
                    
                headers["Referer"] = self.base_url
                headers["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8"
                resp2 = session.get(target_url, headers=headers, timeout=20)
                if resp2.ok:
                    session._last_cookie_refresh = now
                    session._cookie_symbol = symbol
                    # Allow cookies to settle
                    time.sleep(1.2)
                    return True
                else:
                    print(f"⚠️ Failed to refresh target cookies for {symbol or 'option-chain'}: Status {resp2.status_code}")
            except RequestException as e:
                print("⚠️ Cookie refresh error:", e)
            return False

    def _refresh_cookies(self, symbol=None, force=False):
        session = self.get_session_for_symbol(symbol)
        return self._refresh_cookies_for_session(session, symbol=symbol, force=force)

    def is_market_hours(self):
        now = datetime.now()
        if now.weekday() >= 5: # Saturday/Sunday
            return False
        start_time = now.replace(hour=9, minute=12, second=0, microsecond=0)
        end_time = now.replace(hour=15, minute=35, second=0, microsecond=0)
        if not (start_time <= now <= end_time):
            return False
            
        # Hardcoded 2026 holidays list
        holidays_2026 = {
            "2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31",
            "2026-04-03", "2026-04-14", "2026-05-01", "2026-05-28",
            "2026-06-26", "2026-09-14", "2026-10-02", "2026-10-20",
            "2026-11-10", "2026-11-24", "2026-12-25"
        }
        if now.strftime("%Y-%m-%d") in holidays_2026:
            return False
            
        if hasattr(self, 'holidays') and self.holidays:
            if now.date() in self.holidays:
                return False
        return True

    def _load_cached_data_from_file(self):
        dir_path = os.path.dirname(os.path.abspath(__file__))
        cache_path = os.path.join(dir_path, "nifty500_cache.json")
        map_path = os.path.join(dir_path, "symbol_sector_map.json")
        
        # Load nifty500_cache
        if os.path.exists(cache_path):
            try:
                with open(cache_path, "r", encoding="utf-8") as f:
                    self.nifty500_cache = json.load(f)
                self.nifty500_last_update = time.time()
                print(f"✅ Loaded {len(self.nifty500_cache)} symbols from local nifty500_cache.json")
            except Exception as e:
                print(f"⚠️ Error loading local nifty500_cache.json: {e}")
                
        # Load symbol_sector_map
        if os.path.exists(map_path):
            try:
                with open(map_path, "r", encoding="utf-8") as f:
                    self.symbol_sector_map = json.load(f)
                print(f"✅ Loaded {len(self.symbol_sector_map)} sector mappings from local symbol_sector_map.json")
            except Exception as e:
                print(f"⚠️ Error loading local symbol_sector_map.json: {e}")

    def _load_today_live_analysis_cache(self):
        _date = datetime.now().date()
        base_folder = os.getenv("BASE_FOLDER", "C:\\Users\\jp\\Desktop\\MomentumStocksFiner")
        folder = os.path.join(base_folder, str(_date))
        
        # 1. Volume Gainers
        vg_path = os.path.join(folder, "volume_gainers.json")
        if os.path.exists(vg_path):
            try:
                with open(vg_path, "r", encoding="utf-8") as f:
                    data = json.load(f).get("data", [])
                    self.latest_volume_gainers = {
                        item.get("symbol", "").upper().strip(): {
                            "week1volChange": safe_float(item.get("week1volChange")),
                            "week2volChange": safe_float(item.get("week2volChange")),
                            "volume": safe_float(item.get("volume"))
                        }
                        for item in data if item.get("symbol")
                    }
                print(f"Loaded {len(self.latest_volume_gainers)} volume gainers from disk.")
            except Exception as e:
                print(f"Error loading volume gainers cache: {e}")
                
        # 2. 52-Week Highs
        hw_path = os.path.join(folder, "52weekhigh.json")
        if os.path.exists(hw_path):
            try:
                with open(hw_path, "r", encoding="utf-8") as f:
                    data = json.load(f).get("data", [])
                    self.latest_52week_highs = {item.get("symbol", "").upper().strip() for item in data if item.get("symbol")}
                print(f"Loaded {len(self.latest_52week_highs)} 52-week highs from disk.")
            except Exception as e:
                print(f"Error loading 52-week highs cache: {e}")
                
        # 3. Market Breadth
        ad_path = os.path.join(folder, "advance_decline.json")
        if os.path.exists(ad_path):
            try:
                with open(ad_path, "r", encoding="utf-8") as f:
                    advance_data = json.load(f).get("advance", {})
                    count_data = advance_data.get("count", {})
                    self.latest_market_breadth = {
                        "advances": int(count_data.get("Advances", 0)),
                        "declines": int(count_data.get("Declines", 0)),
                        "unchanged": int(count_data.get("Unchange", 0)),
                        "total": int(count_data.get("Total", 0))
                    }
                print("Loaded market breadth from disk.")
            except Exception as e:
                print(f"Error loading market breadth cache: {e}")

    def fetch_and_save_live_analysis(self, base_folder):
        """Fetches live analysis endpoints (Volume Gainers, 52-Week Highs, Market Breadth) and updates caches & local JSONs"""
        is_market_active = self.is_market_hours() or os.getenv("FORCE_RUN") == "true"
        if not is_market_active:
            print("🚫 [Market Closed] Skipping fetch of live analysis endpoints.")
            return

        _date = datetime.now().date()
        folder = os.path.join(base_folder, str(_date))
        os.makedirs(folder, exist_ok=True)

        # 1. Fetch Volume Gainers
        vg_url = "https://www.nseindia.com/api/live-analysis-volume-gainers"
        try:
            print(f"📥 Fetching volume gainers from {vg_url}...")
            resp = self._rate_limited_get(vg_url, timeout=20)
            if resp.ok:
                data = resp.json()
                # Cache on disk
                with open(os.path.join(folder, "volume_gainers.json"), "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                # Parse and cache in-memory
                items = data.get("data", [])
                self.latest_volume_gainers = {
                    item.get("symbol", "").upper().strip(): {
                        "week1volChange": safe_float(item.get("week1volChange")),
                        "week2volChange": safe_float(item.get("week2volChange")),
                        "volume": safe_float(item.get("volume"))
                    }
                    for item in items if item.get("symbol")
                }
                print(f"✅ Volume gainers cached. Symbols: {len(self.latest_volume_gainers)}")
            else:
                print(f"⚠️ Failed to fetch volume gainers: Status {resp.status_code}")
        except Exception as e:
            print(f"⚠️ Error in fetch_and_save_live_analysis (Volume Gainers): {e}")

        time.sleep(1.5)

        # 2. Fetch 52-Week Highs
        high_url = "https://www.nseindia.com/api/live-analysis-data-52weekhighstock"
        try:
            print(f"📥 Fetching 52-week highs from {high_url}...")
            resp = self._rate_limited_get(high_url, timeout=20)
            if resp.ok:
                data = resp.json()
                with open(os.path.join(folder, "52weekhigh.json"), "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                items = data.get("data", [])
                self.latest_52week_highs = {
                    item.get("symbol", "").upper().strip()
                    for item in items if item.get("symbol")
                }
                print(f"✅ 52-week highs cached. Symbols: {len(self.latest_52week_highs)}")
            else:
                print(f"⚠️ Failed to fetch 52-week highs: Status {resp.status_code}")
        except Exception as e:
            print(f"⚠️ Error in fetch_and_save_live_analysis (52-Week Highs): {e}")

        time.sleep(1.5)

        # 3. Fetch Market Breadth (Advances/Declines)
        adv_url = "https://www.nseindia.com/api/live-analysis-advance"
        try:
            print(f"📥 Fetching market breadth from {adv_url}...")
            resp = self._rate_limited_get(adv_url, timeout=20)
            if resp.ok:
                data = resp.json()
                with open(os.path.join(folder, "advance_decline.json"), "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                advance_data = data.get("advance", {})
                count_data = advance_data.get("count", {})
                self.latest_market_breadth = {
                    "advances": int(count_data.get("Advances", 0)),
                    "declines": int(count_data.get("Declines", 0)),
                    "unchanged": int(count_data.get("Unchange", 0)),
                    "total": int(count_data.get("Total", 0))
                }
                print(f"✅ Market breadth cached: {self.latest_market_breadth}")
            else:
                print(f"⚠️ Failed to fetch market breadth: Status {resp.status_code}")
        except Exception as e:
            print(f"⚠️ Error in fetch_and_save_live_analysis (Market Breadth): {e}")

    def _update_nifty500_cache(self):
        # Outside market hours: load from file if memory is empty
        if not self.is_market_hours() and os.getenv("FORCE_RUN") != "true":
            if not self.nifty500_cache:
                self._load_cached_data_from_file()
            return False

        now = time.time()
        # If cache is older than 120 seconds (2 minutes) or empty, update it
        if now - self.nifty500_last_update > 120.0 or not self.nifty500_cache:
            with self.nifty500_lock:
                # Double-check inside the lock
                if now - self.nifty500_last_update > 120.0 or not self.nifty500_cache:
                    try:
                        print("📥 [Cache Update] Fetching live NIFTY 500 constituents cache...")
                        target_url = "https://www.nseindia.com/api/equity-stock-indices?index=NIFTY%20500"
                        
                        # Fetch the constituents list
                        resp = self._rate_limited_get(target_url, timeout=30)
                        if resp.ok:
                            data = resp.json().get("data", [])
                            if data:
                                new_cache = {}
                                for item in data:
                                    sym = item.get("symbol")
                                    if sym:
                                        new_cache[sym.upper().strip()] = item
                                self.nifty500_cache = new_cache
                                self.nifty500_last_update = time.time()
                                print(f"✅ [Cache Update] NIFTY 500 constituents cache updated. Loaded {len(new_cache)} symbols.")
                                
                                # Save to file
                                try:
                                    dir_path = os.path.dirname(os.path.abspath(__file__))
                                    cache_path = os.path.join(dir_path, "nifty500_cache.json")
                                    with open(cache_path, "w", encoding="utf-8") as f:
                                        json.dump(self.nifty500_cache, f, ensure_ascii=False, indent=2)
                                except Exception as save_err:
                                    print(f"⚠️ Failed to save nifty500_cache.json: {save_err}")
                                    
                                if not self.symbol_sector_map:
                                    self._update_sector_map()
                                return True
                        print(f"⚠️ [Cache Update] Failed to update NIFTY 500 cache, status: {resp.status_code if hasattr(resp, 'status_code') else 'Error'}")
                    except Exception as e:
                        print(f"⚠️ [Cache Update] Error updating NIFTY 500 cache: {e}")
        return False

    def _update_sector_map(self):
        # Outside market hours: do not fetch from live API if we already have it in memory
        if not self.is_market_hours() and os.getenv("FORCE_RUN") != "true":
            if not self.symbol_sector_map:
                self._load_cached_data_from_file()
            return False
            
        try:
            print("📥 Fetching NIFTY 500 sector/industry mappings...")
            url = "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv"
            resp = self.session.get(url, timeout=30)
            if resp.ok:
                import io
                df = pandas.read_csv(io.StringIO(resp.text))
                new_map = {}
                for _, row in df.iterrows():
                    sym = str(row.get("Symbol", "")).upper().strip()
                    ind = str(row.get("Industry", "")).strip()
                    if sym and ind:
                        new_map[sym] = ind
                self.symbol_sector_map = new_map
                print(f"✅ Loaded {len(new_map)} sector/industry mappings from NIFTY 500 CSV.")
                
                # Save to file
                try:
                    dir_path = os.path.dirname(os.path.abspath(__file__))
                    map_path = os.path.join(dir_path, "symbol_sector_map.json")
                    with open(map_path, "w", encoding="utf-8") as f:
                        json.dump(self.symbol_sector_map, f, ensure_ascii=False, indent=2)
                except Exception as save_err:
                    print(f"⚠️ Failed to save symbol_sector_map.json: {save_err}")
                    
                return True
            else:
                print(f"⚠️ Failed to fetch sector mappings CSV, status: {resp.status_code}")
        except Exception as e:
            print(f"⚠️ Error updating sector map: {e}")
        return False



    def _rate_limited_get(self, url, symbol=None, timeout=60, retries=2):
        is_indices_request = "allIndices" in url
        if not is_indices_request and not self.is_market_hours() and os.getenv("FORCE_RUN") != "true":
            print(f"🚫 [Market Closed] Skipping API request to {url}")
            class DummyResponse:
                def __init__(self):
                    self.ok = False
                    self.status_code = 503
                def json(self):
                    return {}
            return DummyResponse()
            
        for attempt in range(retries + 1):
            with self.request_lock:
                import random
                jitter = random.uniform(0.1, 0.35)
                target_delay = self.min_delay + jitter
                elapsed = time.time() - self.last_request_time
                if elapsed < target_delay:
                    time.sleep(target_delay - elapsed)
                self.last_request_time = time.time()
                
            # If this is a retry attempt, force a cookie refresh for this session
            self._refresh_cookies(symbol=symbol, force=(attempt > 0))
            
            try:
                session = self.get_session_for_symbol(symbol)
                
                # Determine appropriate dynamic Referer and Accept headers for the API request
                referer = "https://www.nseindia.com/"
                accept = "*/*"
                if symbol:
                    encoded_symbol = urllib.parse.quote(symbol)
                    if "option-chain" in url:
                        referer = "https://www.nseindia.com/option-chain"
                        accept = "application/json, text/plain, */*"
                    elif "quote-equity" in url:
                        referer = f"https://www.nseindia.com/get-quotes/equity?symbol={encoded_symbol}"
                        accept = "application/json, text/plain, */*"
                    elif "quote-derivative" in url:
                        referer = f"https://www.nseindia.com/get-quotes/derivatives?symbol={encoded_symbol}"
                        accept = "application/json, text/plain, */*"
                    elif "historicalOR" in url:
                        referer = f"https://www.nseindia.com/get-quotes/equity?symbol={encoded_symbol}"
                        accept = "application/json, text/plain, */*"
                    elif "GetQuoteApi" in url:
                        referer = f"https://www.nseindia.com/get-quotes/derivatives?symbol={encoded_symbol}"
                        accept = "application/json, text/plain, */*"
                else:
                    if "option-chain" in url:
                        referer = "https://www.nseindia.com/option-chain"
                        accept = "application/json, text/plain, */*"
                    elif "holiday-master" in url:
                        referer = "https://www.nseindia.com/resources/active-market-watch"
                        accept = "application/json, text/plain, */*"
                    elif "oi-spurts" in url:
                        referer = "https://www.nseindia.com/resources/active-market-watch"
                        accept = "application/json, text/plain, */*"
                
                headers = dict(session.headers)
                headers["Referer"] = referer
                headers["Accept"] = accept
                
                resp = session.get(url, headers=headers, timeout=timeout)
                if resp.status_code == 403:
                    print(f"⚠️ WAF Block (403) detected for URL: {url} (Symbol: {symbol}). Attempt {attempt + 1}/{retries + 1}")
                    if attempt < retries:
                        time.sleep(4.0)
                        continue
                return resp
            except RequestException as e:
                print(f"⚠️ Request exception for {url} (Symbol: {symbol}): {e}")
                if attempt < retries:
                    time.sleep(4.0)
                    continue
                raise e

    def _getJsonDataFromResponse(self, resp):
        return resp.json()

    def _get_option_chain_contract_info(self, symbol):
        encoded_symbol = urllib.parse.quote(symbol)
        url = f"{self.contract_info_url}?symbol={encoded_symbol}"
        resp = self._rate_limited_get(url=url, symbol=symbol, timeout=60)
        if resp.ok:
            return resp.json().get("expiryDates")
        return []
    
    def get_stock_details_between_the_date(self, symbol, start_date, end_date):
        try:
            encoded_symbol = urllib.parse.quote(symbol)
            url = f"{self.prev_day_stock_detail_url}&symbol={encoded_symbol}&from={start_date}&to={end_date}"
            resp = self._rate_limited_get(url=url, symbol=symbol, timeout=60)
            if resp.ok:
                return self._getJsonDataFromResponse(resp=resp)
            else:
                return {}
        except Exception as e:
            print(f"Error getting previous day stock details for {symbol}: {e}")
            return {}        

    def get_stock_trade_info(self, symbol):
        try:
            encoded_symbol = urllib.parse.quote(symbol)
            url = f"{self.stock_trade_info_url}&symbol={encoded_symbol}"
            resp = self._rate_limited_get(url=url, symbol=symbol, timeout=60)
            return self._getJsonDataFromResponse(resp) if resp.ok else {}
        except Exception as e:
            print(f"error getting stock trade info: {e}")
            return {}

    def get_prev_day_stock_details(self, symbol):
        today = datetime.now().strftime("%d-%m-%Y")
        previous_date = (datetime.now() - timedelta(days=7)).strftime("%d-%m-%Y")
        try:
            encoded_symbol = urllib.parse.quote(symbol)
            url = f"{self.prev_day_stock_detail_url}&symbol={encoded_symbol}&from={previous_date}&to={today}"
            resp = self._rate_limited_get(url=url, symbol=symbol, timeout=60)
            return self._getJsonDataFromResponse(resp) if resp.ok else {}
        except Exception as e:
            print(f"Error getting prev day stock details for {symbol}: {e}")
            return {}

    def get_option_chain(self, symbol, expiry):
        try:
            encoded_symbol = urllib.parse.quote(symbol)
            nse_url = f"{self.base_url}/api/option-chain-v3?type=Equity&symbol={encoded_symbol}&expiry={expiry}"
            resp = self._rate_limited_get(nse_url, symbol=symbol, timeout=60)
            return resp.json() if resp.ok else None
        except Exception as e:
            print(f"Error fetching option chain {symbol}: {e}")
            return None

    def get_option_stocks_list(self):
        try:
            print("get_option_stocks_list")
            resp = self._rate_limited_get(self.masterquote_url, timeout=60)
            print("response>> ", resp.json())
            return self._getJsonDataFromResponse(resp) if resp.ok else []
        except Exception as e:
            print(f"Error getting stock list: {e}")
            return []

    def get_stock_meta_data(self, symbol, expiry_date):
        try:
            encoded_symbol = urllib.parse.quote(symbol)
            url = f"{self.stock_future_url}&symbol={encoded_symbol}&expiryDt={expiry_date}"
            resp = self._rate_limited_get(url=url, symbol=symbol, timeout=60)
            return self._getJsonDataFromResponse(resp) if resp.ok else {}
        except:
            return {}

    def get_live_futures_data(self, symbol):
        try:
            encoded_symbol = urllib.parse.quote(symbol)
            url = f"https://www.nseindia.com/api/NextApi/apiClient/GetQuoteApi?functionName=getSymbolDerivativesData&instrumentType=FUT&symbol={encoded_symbol}"
            resp = self._rate_limited_get(url=url, symbol=symbol, timeout=15)
            if resp.ok:
                data = resp.json().get("data", [])
                if isinstance(data, list) and data:
                    return data[0]
        except Exception as e:
            print(f"⚠️ Error fetching live futures for {symbol}: {e}")
        return {}


    def get_stock_details(self, symbol):
        try:
            # Force cache update check
            self._update_nifty500_cache()
            
            sym_key = symbol.upper().strip()
            if sym_key in self.nifty500_cache:
                constituent = self.nifty500_cache[sym_key]
                
                last_price = safe_float(constituent.get("lastPrice"))
                prev_close = safe_float(constituent.get("previousClose"))
                open_price = safe_float(constituent.get("open"))
                change = safe_float(constituent.get("change"))
                p_change = safe_float(constituent.get("pChange"))
                
                vol = safe_float(constituent.get("totalTradedVolume"))
                val = safe_float(constituent.get("totalTradedValue"))
                
                # Calculate VWAP: value / volume
                calculated_vwap = round(val / vol, 2) if vol > 0 else last_price
                
                # Fetch mapped sector
                sector_name = self.symbol_sector_map.get(sym_key, "Unknown")
                
                mock_details = {
                    "priceInfo": {
                        "lastPrice": last_price,
                        "change": change,
                        "pChange": p_change,
                        "previousClose": prev_close,
                        "open": open_price,
                        "close": last_price,
                        "vwap": calculated_vwap,
                        "dayHigh": safe_float(constituent.get("dayHigh")),
                        "dayLow": safe_float(constituent.get("dayLow"))
                    },
                    "industryInfo": {
                        "sector": sector_name,
                        "industry": sector_name,
                        "basicIndustry": sector_name
                    },
                    "marketDeptOrderBook": {
                        "totalBuyQuantity": 0,
                        "totalSellQuantity": 0,
                        "tradeInfo": {
                            "totalTradedVolume": int(vol),
                            "totalTradedValue": val
                        }
                    }
                }
                return mock_details
            
            # Robust fallback: if not in cache, query normal API
            print(f"⚠️ Symbol {symbol} not found in NIFTY 500 cache. Falling back to quote-equity API...")
            encoded_symbol = urllib.parse.quote(symbol)
            url = f"{self.stock_detail_url}?symbol={encoded_symbol}"
            resp = self._rate_limited_get(url=url, symbol=symbol, timeout=30)
            return self._getJsonDataFromResponse(resp) if resp.ok else {}
        except Exception as e:
            print(f"⚠️ Error in get_stock_details for {symbol}: {e}")
            return {}

    def get_nse_holidays(self):
        try:
            url = "https://www.nseindia.com/api/holiday-master?type=trading"
            resp = self._rate_limited_get(url, timeout=60)
            if resp.ok:
                data = resp.json()
                holidays = []
                for h in data.get("CBM", []):
                    dt_str = h.get("tradingDate")
                    if dt_str:
                        dt = datetime.strptime(dt_str, "%d-%b-%Y").date()
                        holidays.append(dt)
                return holidays
            return []
        except Exception as e:
            print(f"Error fetching holidays: {e}")
            return []



    def get_and_save_pre_open_fo_csv(self, _date, base_folder):
        if not self.is_market_hours() and os.getenv("FORCE_RUN") != "true":
            print("🚫 [Market Closed] Skipping pre-open F&O CSV download")
            return
        try:
            self._refresh_cookies()
            url = "https://www.nseindia.com/api/market-data-pre-open?key=FO&csv=true&selectValFormat=crores"
            resp = self.session.get(url, timeout=60)
            if resp.ok:
                folder_name = os.path.join(base_folder, str(_date))
                os.makedirs(folder_name, exist_ok=True)
                file_path = os.path.join(folder_name, "pre_open_fo.csv")
                
                import io
                text_data = resp.content.decode('utf-8-sig', errors='replace')
                df = pandas.read_csv(io.StringIO(text_data))
                
                # Remove special characters from headers but keep %, spaces, and alphanumeric
                df.columns = [re.sub(r'[^\w\s%.-]', '', col).strip() for col in df.columns]
                
                df.to_csv(file_path, index=False, encoding='utf-8')
                
                print(f"✅ Pre-open data saved to {file_path}")
            else:
                print(f"❌ Failed to fetch pre-open data: Status {resp.status_code}")
        except Exception as e:
            print(f"❌ Error fetching pre-open CSV: {e}")

    def fetch_oi_spurts_underlyings(self):
        url = "https://www.nseindia.com/api/live-analysis-oi-spurts-underlyings"
        resp = self._rate_limited_get(url)
        return resp.json().get("data", []) if resp.ok else []

    def fetch_oi_spurts_contracts(self):
        url = "https://www.nseindia.com/api/live-analysis-oi-spurts-contracts"
        resp = self._rate_limited_get(url)
        return resp.json().get("data", []) if resp.ok else []
            
# ================== Worker function ==================
def process_symbol(symbol, nseList, expiry_data, prev_day_cache, base_folder, _date, index_data=None):
    try:
        if not expiry_data:
            return f"No expiry data for {symbol}"

        expiry = expiry_data[0]
        option_chain = nseList.get_option_chain(symbol, expiry) or {}
        
        # Validate option chain data before proceeding
        if not option_chain or "records" not in option_chain or not option_chain["records"]:
            print(f"⚠️ Skip {symbol}: Option chain is empty/invalid (possibly rate-limited or WAF-blocked)")
            return f"❌ Failed to fetch option chain for {symbol} (empty/WAF-blocked)"
            
        # Meta data disabled (individual futures fetch removed to speed up the loop by 50%)
        meta_data = {}
        stock_detail = nseList.get_stock_details(symbol) or {}
        
        # Extract tradeInfo and marketDeptOrderBook directly from stock_detail to avoid
        # a redundant second API network request to get_stock_trade_info.
        trade_info = {
            "marketDeptOrderBook": stock_detail.get("marketDeptOrderBook", {})
        }

        # prev-day details
        if symbol in prev_day_cache:
            prev_day_stock_detail = prev_day_cache[symbol]
        else:
            prev_day_stock_detail = nseList.get_prev_day_stock_details(symbol=symbol) or {}
            prev_day_stock_detail = prev_day_stock_detail.get("data", [{}])[0]
            prev_day_cache[symbol] = prev_day_stock_detail

        stock_price_info = {
            **stock_detail.get("priceInfo", {}),
            **{"prev_day": prev_day_stock_detail},
            **stock_detail.get("industryInfo", {}),
        }
        
        # Ensure sector is always populated from our master symbol_sector_map
        sector_name = nseList.symbol_sector_map.get(symbol.upper().strip(), "Unknown")
        if sector_name != "Unknown":
            stock_price_info["sector"] = sector_name
            stock_price_info["industry"] = sector_name
            stock_price_info["basicIndustry"] = sector_name
        
        # Robust Fallback Mechanics: If quote-equity failed due to WAF but option chain succeeded
        if "lastPrice" not in stock_price_info or stock_price_info["lastPrice"] is None or stock_price_info["lastPrice"] == 0:
            underlying_val = option_chain.get("records", {}).get("underlyingValue")
            if underlying_val:
                stock_price_info["lastPrice"] = underlying_val
                
        if "vwap" not in stock_price_info or stock_price_info["vwap"] is None or stock_price_info["vwap"] == 0:
            stock_price_info["vwap"] = stock_price_info.get("lastPrice", 0.0)
            
        if "previousClose" not in stock_price_info or stock_price_info["previousClose"] is None or stock_price_info["previousClose"] == 0:
            prev_cls = prev_day_stock_detail.get("CH_CLOSING_PRICE") or prev_day_stock_detail.get("CH_LAST_TRADED_PRICE")
            if prev_cls:
                stock_price_info["previousClose"] = prev_cls

        # Future data
        future_data = {}

        if bool(meta_data) and (stocks := meta_data.get("data")):
            for stock in stocks:
                if (stock.get("instrumentType") == "FUTSTK" and
                        stock.get("expiryDate") == expiry):
                    future_data = stock
                    break
        option_chain["future_data"] = future_data
        option_chain["Stock_info"] = stock_price_info
        option_chain["trade_info"] = trade_info
        
        # Remove the massive, redundant records.data to save 66%+ disk space/memory and boost I/O speed.
        # This keeps filtered.data (active expiry only) and crucial fields in records.
        if "records" in option_chain and "data" in option_chain["records"]:
            del option_chain["records"]["data"]

        # Save JSON atomically
        folder_name = os.path.join(base_folder, str(_date),"jsons")
        os.makedirs(folder_name, exist_ok=True)
        file_path = os.path.join(folder_name, f"{symbol}.json")

        if os.path.exists(file_path):
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    existing_data = json.load(f)
                    if not isinstance(existing_data, list):
                        existing_data = [existing_data]
            except:
                existing_data = []
        else:
            existing_data = []

        existing_data.append(option_chain)

        # Write to temporary file first and replace atomically to prevent concurrent reader corruption
        temp_file_path = file_path + ".tmp"
        try:
            with open(temp_file_path, "w", encoding="utf-8") as f:
                json.dump(existing_data, f, ensure_ascii=False, indent=2)
            os.replace(temp_file_path, file_path)
        except Exception as e:
            if os.path.exists(temp_file_path):
                try:
                    os.remove(temp_file_path)
                except:
                    pass
            raise e
        # Save raw snapshot to DB immediately upon fetch (zero delay)
        try:
            save_snapshot_to_db(symbol, option_chain)
        except Exception as db_err:
            print(f"⚠️ Error during immediate snapshot DB write: {db_err}")

        # Feed real-time update to background Momentum Worker
        if 'momentum_queue' in globals() and momentum_queue is not None:
            momentum_queue.put({
                "symbol": symbol,
                "existing_data": existing_data,
                "date": _date,
                "index_data": index_data
            })

        return f"✅ Data for {symbol} written"
    except Exception as e:
        return f"❌ Error processing {symbol}: {e}"


# ================== Scheduler Loop ==================
def get_next_trading_time(now, holidays):
    holidays_2026 = {
        datetime.strptime(d, "%Y-%m-%d").date() for d in [
            "2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31",
            "2026-04-03", "2026-04-14", "2026-05-01", "2026-05-28",
            "2026-06-26", "2026-09-14", "2026-10-02", "2026-10-20",
            "2026-11-10", "2026-11-24", "2026-12-25"
        ]
    }
    all_holidays = set(holidays_2026)
    if holidays:
        for h in holidays:
            if isinstance(h, datetime):
                all_holidays.add(h.date())
            else:
                all_holidays.add(h)

    start_time = now.replace(hour=9, minute=12, second=0, microsecond=0)
    end_time = now.replace(hour=15, minute=35, second=0, microsecond=0)

    if now < start_time and now.weekday() < 5 and now.date() not in all_holidays:
        return start_time

    if start_time <= now <= end_time and now.weekday() < 5 and now.date() not in all_holidays:
        return now

    current = now.date()
    if now > end_time:
        current += timedelta(days=1)
        
    while current.weekday() >= 5 or current in all_holidays:
        current += timedelta(days=1)
    
    return datetime.combine(current, start_time.time())

def select_priority_symbols(_date, base_folder):
    """
    Reads the pre_open_fo.csv for the given _date and filters F&O symbols
    strictly matching: FINAL QUANTITY > 50000 and FFM CAP < 100000.
    NIFTY and BANKNIFTY are explicitly excluded.
    """
    pre_open_path = os.path.join(base_folder, str(_date), "pre_open_fo.csv")
    if not os.path.exists(pre_open_path):
        print(f"⚠️ Pre-open F&O CSV not found at: {pre_open_path}")
        return []

    selected_symbols = []
    try:
        import pandas as pd
        df = pd.read_csv(pre_open_path)
        
        # Robust column finder to find columns regardless of NSE extra spaces/newlines
        symbol_col = None
        qty_col = None
        ffm_col = None
        final_col = None
        
        for col in df.columns:
            col_upper = col.upper()
            if "SYMBOL" in col_upper:
                symbol_col = col
            elif "QUANTITY" in col_upper:
                qty_col = col
            elif "FFM" in col_upper:
                ffm_col = col
            elif "FINAL" in col_upper:
                if "QUANTITY" not in col_upper:
                    final_col = col
                
        if not symbol_col or not qty_col or not ffm_col or not final_col:
            print("⚠️ Critical columns (SYMBOL, QUANTITY, FFM, or FINAL) not found in pre-open CSV headers!")
            return []
            
        print(f"🔍 Dynamic Column Matching -> Symbol: '{symbol_col}', Quantity: '{qty_col}', FFM: '{ffm_col}', Final Price: '{final_col}'")
        
        for idx, row in df.iterrows():
            sym = str(row[symbol_col]).strip()
            
            # Exclude all indices (containing "NIFTY")
            if "NIFTY" in sym.upper():
                continue
                
            qty_raw = str(row[qty_col]).replace(",", "").strip()
            ffm_raw = str(row[ffm_col]).replace(",", "").strip()
            final_raw = str(row[final_col]).replace(",", "").strip()
            
            try:
                qty = int(qty_raw) if qty_raw != "-" and qty_raw != "" else 0
                ffm = float(ffm_raw) if ffm_raw != "-" and ffm_raw != "" else float('inf')
                final_price = float(final_raw) if final_raw != "-" and final_raw != "" else 0.0
            except Exception as e:
                qty = 0
                ffm = float('inf')
                final_price = 0.0
                
            if qty >= 50000 and ffm <= 100000 and final_price >= 200.0:
                selected_symbols.append(sym)
                
        print(f"🎯 Selected {len(selected_symbols)} priority symbols: {selected_symbols}")
    except Exception as e:
        print(f"❌ Error during 9:12 AM pre-open symbol selection: {e}")
        
    return selected_symbols

def get_symbol_support_and_save_local(_date, symbols, base_path, ref_date = None):
    s100 = Stock100DayOps()
    nseList = OptionsStockList()
    symbolSR = {}

    def process_sr_symbol(symbol):
        start, end = s100._get_last_100_date_range(ref_date=ref_date)
        stocks = nseList.get_stock_details_between_the_date(
            symbol, start_date=start, end_date=end
        )
        if data := stocks.get("data"):
            weekly_trend = s100.get_2_week_support_resistance(
                symbol=symbol, data=data, ref_date=ref_date
            )
            return symbol, weekly_trend
        return symbol, None

    # Loop through symbols concurrently
    with ThreadPoolExecutor(max_workers=10) as executor:
        futures = {executor.submit(process_sr_symbol, sym): sym for sym in symbols}
        for future in as_completed(futures):
            try:
                sym, result = future.result()
                if result:
                    symbolSR[sym] = result
            except Exception as e:
                print(f"Error fetching SR for {futures[future]}: {e}")

    # Save only if we got something
    if symbolSR:
        folder_name = os.path.join(base_path, str(_date))
        os.makedirs(folder_name, exist_ok=True)

        file_path = os.path.join(folder_name, "sr.json")
        with open(file_path, "w", encoding="utf-8") as f:
            json.dump(symbolSR, f, ensure_ascii=False, indent=2)

        print(f"Support/Resistance data saved to: {file_path}")
    else:
        print("No support/resistance data generated, nothing saved.")


def fetch_and_save_indices(nseList):
    """Fetches all indices from NSE and saves them to the database, updating latest_index_data cache."""
    print("📅 [Periodic Index Update] Fetching index returns for sector indices...")
    try:
        indices_url = "https://www.nseindia.com/api/allIndices"
        indices_resp = nseList._rate_limited_get(url=indices_url, timeout=20)
        if indices_resp.ok:
            indices_list = indices_resp.json().get("data", [])
            index_data = {}
            timestamp_now = datetime.now().strftime("%d-%b-%Y %H:%M:%S")
            db = get_db_session()
            try:
                for item in indices_list:
                    index_name = item.get("index")
                    if index_name:
                        index_data[index_name] = safe_float(item.get("percentChange"))
                        
                        # Save index snapshot to database
                        snap = IndexSnapshot(
                            index_name=index_name,
                            timestamp=timestamp_now,
                            last_price=safe_float(item.get("last")),
                            percent_change=safe_float(item.get("percentChange")),
                            open=safe_float(item.get("open")),
                            high=safe_float(item.get("high")),
                            low=safe_float(item.get("low")),
                            prev_close=safe_float(item.get("previousClose"))
                        )
                        db.add(snap)
                db.commit()
                print(f"📊 [Periodic Index Update] Saved indices to DB. Nifty 50: {index_data.get('NIFTY 50', 0.0):+.2f}%")
            except Exception as db_err:
                db.rollback()
                print(f"⚠️ Error saving index snapshots to DB: {db_err}")
            finally:
                db.close()
                
            nseList.latest_index_data = index_data
            return index_data
        else:
            print(f"⚠️ Failed to fetch periodic indices: Status {indices_resp.status_code}")
    except Exception as err:
        print(f"⚠️ Error in fetch_and_save_indices: {err}")
    return getattr(nseList, "latest_index_data", {})


def run_periodic_indices_loop(nseList):
    """Periodically fetches indices and live analysis endpoints every 5 minutes"""
    print("🚀 Starting periodic indices and live analysis loop...")
    base_folder = os.getenv("BASE_FOLDER", "C:\\Users\\jp\\Desktop\\MomentumStocksFiner")
    
    # Fetch immediately at startup if market is open or forced
    if nseList.is_market_hours() or os.getenv("FORCE_RUN") == "true":
        fetch_and_save_indices(nseList)
        try:
            nseList.fetch_and_save_live_analysis(base_folder)
        except Exception as e:
            print(f"⚠️ Startup live analysis fetch error: {e}")
    
    while True:
        try:
            time.sleep(300) # Sleep for 5 minutes
            if nseList.is_market_hours() or os.getenv("FORCE_RUN") == "true":
                fetch_and_save_indices(nseList)
                try:
                    nseList.fetch_and_save_live_analysis(base_folder)
                except Exception as e:
                    print(f"⚠️ Periodic live analysis fetch error: {e}")
            else:
                print("⏰ Market closed or holiday. Skipping periodic updates.")
        except Exception as e:
            print(f"⚠️ Exception in run_periodic_indices_loop: {e}")
            time.sleep(10)


def run_main_scheduler_loop(momentum_queue_param, base_folder_param, nse_list_param=None):
    global momentum_queue
    momentum_queue = momentum_queue_param
    base_folder = base_folder_param
    
    if nse_list_param is not None:
        nseList = nse_list_param
    else:
        nseList = OptionsStockList()
        
    last_loaded_prev_day_date = None
    prev_day_cache = {}
    
    holidays = nseList.get_nse_holidays()
    nseList.holidays = holidays
    print(f"Loaded {len(holidays)} NSE holidays.")

    cached_symbols = []
    options_eligible_stocks = set()
    sector_constituents_cache = {}
    last_processed_sector_hour = -1
    executor = ThreadPoolExecutor(max_workers=8)

    # Pre-load options eligible stocks to configure cached_symbols and industry cache at startup
    try:
        opt_list = nseList.get_option_stocks_list()
        options_eligible_stocks = set(opt_list)
        cached_symbols = sorted(list(options_eligible_stocks))
        print(f"🎯 Loaded all {len(cached_symbols)} option-eligible stocks at startup.")
    except Exception as e:
        print(f"⚠️ Could not pre-load options stock list: {e}")

    # Fetch sectoral indices once at startup so the UI has immediate data
    if not getattr(nseList, "latest_index_data", {}):
        print("📅 [Startup] Fetching last closing index returns for sector indices...")
        fetch_and_save_indices(nseList)

    while True:
        try:
            _date = datetime.now().date()
            if str(_date) != last_loaded_prev_day_date:
                prev_day_cache = {}
                prev_day_cache_path = os.path.join(base_folder, str(_date), "prev_day_cache.json")
                if os.path.exists(prev_day_cache_path):
                    try:
                        with open(prev_day_cache_path, "r", encoding="utf-8") as f:
                            prev_day_cache = json.load(f)
                        print(f"✅ Loaded {len(prev_day_cache)} prev_day_cache entries from disk for {_date}.")
                    except Exception as e:
                        print(f"⚠️ Error loading prev_day_cache: {e}")
                last_loaded_prev_day_date = str(_date)
            now = datetime.now()
            next_time = get_next_trading_time(now, holidays)
            
            if next_time > now and os.getenv("FORCE_RUN") != "true":
                sleep_seconds = (next_time - now).total_seconds()
                print(f"⏰ Market closed. Sleeping until {next_time}")
                
                # Update market status
                nseList.market_status = {
                    "is_open": False,
                    "next_trading_time": next_time.strftime("%d-%b-%Y %H:%M:%S")
                }
                
                # Reset hour tracker for next trading day
                last_processed_sector_hour = -1
                
                time.sleep(sleep_seconds)
                
                # Fetch holidays again once a day during sleep to keep them fresh
                if sleep_seconds > 3600:
                    holidays = nseList.get_nse_holidays()
                    nseList.holidays = holidays
                continue

            # --- Within trading hours (starts at 9:12 AM) ---
            nseList.market_status = {
                "is_open": True,
                "next_trading_time": None
            }
            preOpenPath = os.path.join(base_folder, str(_date), "pre_open_fo.csv")
            if not os.path.exists(preOpenPath):
                print("📥 Downloading pre-open F&O CSV...")
                nseList.get_and_save_pre_open_fo_csv(_date, base_folder)

            # Fetch master options stock list in early morning once
            if not options_eligible_stocks:
                print("📥 Fetching master options stock list...")
                try:
                    opt_list = nseList.get_option_stocks_list()
                    options_eligible_stocks = set(opt_list)
                except Exception as e:
                    print(f"⚠️ Error fetching master options list: {e}")

            if not cached_symbols:
                if options_eligible_stocks:
                    cached_symbols = sorted(list(options_eligible_stocks))
                    print(f"🎯 Loaded all {len(cached_symbols)} option-eligible stocks as active symbols for monitoring!")
                else:
                    # Direct fallback if master options fetch failed
                    try:
                        opt_list = nseList.get_option_stocks_list()
                        options_eligible_stocks = set(opt_list)
                        cached_symbols = sorted(opt_list)
                        print(f"🎯 Loaded all {len(cached_symbols)} option-eligible stocks via fallback!")
                    except Exception as ex:
                        print(f"⚠️ Failed to load option stock list: {ex}")
                        time.sleep(10)
                        continue

            symbols = cached_symbols

            # 📊 Pre-calculate Support & Resistance for ALL 211+ Option Stocks once in the early morning
            srPath = os.path.join(base_folder, str(_date), "sr.json")
            if not os.path.exists(srPath):
                calib_list = list(options_eligible_stocks) if options_eligible_stocks else symbols
                print(f"📊 [Pre-Open Calibration] Calculating 20-day Swing S/R for ALL {len(calib_list)} option stocks once for the day...")
                os.makedirs(os.path.dirname(srPath), exist_ok=True)
                get_symbol_support_and_save_local(_date, calib_list, base_path=base_folder)

            # If we are still in the pre-open period (before 09:15 AM), sleep until the market opens
            now_time = datetime.now()
            market_open_time = now_time.replace(hour=9, minute=15, second=0, microsecond=0)
            if now_time < market_open_time:
                sleep_sec = (market_open_time - now_time).total_seconds()
                print(f"⏰ Pre-open calibration completed successfully!")
                print(f"🎯 Filtered Momentum List ({len(cached_symbols)} symbols): {cached_symbols}")
                print(f"⏰ Sleeping {sleep_sec:.1f}s until the market opens at 9:15:00 AM...")
                time.sleep(sleep_sec)

            # Re-read symbols from cached_symbols (since they might have been dynamically extended!)
            symbols = cached_symbols

            # Fetch expiry dates once for this round
            print("📅 Fetching option contract expiry dates once for this round...")
            expiry_data = nseList._get_option_chain_contract_info("RELIANCE")
            if not expiry_data:
                expiry_data = nseList._get_option_chain_contract_info("NIFTY")
            
            if not expiry_data:
                print("⚠️ Failed to retrieve option expiry dates, retrying round in 10s...")
                time.sleep(10)
                continue

            print(f"📅 Using near-month options expiry: {expiry_data[0] if expiry_data else 'N/A'}")

            # Fetch index returns from cache (populated by the periodic thread)
            index_data = getattr(nseList, "latest_index_data", {})
            if not index_data:
                # If cache is empty, do a quick fetch
                print("📅 [Fallback] Fetching live index returns for sector indices...")
                index_data = fetch_and_save_indices(nseList)

            futures = []
            for symbol in symbols:
                futures.append(executor.submit(process_symbol, symbol, nseList, expiry_data,
                                                prev_day_cache, base_folder, _date, index_data))
                # Spaced submission allows thread scheduling; global rate-limiter spaces API requests
                # time.sleep(2)

            for future in as_completed(futures):
                try:
                    print(future.result())
                except Exception as e:
                    print(f"Error in future processing symbol: {e}")

            # Save prev_day_cache to disk after the round
            try:
                prev_day_cache_path = os.path.join(base_folder, str(_date), "prev_day_cache.json")
                os.makedirs(os.path.dirname(prev_day_cache_path), exist_ok=True)
                with open(prev_day_cache_path, "w", encoding="utf-8") as f:
                    json.dump(prev_day_cache, f, ensure_ascii=False, indent=2)
            except Exception as e:
                print(f"⚠️ Error saving prev_day_cache to disk: {e}")

            now2 = datetime.now()
            print("time taken for the round>> ", now2-now)
            time.sleep(30)

        except Exception as e:
            print(f"🔥 Critical error in main loop: {e}")
            print("Retrying in 60 seconds...")
            time.sleep(60)


if __name__ == "__main__":
    import queue
    import threading
    from MomentumWorker import momentum_worker_loop

    base_folder = "C:\\Users\\jp\\Desktop\\MomentumStocksFiner"
    nseList = OptionsStockList()
    
    q = queue.Queue()
    
    worker_thread = threading.Thread(
        target=momentum_worker_loop,
        args=(q, base_folder, nseList),
        daemon=True
    )
    worker_thread.start()
    
    run_main_scheduler_loop(q, base_folder, nseList)
