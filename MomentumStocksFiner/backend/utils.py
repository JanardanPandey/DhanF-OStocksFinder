from datetime import date, timedelta
import sys
sys.stdout.reconfigure(encoding='utf-8')

from OptionChainAnalysis import *
import pandas as pd
class Stock100DayOps():
    def __init__(self):
        pass

    def _get_last_two_week_date_range(self,ref_date=None):
        if ref_date is None:
            ref_date = date.today()

        # current week ka Monday
        current_monday = ref_date - timedelta(days=ref_date.weekday())

        # last week (Monday–Friday)
        last_monday = current_monday - timedelta(days=7)
        last_friday = last_monday + timedelta(days=4)

        # second last week (Monday–Friday)
        second_last_monday = last_monday - timedelta(days=7)
        second_last_friday = second_last_monday + timedelta(days=4)

        return second_last_monday, second_last_friday, last_monday, last_friday, current_monday

    def _get_last_100_date_range(self,ref_date = None):
        if ref_date is None:
            ref_date = date.today()
        current_date = ref_date.strftime("%d-%m-%Y")
        # Optimized: 70 calendar days provides ~44-48 trading sessions (ideal for indicator warmup & 20-day swing)
        _70_before = ref_date-timedelta(days=70)
        date_of_70day_before = _70_before.strftime("%d-%m-%Y")
        return date_of_70day_before,current_date
    
    def _get_weekly_aggregates(self, week_df):
        if week_df.empty:
            return None
        
        week_df = week_df.sort_values('date')
        return {
            'open'  : float(week_df.iloc[0]['open']),
            'high'  : float(week_df['high'].max()),
            'low'   : float(week_df['low'].min()),
            'close' : float(week_df.iloc[-1]['close']),
            'volume': int(week_df['volume'].sum()),
            'vwap'  : float((week_df['vwap'] * week_df['volume']).sum() / week_df['volume'].sum())
        }
    def _get_weekly_support_resistance(self,agg1, agg2):
        """
        Generate support & resistance levels based on 2 weekly candles.
        week1 and week2 should be dicts with keys: open, high, low, close.
        """



        # Extract values for readability
        o1, h1, l1, c1 = agg1['open'], agg1['high'], agg1['low'], agg1['close']
        o2, h2, l2, c2 = agg2['open'], agg2['high'], agg2['low'], agg2['close']


        # Identify candle colors
        is_week1_bullish = c1 > o1
        is_week2_bullish = c2 > o2
        is_week1_bearish = c1 < o1
        is_week2_bearish = c2 < o2

        # --- CASE 1: Both Bullish ---
        if is_week1_bullish and is_week2_bullish and (o2 >= o1):
            resistance = max(h1, h2)
            support = min(o2, c2, l2)
            pattern = "BULLISH"

        # --- CASE 2: Both Bearish ---
        elif is_week1_bearish and is_week2_bearish and (c2 <=c1):
            support = min(l1, l2)
            resistance = max(o2, c2, h2)
            pattern = "BEARISH"

        # --- CASE 3: Mixed / Others ---
        else:
            support = min(l1, l2)
            resistance = max(h1, h2,c1,c2,o1,o2)
            pattern = "UNKNOWN"
        
        return {
            "pattern": pattern,
            "support": float(round(support, 2)),
            "resistance": float(round(resistance, 2))
        }


    def update_support_resistance(self, sr_data, agg_current):
        """
        Update daily support & resistance based on weekly support/resistance breakouts or reversals.

        Args:
            sr_data (dict): Must contain 'weekly_support' and 'weekly_resistance'
            current_week_df (pd.DataFrame): Must contain columns 'date','open','high','low','close','volume','vwap'
        """

        current_week = agg_current

        support = float(sr_data.get('weekly_support', 0))
        resistance = float(sr_data.get('weekly_resistance', 0))

        # --- Default daily S/R ---
        sr_data["reason"] = ""
        sr_data["daily_support"] = current_week["low"] if current_week else 0
        sr_data["daily_resistance"] = current_week["high"] if current_week else 0

        # --- Small % buffer for fakeouts ---
        support_buffer = support * 0.01   # 1%
        resistance_buffer = resistance * 0.01


        # 1️⃣ Weekly Support Break (Bearish Breakout)
        if (
            current_week and current_week["close"] < support and
            (support - current_week["close"]) >= support_buffer   # at least 1% below support
        ):
            sr_data["daily_resistance"] = support
            sr_data["daily_support"] = current_week["low"]
            sr_data["reason"] = "Weekly-Support Break"

        # 2️⃣ Weekly Resistance Break (Bullish Breakout)
        elif ( current_week and 
            current_week["close"] > resistance and
            (current_week["close"] - resistance) >= resistance_buffer
        ):
            sr_data["daily_support"] = resistance
            sr_data["daily_resistance"] = current_week["high"]
            sr_data["reason"] = "Weekly-Resistance Break"

        # 3️⃣ Weekly Support Reversal (Bullish reversal from support)
        elif ( current_week and
            (current_week["low"] <= support + support_buffer) and
            current_week["close"] > current_week["low"]
        ):
            sr_data["daily_support"] = support
            sr_data["daily_resistance"] = current_week["high"]
            sr_data["reason"] = "Weekly-Support Reversal"

        # 4️⃣ Weekly Resistance Reversal (Bearish reversal from resistance)
        elif ( current_week and
            (current_week["high"] >= resistance - resistance_buffer) and
            current_week["close"] < current_week["high"]
        ):
            sr_data["daily_support"] = current_week["low"]
            sr_data["daily_resistance"] = resistance

            sr_data["reason"] = "Weekly-Resistance Reversal"

        return sr_data


    def get_2_week_support_resistance(self, symbol, data, ref_date = None):
        """
        Calculates highly accurate Support & Resistance using the 20-day Swing High & Low
        (1-month Donchian Channel) combined with Daily Indicators (RSI, ADX, ATR, MACD).
        """
        df = pd.DataFrame(data)
        df["date"] = pd.to_datetime(df["CH_TIMESTAMP"], format='%Y-%m-%d')

        df = df.sort_values('date').reset_index(drop=True)
        df = df.rename(columns={
                'CH_OPENING_PRICE': 'open',
                'CH_TRADE_HIGH_PRICE': 'high',
                'CH_TRADE_LOW_PRICE': 'low',
                'CH_CLOSING_PRICE': 'close',
                'CH_TOT_TRADED_QTY': 'volume',
                'VWAP':'vwap'
        })
        df = df[['date','open','high','low','close','volume','vwap']].copy()
        
        # Calculate Daily Indicators
        daily_indicators = {
            "RSI_14": 50.0,
            "ADX_14": 0.0,
            "ATR_14": 0.0,
            "MACD": 0.0,
            "MACD_Signal": 0.0,
            "MACD_Hist": 0.0,
            "five_day_range_pct": 0.0,
            
            # New daily indicators
            "daily_bb_upper": 0.0,
            "daily_bb_middle": 0.0,
            "daily_bb_lower": 0.0,
            "daily_ichimoku_tenkan": 0.0,
            "daily_ichimoku_kijun": 0.0,
            "daily_supertrend": 0.0,
            "daily_supertrend_dir": 1,
            "daily_ema_9": 0.0,
            "daily_ema_21": 0.0,
            "daily_ema_50": 0.0,
            "daily_ema_200": 0.0,
            
            # Camarillas
            "daily_camarilla_r1": 0.0,
            "daily_camarilla_r2": 0.0,
            "daily_camarilla_r3": 0.0,
            "daily_camarilla_r4": 0.0,
            "daily_camarilla_s1": 0.0,
            "daily_camarilla_s2": 0.0,
            "daily_camarilla_s3": 0.0,
            "daily_camarilla_s4": 0.0,

            # Standard Pivot Points
            "daily_pivot_pp": 0.0,
            "daily_pivot_r1": 0.0,
            "daily_pivot_r2": 0.0,
            "daily_pivot_r3": 0.0,
            "daily_pivot_s1": 0.0,
            "daily_pivot_s2": 0.0,
            "daily_pivot_s3": 0.0
        }
        try:
            comp_date = ref_date if ref_date else date.today()
            prev_date = pd.to_datetime(comp_date) - timedelta(days=1)
            df_before = df[df['date'] <= prev_date]
            if len(df_before) >= 5:
                last_5 = df_before.tail(5)
                min_low = pd.to_numeric(last_5['low']).min()
                max_high = pd.to_numeric(last_5['high']).max()
                if min_low > 0:
                    daily_indicators["five_day_range_pct"] = round((max_high - min_low) / min_low * 100, 2)
        except Exception as e:
            print(f"Error calculating 5-day range for {symbol}: {e}")

        # Camarillas & Standard Pivots calculated from the previous day's OHLC
        try:
            comp_date = ref_date if ref_date else date.today()
            comp_datetime = pd.to_datetime(comp_date)
            df_closed = df[df['date'] < comp_datetime]
            if not df_closed.empty:
                last_day = df_closed.iloc[-1]
                h_val = float(last_day['high'])
                l_val = float(last_day['low'])
                c_val = float(last_day['close'])
                
                # Camarilla calculations
                daily_indicators["daily_camarilla_r4"] = round(c_val + (h_val - l_val) * 1.1 / 2, 2)
                daily_indicators["daily_camarilla_r3"] = round(c_val + (h_val - l_val) * 1.1 / 4, 2)
                daily_indicators["daily_camarilla_r2"] = round(c_val + (h_val - l_val) * 1.1 / 6, 2)
                daily_indicators["daily_camarilla_r1"] = round(c_val + (h_val - l_val) * 1.1 / 12, 2)
                daily_indicators["daily_camarilla_s1"] = round(c_val - (h_val - l_val) * 1.1 / 12, 2)
                daily_indicators["daily_camarilla_s2"] = round(c_val - (h_val - l_val) * 1.1 / 6, 2)
                daily_indicators["daily_camarilla_s3"] = round(c_val - (h_val - l_val) * 1.1 / 4, 2)
                daily_indicators["daily_camarilla_s4"] = round(c_val - (h_val - l_val) * 1.1 / 2, 2)

                # Standard Pivot Point calculations
                pp_val = (h_val + l_val + c_val) / 3.0
                daily_indicators["daily_pivot_pp"] = round(pp_val, 2)
                daily_indicators["daily_pivot_r1"] = round(2.0 * pp_val - l_val, 2)
                daily_indicators["daily_pivot_r2"] = round(pp_val + (h_val - l_val), 2)
                daily_indicators["daily_pivot_r3"] = round(h_val + 2.0 * (pp_val - l_val), 2)
                daily_indicators["daily_pivot_s1"] = round(2.0 * pp_val - h_val, 2)
                daily_indicators["daily_pivot_s2"] = round(pp_val - (h_val - l_val), 2)
                daily_indicators["daily_pivot_s3"] = round(l_val - 2.0 * (h_val - pp_val), 2)
        except Exception as cam_err:
            print(f"Error calculating daily levels for {symbol}: {cam_err}")

        try:
            import pandas_ta as ta
            df.ta.rsi(length=14, append=True)
            df.ta.macd(fast=12, slow=26, signal=9, append=True)
            df.ta.adx(length=14, append=True)
            df.ta.atr(length=14, append=True)
            df.ta.ema(length=9, append=True)
            df.ta.ema(length=21, append=True)
            df.ta.ema(length=50, append=True)
            df.ta.ema(length=200, append=True)
            df.ta.bbands(length=20, std=2, append=True)
            try:
                df.ta.supertrend(length=10, multiplier=3.0, append=True)
            except Exception as se:
                pass
                
            # Ichimoku rolling calculations
            df['tenkan'] = (df['high'].rolling(window=9).max() + df['low'].rolling(window=9).min()) / 2
            df['kijun'] = (df['high'].rolling(window=26).max() + df['low'].rolling(window=26).min()) / 2
            
            if not df.empty:
                latest = df.iloc[-1]
                daily_indicators["RSI_14"] = round(float(latest.get('RSI_14', 50.0)), 2)
                daily_indicators["ADX_14"] = round(float(latest.get('ADX_14', 0.0)), 2)
                daily_indicators["ATR_14"] = round(float(latest.get('ATRr_14', 0.0)), 2)
                daily_indicators["MACD"] = round(float(latest.get('MACD_12_26_9', 0.0)), 2)
                daily_indicators["MACD_Signal"] = round(float(latest.get('MACDs_12_26_9', 0.0)), 2)
                daily_indicators["MACD_Hist"] = round(float(latest.get('MACDh_12_26_9', 0.0)), 2)
                
                # EMAs
                daily_indicators["daily_ema_9"] = round(float(latest.get('EMA_9', latest['close'])), 2)
                daily_indicators["daily_ema_21"] = round(float(latest.get('EMA_21', latest['close'])), 2)
                daily_indicators["daily_ema_50"] = round(float(latest.get('EMA_50', latest['close'])), 2)
                daily_indicators["daily_ema_200"] = round(float(latest.get('EMA_200', latest['close'])), 2)
                
                # Bollinger Bands
                daily_indicators["daily_bb_upper"] = round(float(latest.get('BBU_20_2.0', latest['close'])), 2)
                daily_indicators["daily_bb_middle"] = round(float(latest.get('BBM_20_2.0', latest['close'])), 2)
                daily_indicators["daily_bb_lower"] = round(float(latest.get('BBL_20_2.0', latest['close'])), 2)
                
                # Ichimoku
                daily_indicators["daily_ichimoku_tenkan"] = round(float(latest.get('tenkan', latest['close'])), 2)
                daily_indicators["daily_ichimoku_kijun"] = round(float(latest.get('kijun', latest['close'])), 2)
                
                # Supertrend
                daily_indicators["daily_supertrend"] = round(float(latest.get('SUPERT_10_3.0', latest['close'])), 2)
                daily_indicators["daily_supertrend_dir"] = int(latest.get('SUPERTd_10_3.0', 1))
        except Exception as e:
            print(f"Error calculating TA for {symbol}: {e}")

        # --- 20-Day Swing High/Low Support & Resistance (1-Month Donchian Channel) ---
        comp_date = ref_date if ref_date else date.today()
        comp_datetime = pd.to_datetime(comp_date)
        
        # Isolate fully closed historical candles strictly before the comparison date
        df_closed = df[df['date'] < comp_datetime].copy()
        if len(df_closed) < 20:
            df_closed = df.copy() # Fallback

        last_20 = df_closed.tail(20)
        swing_high = float(last_20['high'].max())
        swing_low = float(last_20['low'].min())

        weekly_support = float(round(swing_low, 2))
        weekly_resistance = float(round(swing_high, 2))

        # Identify Candlestick Patterns on the last 3 closed daily candles to identify trend or reversal
        def check_candlestick_pattern(df_hist):
            if len(df_hist) < 3:
                return "No Pattern"
                
            last_3 = df_hist.tail(3)
            o1, h1, l1, c1 = float(last_3.iloc[0]['open']), float(last_3.iloc[0]['high']), float(last_3.iloc[0]['low']), float(last_3.iloc[0]['close'])
            o2, h2, l2, c2 = float(last_3.iloc[1]['open']), float(last_3.iloc[1]['high']), float(last_3.iloc[1]['low']), float(last_3.iloc[1]['close'])
            o3, h3, l3, c3 = float(last_3.iloc[2]['open']), float(last_3.iloc[2]['high']), float(last_3.iloc[2]['low']), float(last_3.iloc[2]['close'])
            
            body3 = abs(c3 - o3)
            range3 = h3 - l3
            lower_wick3 = min(o3, c3) - l3
            upper_wick3 = h3 - max(o3, c3)
            
            body2 = abs(c2 - o2)
            
            # Doji
            if range3 > 0 and body3 <= 0.1 * range3:
                return "Doji (Indecision)"
                
            # Hammer (Bullish Reversal)
            if body3 > 0 and lower_wick3 > 2 * body3 and upper_wick3 < body3:
                return "Hammer (Bullish Reversal)"
                
            # Shooting Star (Bearish Reversal)
            if body3 > 0 and upper_wick3 > 2 * body3 and lower_wick3 < body3:
                return "Shooting Star (Bearish Reversal)"
                
            # Bullish Engulfing (Bullish Reversal/Trend)
            if c3 > o3 and c2 < o2 and o3 < c2 and c3 > o2:
                return "Bullish Engulfing (Bullish Reversal)"
                
            # Bearish Engulfing (Bearish Reversal/Trend)
            if c3 < o3 and c2 > o2 and o3 > c2 and c3 < o2:
                return "Bearish Engulfing (Bearish Reversal)"
                
            # Morning Star (Bullish Reversal)
            if c1 < o1 and body2 < 0.3 * abs(c1 - o1) and c3 > o3 and c3 > ((o1 + c1) / 2):
                return "Morning Star (Bullish Reversal)"
                
            # Evening Star (Bearish Reversal)
            if c1 > o1 and body2 < 0.3 * abs(c1 - o1) and c3 < o3 and c3 < ((o1 + c1) / 2):
                return "Evening Star (Bearish Reversal)"
                
            # Piercing Line (Bullish Reversal)
            if c2 < o2 and o3 < c2 and c3 > ((o2 + c2) / 2) and c3 < o2:
                return "Piercing Line (Bullish Reversal)"
                
            # Dark Cloud Cover (Bearish Reversal)
            if c2 > o2 and o3 > c2 and c3 < ((o2 + c2) / 2) and c3 > o2:
                return "Dark Cloud Cover (Bearish Reversal)"
                
            # Fallback based on simple trend of the last 2 candles
            if c3 > c2 and c2 > c1:
                return "Upward Trend"
            elif c3 < c2 and c2 < c1:
                return "Downward Trend"
                
            return "No Pattern"

        # Construct final output dictionary
        responseData = {
            "support": weekly_support,
            "resistance": weekly_resistance,
            "candle_pattern": check_candlestick_pattern(df_closed)
        }
        
        # Append Daily Indicators
        responseData.update(daily_indicators)
        return responseData

    def back_Test_last_2_week_trend(self, symbol, data):
        df = pd.DataFrame(data)
        df["date"] = pd.to_datetime(df["CH_TIMESTAMP"], format='%Y-%m-%d')

        df = df.sort_values('date').reset_index(drop=True)
        df = df.rename(columns={
            'CH_OPENING_PRICE': 'open',
            'CH_TRADE_HIGH_PRICE': 'high',
            'CH_TRADE_LOW_PRICE': 'low',
            'CH_CLOSING_PRICE': 'close',
            'CH_TOT_TRADED_QTY': 'volume',
            'VWAP': 'vwap'
        })

        # keep only relevant columns
        df = df[['date', 'open', 'high', 'low', 'close', 'volume', 'vwap']].copy()
        df['date_str'] = df['date'].dt.strftime('%Y-%m-%d')

        # get date ranges
        second_last_monday, second_last_friday, last_monday, last_friday, current_monday = \
            self._get_last_two_week_date_range()

        # ensure Timestamps
        second_last_monday = pd.to_datetime(second_last_monday)
        second_last_friday = pd.to_datetime(second_last_friday)
        last_monday = pd.to_datetime(last_monday)
        last_friday = pd.to_datetime(last_friday)
        current_monday = pd.to_datetime(current_monday)

        # filter current week
        current_week = df[df['date'] >= current_monday].copy()[:-1]

        # get 2-week S/R
        weekly_trend = self.get_2_week_support_resistance(symbol=symbol, data=data)

        if current_week.empty:
            weekly_trend = {"validation": "No Supportive Data in Current-week", **weekly_trend}

        else:
            if weekly_trend.get("weekly_signal") in ["BULLISH", "BEARISH"]:
                currentOHLC = self._get_weekly_aggregates(week_df=current_week)

                if weekly_trend["weekly_signal"] == "BULLISH" and (
                    currentOHLC['close'] >= weekly_trend.get("week2")["close"]
                ):
                    weekly_trend["validation"] = "PASSED"

                elif weekly_trend["weekly_signal"] == "BEARISH" and (
                    currentOHLC['close'] <= weekly_trend.get("week2")["close"]
                ):
                    weekly_trend["validation"] = "PASSED"

                else:
                    weekly_trend["validation"] = "FAILED"
            else:
                weekly_trend["validation"] = "NO SIGNAL"

        # final structured trend
        trend = {
            "symbol": symbol,
            "validation": weekly_trend.get("validation"),
            "weekly_support": weekly_trend.get("weekly_support"),
            "weekly_resistance": weekly_trend.get("weekly_resistance"),
            "daily_support": weekly_trend.get("daily_support"),
            "daily_resistance": weekly_trend.get("daily_resistance"),
            "weekly_signal": weekly_trend.get("weekly_signal"),
            "sr_pattern": weekly_trend.get("sr_pattern"),
            "candle_pattern": weekly_trend.get("candle_pattern"),
            "reason": weekly_trend.get("reason"),
        }
        return trend



if __name__ == '__main__':
    nseList = OptionsStockList()
    symbols = nseList.get_option_stocks_list()
    S100 = Stock100DayOps()
    # ref_date = date.today()-timedelta(days=3)
    start, end = S100._get_last_100_date_range()
    for symbol in symbols:
        stocks = nseList.get_stock_details_between_the_date(symbol, start_date=start, end_date=end)
        if data := stocks.get("data"):
            sr = S100.back_Test_last_2_week_trend(symbol=symbol,data=data)
            print(sr)
