from sqlalchemy import Column, Integer, String, Float, DateTime, ForeignKey, Text, Boolean, func
from database import Base

class StockMetadata(Base):
    __tablename__ = "stock_metadata"

    symbol = Column(String, primary_key=True, index=True)
    sector = Column(String, nullable=True)
    industry = Column(String, nullable=True)
    daily_support = Column(Float, default=0.0)
    daily_resistance = Column(Float, default=0.0)
    daily_atr = Column(Float, default=0.0)
    daily_rsi = Column(Float, default=50.0)
    daily_adx = Column(Float, default=0.0)
    daily_macd = Column(Float, default=0.0)
    daily_macd_signal = Column(Float, default=0.0)
    daily_macd_hist = Column(Float, default=0.0)
    daily_bb_upper = Column(Float, default=0.0)
    daily_bb_middle = Column(Float, default=0.0)
    daily_bb_lower = Column(Float, default=0.0)
    daily_ichimoku_tenkan = Column(Float, default=0.0)
    daily_ichimoku_kijun = Column(Float, default=0.0)
    daily_supertrend = Column(Float, default=0.0)
    daily_supertrend_dir = Column(Integer, default=1)
    daily_ema_9 = Column(Float, default=0.0)
    daily_ema_21 = Column(Float, default=0.0)
    daily_ema_50 = Column(Float, default=0.0)
    daily_ema_200 = Column(Float, default=0.0)
    daily_camarilla_r1 = Column(Float, default=0.0)
    daily_camarilla_r2 = Column(Float, default=0.0)
    daily_camarilla_r3 = Column(Float, default=0.0)
    daily_camarilla_r4 = Column(Float, default=0.0)
    daily_camarilla_s1 = Column(Float, default=0.0)
    daily_camarilla_s2 = Column(Float, default=0.0)
    daily_camarilla_s3 = Column(Float, default=0.0)
    daily_camarilla_s4 = Column(Float, default=0.0)
    
    # New Standard Daily Pivot Points
    daily_pivot_pp = Column(Float, default=0.0)
    daily_pivot_r1 = Column(Float, default=0.0)
    daily_pivot_r2 = Column(Float, default=0.0)
    daily_pivot_r3 = Column(Float, default=0.0)
    daily_pivot_s1 = Column(Float, default=0.0)
    daily_pivot_s2 = Column(Float, default=0.0)
    daily_pivot_s3 = Column(Float, default=0.0)
    
    last_updated = Column(DateTime, default=func.now(), onupdate=func.now())

class IntradaySnapshot(Base):
    __tablename__ = "intraday_snapshots"

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String, ForeignKey("stock_metadata.symbol", ondelete="CASCADE"), index=True)
    timestamp = Column(String, nullable=False) # e.g. "04-Jun-2026 10:10:48"
    price = Column(Float, nullable=False)
    volume = Column(Float, default=0.0)
    vwap = Column(Float, default=0.0)
    future_price = Column(Float, default=0.0)
    ce_coi = Column(Integer, default=0)
    pe_coi = Column(Integer, default=0)
    max_ce_strike = Column(Float, default=0.0)
    max_pe_strike = Column(Float, default=0.0)
    
    # Extended quote & trade metrics
    open = Column(Float, default=0.0)
    high = Column(Float, default=0.0)
    low = Column(Float, default=0.0)
    prev_close = Column(Float, default=0.0)
    change = Column(Float, default=0.0)
    p_change = Column(Float, default=0.0)
    fifty_two_week_high = Column(Float, default=0.0)
    fifty_two_week_low = Column(Float, default=0.0)
    
    total_buy_qty = Column(Float, default=0.0)
    total_sell_qty = Column(Float, default=0.0)
    delivery_qty = Column(Float, default=0.0)
    delivery_pct = Column(Float, default=0.0)
    rsi_5m = Column(Float, nullable=True)
    
    # 5m Indicators
    ema_9_5m = Column(Float, nullable=True)
    ema_21_5m = Column(Float, nullable=True)
    ema_50_5m = Column(Float, nullable=True)
    ema_200_5m = Column(Float, nullable=True)
    macd_5m = Column(Float, nullable=True)
    macd_signal_5m = Column(Float, nullable=True)
    macd_hist_5m = Column(Float, nullable=True)
    bb_upper_5m = Column(Float, nullable=True)
    bb_middle_5m = Column(Float, nullable=True)
    bb_lower_5m = Column(Float, nullable=True)
    ichimoku_tenkan_5m = Column(Float, nullable=True)
    ichimoku_kijun_5m = Column(Float, nullable=True)
    supertrend_5m = Column(Float, nullable=True)
    supertrend_dir_5m = Column(Integer, nullable=True)
    vwap_upper_band_5m = Column(Float, nullable=True)
    vwap_lower_band_5m = Column(Float, nullable=True)
    stoch_rsi_k_5m = Column(Float, nullable=True)
    stoch_rsi_d_5m = Column(Float, nullable=True)
    
    # Advanced 5m Indicators
    adx_5m = Column(Float, nullable=True)
    plus_di_5m = Column(Float, nullable=True)
    minus_di_5m = Column(Float, nullable=True)
    rvol_5m = Column(Float, nullable=True)
    cmf_5m = Column(Float, nullable=True)
    mfi_5m = Column(Float, nullable=True)
    bb_width_5m = Column(Float, nullable=True)
    atr_5m = Column(Float, nullable=True)
    orb_high_15m = Column(Float, nullable=True)
    orb_low_15m = Column(Float, nullable=True)
    pcr_5m = Column(Float, nullable=True)

