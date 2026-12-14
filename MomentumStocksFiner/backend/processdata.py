import json
import math
def get_options_data(records, RS_strikes=None):
    timestamp = records.get("timestamp")
    LTP = records.get("underlyingValue")
    data = records.get("data", [])
    stockCEData = [d.get("CE") for d in data if d.get("CE")]
    stockPEData = [d.get("PE") for d in data if d.get("PE")]

    result = {
        "TIMESTAMP": timestamp,
        "LTP": LTP,
    }

    def find_by_strike(stockData, strike):
        for item in stockData:
            if item.get("strikePrice") == strike:
                return item
        return {}

    if RS_strikes:  # 🔹 Case 1: use existing strike mapping (from CSV headers)
        for key, strike in RS_strikes.items():
            try:
                strike = int(strike)
            except:
                continue
            if key.startswith("R"):  # Call side
                data_item = find_by_strike(stockCEData, strike)
            else:  # Put side
                data_item = find_by_strike(stockPEData, strike)

            if data_item:
                result[f"{key}_OI_AT_{strike}"] = data_item.get("openInterest")
                # result[f"{key}_OI_CHANGE_AT_{strike}"] = data_item.get("changeinOpenInterest")
                result[f"{key}_OI_%CHANGE_AT_{strike}"] = round(float(data_item.get("pchangeinOpenInterest",0)),2)
                # result[f"{key}_impliedVolatility_AT_{strike}"] = round(float(data_item.get("impliedVolatility",0)),2)
                result[f"{key}_totalTradedVolume_{strike}"] = data_item.get("totalTradedVolume")


    else:  # 🔹 Case 2: compute fresh R0–R5 / S0–S5 dynamically around LTP
        # ---- CE side ----
        index = 0
        while index < len(stockCEData):
          if stockCEData[index].get("strikePrice") >= LTP:
              r = []
              for offset in range(-1, 2):  # from index-1 to index+1
                  pos = index + offset
                  if 0 <= pos < len(stockCEData):
                      r.append(stockCEData[pos])
                  else:
                      r.append({})  # fallback empty dict if out of range

              for i, item in enumerate(r):
                  strike = item.get("strikePrice", f"NA{i}")  # placeholder if missing
                  result[f"R{i}_OI_AT_{strike}"] = item.get("openInterest", 0)
                  # result[f"R{i}_OI_CHANGE_AT_{strike}"] = item.get("changeinOpenInterest", 0)
                  result[f"R{i}_OI_%CHANGE_AT_{strike}"] = round(float(item.get("pchangeinOpenInterest", 0)), 2)
                  # result[f"R{i}_impliedVolatility_AT_{strike}"] = round(float(item.get("impliedVolatility", 0)), 2)
                  result[f"R{i}_totalTradedVolume_{strike}"] = item.get("totalTradedVolume", 0)

              break
          index += 1
        # ---- PE side ----
        index = 0
        while index < len(stockPEData):
          if stockPEData[index].get("strikePrice") >= LTP:
              s = []
              for offset in range(0, -3, -1):  # index to index-5
                  pos = index + offset
                  if 0 <= pos < len(stockPEData):
                      s.append(stockPEData[pos])
                  else:
                      s.append({})  # pad with empty dict

              for i, item in enumerate(s):
                  strike = item.get("strikePrice", f"NA{i}")
                  result[f"S{i}_OI_AT_{strike}"] = item.get("openInterest", 0)
                  # result[f"S{i}_OI_CHANGE_AT_{strike}"] = item.get("changeinOpenInterest", 0)
                  result[f"S{i}_OI_%CHANGE_AT_{strike}"] = round(float(item.get("pchangeinOpenInterest", 0)), 2)
                  # result[f"S{i}_impliedVolatility_AT_{strike}"] = round(float(item.get("impliedVolatility", 0)), 2)
                  result[f"S{i}_totalTradedVolume_{strike}"] = item.get("totalTradedVolume", 0)

              break
          index += 1
    return result


def get_future_data(future_data):
    future = {}
    future["future_price"] = future_data.get("lastPrice")
    future["percentage_change_future_price"] = future_data.get("pChange")
    return future
def get_stock_data(stock_data):
    stock_detail = {}
    stock_detail["current_price"] = stock_data.get("lastPrice")
    stock_detail["price_percentage_change"]= stock_data.get("pChange")
    stock_detail["price_previous_close"] = stock_data.get("previousClose")
    stock_detail["vwap"] = stock_data.get("vwap")
    # stock_detail["day_high"] = stock_data.get("intraDayHighLow",{}).get("max")
    # stock_detail["day_low"] = stock_data.get("intraDayHighLow",{}).get("min")
    # stock_detail["prev_day_open"] = stock_data.get("prev_day",{}).get("CH_OPENING_PRICE")
    # stock_detail["prev_day_close"] = stock_data.get("prev_day",{}).get("CH_CLOSING_PRICE")
    stock_detail["prev_day_high"] = stock_data.get("prev_day",{}).get("CH_TRADE_HIGH_PRICE")
    stock_detail["prev_day_low"] = stock_data.get("prev_day",{}).get("CH_TRADE_LOW_PRICE")
    stock_detail["prev_day_vwap"] = stock_data.get("prev_day",{}).get("VWAP")
    # stock_detail["prev_day_52week_high"] = stock_data.get("prev_day",{}).get("CH_52WEEK_HIGH_PRICE")
    # stock_detail["prev_day_52week_low"] = stock_data.get("prev_day",{}).get("CH_52WEEK_LOW_PRICE")
    # stock_detail["week_high"] = stock_data.get("weekHighLow",{}).get("max")
    # stock_detail["week_low"] = stock_data.get("weekHighLow",{}).get("min")
    stock_detail["sector"] = stock_data.get("sector")
    stock_detail["industry"] = stock_data.get("industry")
    stock_detail["basicIndustry"] = stock_data.get("basicIndustry")
    return stock_detail

def get_traded_data(traded_data):
    # Defensive check to avoid breaking if input is None or not a dict
    if not isinstance(traded_data, dict):
        return {}

    # Extract nested dictionaries once
    market_data = traded_data.get("marketDeptOrderBook", {})
    trade_info = market_data.get("tradeInfo", {})
    dp_data = traded_data.get("securityWiseDP", {})

    buy = market_data.get("totalBuyQuantity", 0)
    sell = market_data.get("totalSellQuantity", 0)

    # Safely calculate buy/sell ratio
    if sell != 0:
        buy_sell_ratio = round(buy / sell, 2)
    else:
        buy_sell_ratio = 0  # Or 0 or float('inf'), depending on your use case

    # Prepare enriched data dictionary
    enriched_data = {
        "buy_sell_ratio": buy_sell_ratio,
        "traded_volume_lakh": trade_info.get("totalTradedVolume", 0),
        "traded_value": trade_info.get("totalTradedValue", 0),
        "securityWiseDP_quantity_traded": dp_data.get("quantityTraded", 0),
        "securityWiseDP_deliveryToTradedQuantity_percentage": dp_data.get("deliveryToTradedQuantity", 0),
    }

    return enriched_data