class BreakoutSignal(Base):
    __tablename__ = "breakout_signals"

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String, ForeignKey("stock_metadata.symbol", ondelete="CASCADE"), index=True)
    timestamp = Column(String, nullable=False) # e.g. "04-Jun-2026 10:10:48"
    strategy = Column(String, nullable=False) # 'S1', 'S2', 'S3', 'S4'
    signal_type = Column(String, nullable=False) # 'BREAKOUT', 'BREAKDOWN', 'CONTINUATION', 'REVERSAL'
    score = Column(Integer, default=0)
    price = Column(Float, nullable=False)
    suggested_sl = Column(Float, default=0.0)
    suggested_target = Column(Float, default=0.0)
    reasons = Column(Text, nullable=True)
    future_discount_pct = Column(Float, default=0.0)
    trading_premium_pct = Column(Float, default=0.0)
    ce_coi = Column(Integer, default=0)
    pe_coi = Column(Integer, default=0)
    vwap = Column(Float, default=0.0)
    vwap_status = Column(String, default="Consolidated")

class IndexSnapshot(Base):
    __tablename__ = "index_snapshots"

    id = Column(Integer, primary_key=True, autoincrement=True)
    index_name = Column(String, nullable=False, index=True)
    timestamp = Column(String, nullable=False)
    last_price = Column(Float, default=0.0)
    percent_change = Column(Float, default=0.0)
    open = Column(Float, default=0.0)
    high = Column(Float, default=0.0)
    low = Column(Float, default=0.0)
    prev_close = Column(Float, default=0.0)


class MarketOISpurtSnapshot(Base):
    __tablename__ = "market_oi_spurt_snapshots"

    id = Column(Integer, primary_key=True, autoincrement=True)
    timestamp = Column(String, nullable=False, index=True)
    symbol = Column(String, nullable=False, index=True)
    latest_oi = Column(Integer, default=0)
    prev_oi = Column(Integer, default=0)
    change_in_oi = Column(Integer, default=0)
    pct_change_in_oi = Column(Float, default=0.0)
    volume = Column(Integer, default=0)
    fut_value = Column(Float, default=0.0)
    opt_value = Column(Float, default=0.0)
    prem_value = Column(Float, default=0.0)
    total_value = Column(Float, default=0.0)
    underlying_value = Column(Float, default=0.0)


class MarketContractSpurtSnapshot(Base):
    __tablename__ = "market_contract_spurt_snapshots"

    id = Column(Integer, primary_key=True, autoincrement=True)
    timestamp = Column(String, nullable=False, index=True)
    symbol = Column(String, nullable=False, index=True)
    expiry_date = Column(String, nullable=True)
    instrument = Column(String, nullable=True)
    option_type = Column(String, nullable=True)  # "Call", "Put", "-" (for futures)
    strike_price = Column(Float, default=0.0)
    ltp = Column(Float, default=0.0)
    p_change = Column(Float, default=0.0)
    prev_close = Column(Float, default=0.0)
    prev_oi = Column(Integer, default=0)
    latest_oi = Column(Integer, default=0)
    change_in_oi = Column(Integer, default=0)
    p_change_in_oi = Column(Float, default=0.0)
    volume = Column(Integer, default=0)
    turnover = Column(Float, default=0.0)
    prem_turnover = Column(Float, default=0.0)
    spurt_type = Column(String, nullable=False) # e.g. "Rise-in-OI-Rise"


class OneWayMomentumSignal(Base):
    __tablename__ = "oneway_momentum_signals"

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String, nullable=False, index=True)
    timestamp = Column(String, nullable=False, index=True)
    score = Column(Integer, default=0)
    price = Column(Float, nullable=False)
    vwap = Column(Float, default=0.0)
    vwap_status = Column(String, default="Consolidated")
    oi_spurt_pct = Column(Float, default=0.0)
    turnover = Column(Float, default=0.0)
    volume = Column(Integer, default=0)
    direction = Column(String, nullable=False) # "BULLISH", "BEARISH"
    reasons = Column(Text, nullable=True)
    tech_indicator_rank = Column(String, default="N/A")
    tech_score_ratio = Column(String, default="N/A")
    pre_open_gap_pct = Column(Float, default=0.0)
    volume_breakout_ratio = Column(Float, default=0.0)
    is_52wk_high = Column(Boolean, default=False)
    market_breadth_ratio = Column(Float, default=0.0)
    is_morning_prediction = Column(Boolean, default=False, nullable=True)

