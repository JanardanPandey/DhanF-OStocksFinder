import { useState, useEffect, useRef, useMemo } from 'react';
import { 
  Activity, 
  TrendingUp, 
  TrendingDown, 
  Bell, 
  BellOff, 
  Clock, 
  ArrowUpRight, 
  ArrowDownRight, 
  Info, 
  LineChart, 
  RefreshCw, 
  X,
  Zap,
  FileSpreadsheet,
  LayoutGrid,
  ArrowLeft,
  ExternalLink,
  Briefcase
} from 'lucide-react';
import { createChart, ColorType, CandlestickSeries, HistogramSeries } from 'lightweight-charts';

// Types matching Backend Models
interface StockMetadata {
  symbol: string;
  sector: string;
  industry: string;
  daily_support: number;
  daily_resistance: number;
  daily_atr: number;
  daily_rsi: number;
  daily_adx: number;
  daily_macd: number;
  last_updated: string;
  price?: number;
  change?: number;
  p_change?: number;
}

interface BreakoutSignal {
  id: number;
  symbol: string;
  timestamp: string;
  strategy: string;
  signal_type: string;
  score: number;
  price: number;
  suggested_sl: number;
  suggested_target: number;
  reasons: string;
  future_discount_pct: number;
  trading_premium_pct: number;
  ce_coi?: number;
  pe_coi?: number;
  vwap?: number;
  vwap_status?: string;
}

interface OneWayMomentumSignal {
  id: number;
  symbol: string;
  timestamp: string;
  score: number;
  price: number;
  vwap: number;
  vwap_status: string;
  oi_spurt_pct: number;
  turnover: number;
  volume: number;
  direction: 'BULLISH' | 'BEARISH';
  reasons: string;
  is_oneway_trend?: boolean;
  oneway_correlation?: number;
  oneway_vwap_adherence?: number;
  oneway_max_drawdown?: number;
}

interface IntradaySnapshot {
  id: number;
  symbol: string;
  timestamp: string;
  price: number;
  volume: number;
  vwap: number;
  future_price: number;
  ce_coi: number;
  pe_coi: number;
  max_ce_strike: number;
  max_pe_strike: number;
  
  open?: number;
  high?: number;
  low?: number;
  prev_close?: number;
  change?: number;
  p_change?: number;
  fifty_two_week_high?: number;
  fifty_two_week_low?: number;
  total_buy_qty?: number;
  total_sell_qty?: number;
  delivery_qty?: number;
  delivery_pct?: number;
}

interface ToastMessage {
  id: string;
  title: string;
  message?: string;
  strategy?: string;
  trend?: string;
  price?: number;
  score?: number;
  timestamp: string;
  type: 'BULLISH' | 'BEARISH' | 'NEUTRAL';
  isRemoving?: boolean;
  reasons?: string;
}

const API_BASE_URL = `http://${window.location.hostname}:8000`;
const WS_URL = `ws://${window.location.hostname}:8000/ws/alerts`;

// Helper to get strategy full names
const getStrategyName = (strat: string) => {
  if (strat === 'S1') return 'Structural S/R';
  if (strat === 'S2') return 'PDH/PDL';
  if (strat === 'S3') return 'Last 15-Min Conf';
  if (strat === 'S4') return 'Option OI Wall';
  return strat;
};

// Helper to map macro/sector string and symbol to index names
const getSectorIndex = (macroStr: string | undefined | null, symbol: string): string => {
  const sym = symbol.toUpperCase().trim();
  const banking_symbols = new Set(["HDFCBANK", "ICICIBANK", "SBIN", "AXISBANK", "KOTAKBANK", "RBLBANK", "BANKBARODA", "FEDERALBNK", "AUBANK", "BANDHANBNK", "IDFCFIRSTB", "PNB", "BANKINDIA", "CANBK", "UNIONBANK"]);
  if (banking_symbols.has(sym)) {
    return "NIFTY BANK";
  }
  
  const financial_symbols = new Set(["RECLTD", "PFC", "CHOLAFIN", "MUTHOOTFIN", "LICHSGFIN", "M&MFIN", "SRTRANSFIN", "HDFCLIFE", "SBILIFE", "ICICIPRULI", "HDFCAMC", "NAM-INDIA", "BSE", "MCX"]);
  if (financial_symbols.has(sym)) {
    return "NIFTY FINANCIAL SERVICES";
  }

  if (!macroStr || macroStr === "Unknown") {
    return "NIFTY 50";
  }
  
  const macro_upper = String(macroStr).toUpperCase();
  
  if (macro_upper.includes("AUTO")) {
    return "NIFTY AUTO";
  } else if (macro_upper.includes("IT ") || macro_upper.includes("INFORMATION TECH") || macro_upper.includes("SOFTWARE")) {
    return "NIFTY IT";
  } else if (macro_upper.includes("PHARMA") || macro_upper.includes("HEALTH") || macro_upper.includes("MEDICINE")) {
    return "NIFTY PHARMA";
  } else if (macro_upper.includes("FMCG") || macro_upper.includes("CONSUMER GOODS") || macro_upper.includes("FOOD") || macro_upper.includes("BEVERAGE")) {
    return "NIFTY FMCG";
  } else if (macro_upper.includes("METAL") || macro_upper.includes("MINING") || macro_upper.includes("STEEL")) {
    return "NIFTY METAL";
  } else if (macro_upper.includes("REALTY") || macro_upper.includes("REAL ESTATE")) {
    return "NIFTY REALTY";
  } else if (macro_upper.includes("OIL") || macro_upper.includes("GAS") || macro_upper.includes("FUEL")) {
    return "NIFTY OIL & GAS";
  } else if (macro_upper.includes("POWER") || macro_upper.includes("ENERGY")) {
    return "NIFTY ENERGY";
  } else if (macro_upper.includes("MEDIA") || macro_upper.includes("ENTERTAINMENT")) {
    return "NIFTY MEDIA";
  } else if (macro_upper.includes("INFRA") || macro_upper.includes("CONSTRUCT") || macro_upper.includes("CAPITAL GOODS")) {
    return "NIFTY INFRASTRUCTURE";
  } else if (macro_upper.includes("FINAN")) {
    return "NIFTY FINANCIAL SERVICES";
  } else if (macro_upper.includes("CHEMICAL")) {
    return "NIFTY CHEMICALS";
  } else if (macro_upper.includes("CONSUMER DURABLE")) {
    return "NIFTY CONSUMER DURABLES";
  } else if (macro_upper.includes("CEMENT")) {
    return "NIFTY CEMENT";
  }
  
  return "NIFTY 50";
};

// Helper to parse "04-Jun-2026 10:10:48"
const parseTimestamp = (tsStr: string): Date => {
  try {
    const parts = tsStr.split(' ');
    if (parts.length < 2) return new Date();
    const dateParts = parts[0].split('-');
    const timeParts = parts[1].split(':');
    if (dateParts.length < 3 || timeParts.length < 3) return new Date();
    
    const day = parseInt(dateParts[0], 10);
    const monthStr = dateParts[1];
    const year = parseInt(dateParts[2], 10);
    
    const hour = parseInt(timeParts[0], 10);
    const minute = parseInt(timeParts[1], 10);
    const second = parseInt(timeParts[2], 10);
    
    const months: { [key: string]: number } = {
      Jan: 0, Feb: 1, Mar: 2, Apr: 3, May: 4, Jun: 5,
      Jul: 6, Aug: 7, Sep: 8, Oct: 9, Nov: 10, Dec: 11
    };
    const month = months[monthStr] !== undefined ? months[monthStr] : 0;
    return new Date(year, month, day, hour, minute, second);
  } catch (e) {
    return new Date();
  }
};



// CSV-like Table Columns Configuration
const columns = [
  { key: 'date', label: 'Date' },
  { key: 'timestamp', label: 'Timestamp' },
  { key: 'symbol', label: 'Symbol' },
  { key: 'macro', label: 'Macro (Sector)' },
  { key: 'price', label: 'Latest Price' },
  { key: 'score', label: 'Score' },
  { key: 'rsi', label: 'Daily RSI' },
  { key: 'adx', label: 'Daily ADX' },
  { key: 'atr', label: 'Daily ATR' },
  { key: 'futureDiscount', label: 'Future Discount' },
  { key: 'tradingPremium', label: 'Trading Premium' },
  { key: 'suggestedSL', label: 'Suggested SL' },
  { key: 'suggestedTarget', label: 'Suggested Target' },
  { key: 'ceCoi', label: 'Call OI Change' },
  { key: 'peCoi', label: 'Put OI Change' },
  { key: 'vwap', label: '5m VWAP' },
  { key: 'vwapStatus', label: 'VWAP Status' },
  { key: 's2Type', label: 'PDH/PDL Type' },
  { key: 's2Time', label: 'PDH/PDL Time' },
  { key: 's1Type', label: 'Structural S/R Type' },
  { key: 's1Time', label: 'Structural S/R Time' },
  { key: 's4Type', label: 'Option OI Wall Type' },
  { key: 's4Time', label: 'Option OI Wall Time' },
  { key: 's3Type', label: 'Last 15-Min Conf Type' },
  { key: 's3Time', label: 'Last 15-Min Conf Time' },
  { key: 'reasons', label: 'Reason / Comments' }
];

// Heatmap Tile Color and Text contrast scaling function
const getHeatmapStyle = (pct: number) => {
  const limit = 3.0; // color intensity maxes out at +/- 3%
  const absPct = Math.min(Math.abs(pct), limit);
  const ratio = absPct / limit;
  
  if (pct > 0) {
    return {
      backgroundColor: `rgba(34, 197, 94, ${0.15 + ratio * 0.75})`,
      color: ratio > 0.55 ? '#ffffff' : 'var(--text-primary)',
      border: `1px solid rgba(34, 197, 94, ${0.3 + ratio * 0.6})`
    };
  } else if (pct < 0) {
    return {
      backgroundColor: `rgba(239, 68, 68, ${0.15 + ratio * 0.75})`,
      color: ratio > 0.55 ? '#ffffff' : 'var(--text-primary)',
      border: `1px solid rgba(239, 68, 68, ${0.3 + ratio * 0.6})`
    };
  } else {
    return {
      backgroundColor: 'var(--bg-secondary)',
      color: 'var(--text-secondary)',
      border: '1px solid var(--border-color)'
    };
  }
};

const BROAD_INDICES = ['NIFTY 50', 'NIFTY NEXT 50', 'NIFTY 100', 'NIFTY 200', 'NIFTY 500', 'NIFTY MIDCAP 50', 'NIFTY SMALLCAP 50', 'NIFTY MIDCAP 100', 'NIFTY SMALLCAP 100'];
const SECTOR_INDICES = ['NIFTY BANK', 'NIFTY AUTO', 'NIFTY FMCG', 'NIFTY IT', 'NIFTY MEDIA', 'NIFTY METAL', 'NIFTY PHARMA', 'NIFTY REALTY', 'NIFTY PRIVATE BANK', 'NIFTY PSU BANK', 'NIFTY FINANCIAL SERVICES', 'NIFTY OIL & GAS', 'NIFTY HEALTHCARE', 'NIFTY CONSUMER DURABLES'];

// Interactive Local Candlestick Chart using lightweight-charts
function TradingViewChart({ 
  symbol, 
  history = [], 
  height = 400, 
  loading = false
}: { 
  symbol: string; 
  history?: IntradaySnapshot[]; 
  height?: number; 
  loading?: boolean;
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<any>(null);
  const legendId = useMemo(() => `legend_${Math.random().toString(36).substring(2, 9)}`, [symbol]);



  // Group snapshot ticks to 5-minute OHLC candles
  const candleData = useMemo(() => {
    if (!history || history.length === 0) return [];
    
    // Sort chronologically by timestamp
    const sortedSnaps = [...history].map(s => ({
      ...s,
      parsedTime: parseTimestamp(s.timestamp)
    })).sort((a, b) => a.parsedTime.getTime() - b.parsedTime.getTime());
    
    const intervalMinutes = 5;
    const candlesMap: { [key: string]: {
      time: number;
      prices: number[];
      volumes: number[];
    } } = {};
    
    sortedSnaps.forEach(snap => {
      const d = snap.parsedTime;
      const timeMs = Date.UTC(
        d.getFullYear(),
        d.getMonth(),
        d.getDate(),
        d.getHours(),
        d.getMinutes(),
        d.getSeconds()
      );
      const bucketMs = Math.floor(timeMs / (intervalMinutes * 60 * 1000)) * (intervalMinutes * 60 * 1000);
      const key = bucketMs.toString();
      
      if (!candlesMap[key]) {
        candlesMap[key] = {
          time: Math.floor(bucketMs / 1000), // Unix timestamp in seconds
          prices: [],
          volumes: []
        };
      }
      
      candlesMap[key].prices.push(snap.price);
      candlesMap[key].volumes.push(snap.volume || 0);
    });
    
    const sortedKeys = Object.keys(candlesMap).sort((a, b) => Number(a) - Number(b));
    let prevClose: number | null = null;
    
    return sortedKeys.map(key => {
      const bucket = candlesMap[key];
      const prices = bucket.prices;
      const volumes = bucket.volumes;
      
      const open = prevClose !== null ? prevClose : prices[0];
      const close = prices[prices.length - 1];
      const high = Math.max(open, close, ...prices);
      const low = Math.min(open, close, ...prices);
      
      prevClose = close;
      
      return {
        time: bucket.time as any,
        open,
        high,
        low,
        close,
        volume: volumes.reduce((sum, v) => sum + v, 0)
      };
    });
  }, [history, symbol]);

  const formatVolume = (vol: number) => {
    if (vol >= 10000000) return `${(vol / 10000000).toFixed(2)}Cr`;
    if (vol >= 100000) return `${(vol / 100000).toFixed(2)}L`;
    if (vol >= 1000) return `${(vol / 1000).toFixed(1)}K`;
    return vol.toFixed(0);
  };

  useEffect(() => {
    if (!containerRef.current || candleData.length === 0) return;

    // Clean up previous chart if it exists
    if (chartRef.current) {
      chartRef.current.remove();
      chartRef.current = null;
    }

    const container = containerRef.current;
    
    // Create the lightweight chart
    const chart = createChart(container, {
      width: container.clientWidth,
      height: height,
      layout: {
        background: { type: ColorType.Solid, color: 'transparent' },
        textColor: 'hsl(120, 40%, 12%)', // var(--text-primary)
      },
      grid: {
        vertLines: { color: 'rgba(120, 180, 120, 0.12)' },
        horzLines: { color: 'rgba(120, 180, 120, 0.12)' },
      },
      timeScale: {
        timeVisible: true,
        secondsVisible: false,
        borderColor: 'rgba(120, 180, 120, 0.3)',
      },
      rightPriceScale: {
        borderColor: 'rgba(120, 180, 120, 0.3)',
      }
    });

    chartRef.current = chart;

    // Add Candlestick series
    const candlestickSeries = chart.addSeries(CandlestickSeries, {
      upColor: '#15803d', // emerald green (var(--bullish))
      downColor: '#b91c1c', // red (var(--bearish))
      borderVisible: false,
      wickUpColor: '#15803d',
      wickDownColor: '#b91c1c',
    });

    candlestickSeries.setData(candleData);

    // Add Volume overlay series (bottom 20%)
    if (candleData.some(c => c.volume > 0)) {
      const volumeSeries = chart.addSeries(HistogramSeries, {
        color: 'rgba(120, 180, 120, 0.3)',
        priceFormat: {
          type: 'volume',
        },
        priceScaleId: '', // overlay mode
      });

      volumeSeries.priceScale().applyOptions({
        scaleMargins: {
          top: 0.8,
          bottom: 0,
        },
      });

      const volumeData = candleData.map(c => ({
        time: c.time,
        value: c.volume,
        color: c.close >= c.open ? 'rgba(21, 128, 61, 0.25)' : 'rgba(185, 28, 28, 0.25)'
      }));

      volumeSeries.setData(volumeData);
    }

    // Auto-fit scale to show all content
    chart.timeScale().fitContent();

    // Setup interactive OHLC legend overlay
    const legendEl = document.getElementById(legendId);
    const updateLegend = (candle: any) => {
      if (!legendEl || !candle) return;
      const isUp = candle.close >= candle.open;
      const color = isUp ? 'var(--bullish)' : 'var(--bearish)';
      legendEl.innerHTML = `
        <span style="font-weight: bold; color: var(--text-primary); margin-right: 8px">${symbol}</span>
        <span style="margin-right: 6px">O<span style="color: ${color}; font-weight: 500; margin-left: 2px">₹${candle.open.toFixed(1)}</span></span>
        <span style="margin-right: 6px">H<span style="color: ${color}; font-weight: 500; margin-left: 2px">₹${candle.high.toFixed(1)}</span></span>
        <span style="margin-right: 6px">L<span style="color: ${color}; font-weight: 500; margin-left: 2px">₹${candle.low.toFixed(1)}</span></span>
        <span style="margin-right: 6px">C<span style="color: ${color}; font-weight: 500; margin-left: 2px">₹${candle.close.toFixed(1)}</span></span>
        ${candle.volume > 0 ? `<span>V<span style="color: var(--text-secondary); font-weight: 500; margin-left: 2px">${formatVolume(candle.volume)}</span></span>` : ''}
      `;
    };

    // Initialize with last candle
    if (candleData.length > 0) {
      updateLegend(candleData[candleData.length - 1]);
    }

    // Subscribe to crosshair moves to update legend dynamically
    chart.subscribeCrosshairMove(param => {
      if (!legendEl) return;
      
      let candle = candleData[candleData.length - 1];
      if (param.time && param.point && param.point.x >= 0 && param.point.y >= 0) {
        const data = param.seriesData.get(candlestickSeries) as any;
        if (data) {
          const timeVal = typeof param.time === 'number' ? param.time : (param.time as any).timestamp;
          const match = candleData.find(c => c.time === timeVal);
          candle = {
            time: timeVal,
            open: data.open,
            high: data.high,
            low: data.low,
            close: data.close,
            volume: match ? match.volume : 0
          };
        }
      }
      updateLegend(candle);
    });

    const handleResize = () => {
      if (containerRef.current) {
        chart.applyOptions({ width: containerRef.current.clientWidth });
      }
    };

    window.addEventListener('resize', handleResize);

    return () => {
      window.removeEventListener('resize', handleResize);
      if (chartRef.current) {
        chartRef.current.remove();
        chartRef.current = null;
      }
    };
  }, [candleData, height, legendId, symbol]);

  // Clean TradingView URL
  const tvSymbol = symbol.toUpperCase().replace('&', '_');
  const tvUrl = `https://in.tradingview.com/chart/?symbol=NSE:${tvSymbol}`;

  if (loading) {
    return (
      <div style={{ height: `${height}px`, display: 'flex', alignItems: 'center', justifyContent: 'center', backgroundColor: 'var(--bg-card)', border: '1px solid var(--border-color)', borderRadius: '8px' }}>
        <RefreshCw size={24} className="spin" style={{ color: 'var(--accent-purple)', marginRight: '10px' }} />
        <span style={{ fontSize: '0.85rem', color: 'var(--text-secondary)' }}>Preparing Interactive Local Chart...</span>
      </div>
    );
  }

  if (candleData.length === 0) {
    return (
      <div style={{ 
        height: `${height}px`, 
        display: 'flex', 
        flexDirection: 'column',
        alignItems: 'center', 
        justifyContent: 'center', 
        backgroundColor: 'var(--bg-card)', 
        border: '1px solid var(--border-color)', 
        borderRadius: '8px',
        padding: '20px',
        textAlign: 'center',
        gap: '12px'
      }}>
        <div style={{ color: 'var(--text-muted)', fontSize: '0.85rem' }}>
          No local intraday snapshots available to draw candlesticks.
        </div>
        <a 
          href={tvUrl} 
          target="_blank" 
          rel="noopener noreferrer" 
          className="btn btn-primary"
          style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', fontSize: '0.85rem', padding: '6px 12px' }}
        >
          <ExternalLink size={14} />
          <span>Open in TradingView</span>
        </a>
      </div>
    );
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', width: '100%' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <div 
          id={legendId}
          style={{ 
            fontSize: '0.75rem', 
            color: 'var(--text-secondary)', 
            fontFamily: 'var(--font-mono)',
            display: 'flex',
            flexWrap: 'wrap',
            gap: '8px'
          }}
        >
          {/* Legend dynamically populated by JS */}
        </div>
        <a 
          href={tvUrl} 
          target="_blank" 
          rel="noopener noreferrer" 
          style={{ 
            display: 'inline-flex', 
            alignItems: 'center', 
            gap: '6px', 
            fontSize: '0.75rem', 
            color: 'var(--accent-purple)', 
            fontWeight: '600',
            textDecoration: 'none',
            padding: '4px 8px',
            borderRadius: '4px',
            backgroundColor: 'var(--accent-purple-glow)',
            transition: 'background-color 0.2s'
          }}
          onMouseEnter={(e) => e.currentTarget.style.backgroundColor = 'rgba(21, 128, 61, 0.25)'}
          onMouseLeave={(e) => e.currentTarget.style.backgroundColor = 'var(--accent-purple-glow)'}
        >
          <ExternalLink size={12} />
          <span>Open on TradingView</span>
        </a>
      </div>
      <div 
        ref={containerRef} 
        style={{ 
          width: '100%', 
          height: `${height}px`, 
          position: 'relative',
          backgroundColor: 'var(--bg-card)', 
          border: '1px solid var(--border-color)', 
          borderRadius: '8px',
          padding: '12px 4px 4px 4px',
          overflow: 'hidden'
        }} 
      />
    </div>
  );
}

function DraggableToast({ 
  toast, 
  onClose 
}: { 
  toast: ToastMessage; 
  onClose: () => void;
}) {
  const [position, setPosition] = useState({ x: 0, y: 0 });
  const [isDragging, setIsDragging] = useState(false);
  const dragStart = useRef({ x: 0, y: 0 });
  const toastRef = useRef<HTMLDivElement>(null);
  const [hasDragged, setHasDragged] = useState(false);

  useEffect(() => {
    if (hasDragged) return;
    
    // Default timer set to 8 seconds (custom timing to read reasons comfortably)
    const timer = setTimeout(() => {
      onClose();
    }, 8000);
    
    return () => clearTimeout(timer);
  }, [hasDragged, onClose]);

  const handleMouseDown = (e: React.MouseEvent) => {
    if ((e.target as HTMLElement).closest('.toast-close-btn')) {
      return;
    }
    setIsDragging(true);
    setHasDragged(true);
    
    let currentX = position.x;
    let currentY = position.y;
    
    if (!hasDragged && toastRef.current) {
      const rect = toastRef.current.getBoundingClientRect();
      currentX = rect.left;
      currentY = rect.top;
      setPosition({ x: currentX, y: currentY });
    }
    
    dragStart.current = {
      x: e.clientX - currentX,
      y: e.clientY - currentY
    };
    
    e.preventDefault();
  };

  useEffect(() => {
    const handleMouseMove = (e: MouseEvent) => {
      if (!isDragging) return;
      
      const newX = e.clientX - dragStart.current.x;
      const newY = e.clientY - dragStart.current.y;
      
      setPosition({ x: newX, y: newY });
    };

    const handleMouseUp = () => {
      if (isDragging) {
        setIsDragging(false);
      }
    };

    if (isDragging) {
      window.addEventListener('mousemove', handleMouseMove);
      window.addEventListener('mouseup', handleMouseUp);
    }

    return () => {
      window.removeEventListener('mousemove', handleMouseMove);
      window.removeEventListener('mouseup', handleMouseUp);
    };
  }, [isDragging]);

  const style: React.CSSProperties = hasDragged ? {
    position: 'fixed',
    left: `${position.x}px`,
    top: `${position.y}px`,
    zIndex: 9999,
    margin: 0,
    cursor: isDragging ? 'grabbing' : 'grab'
  } : {
    position: 'relative',
    cursor: 'grab'
  };

  return (
    <div 
      ref={toastRef}
      className={`toast ${toast.isRemoving ? 'removing' : ''} ${toast.type === 'BULLISH' ? 'toast-glow-bullish' : toast.type === 'BEARISH' ? 'toast-glow-bearish' : ''}`}
      style={{ display: 'flex', gap: '12px', padding: '16px', width: '380px', ...style }}
      onMouseDown={handleMouseDown}
    >
      <div className={`toast-icon-wrapper ${toast.type === 'BULLISH' ? 'bullish' : 'bearish'}`}>
        {toast.type === 'BULLISH' ? <ArrowUpRight size={18} /> : <ArrowDownRight size={18} />}
      </div>
      
      <div className="toast-content" style={{ flex: 1 }}>
        <div className="toast-header" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px' }}>
          <span className="toast-title" style={{ fontWeight: '800', fontSize: '1.1rem', color: 'var(--text-primary)' }}>{toast.title}</span>
          <span className="toast-time" style={{ fontWeight: 'bold', color: '#000000', fontSize: '0.75rem' }}>{toast.timestamp}</span>
        </div>
        <p className="toast-msg" style={{ fontSize: '0.8rem', color: 'var(--text-secondary)', lineHeight: '1.4' }}>
          {toast.strategy} <strong style={{ color: toast.type === 'BULLISH' ? 'var(--bullish)' : 'var(--bearish)', fontWeight: '800' }}>{toast.trend}</strong> triggered at ₹{toast.price?.toFixed(2)}. Score: {toast.score}
        </p>
        {toast.reasons && (
          <div style={{ 
            fontSize: '0.75rem', 
            color: 'var(--text-primary)', 
            backgroundColor: 'rgba(255, 255, 255, 0.04)', 
            padding: '6px 10px', 
            borderRadius: '4px', 
            marginTop: '8px', 
            borderLeft: `3px solid ${toast.type === 'BULLISH' ? 'var(--bullish)' : 'var(--bearish)'}`,
            lineHeight: '1.3'
          }}>
            <strong>Reason:</strong> {toast.reasons}
          </div>
        )}
      </div>
      
      <button className="toast-close-btn" onClick={(e) => { e.stopPropagation(); onClose(); }}>
        <X size={14} />
      </button>
    </div>
  );
}

export default function App() {
  // Navigation State
  const [currentPage, setCurrentPage] = useState<'dashboard' | 'history' | 'momentum' | 'delta_engines'>(() => {
    const params = new URLSearchParams(window.location.search);
    const tab = params.get('tab');
    if (tab === 'momentum') return 'delta_engines';
    return (tab === 'dashboard' || tab === 'history' || tab === 'delta_engines') ? tab : 'dashboard';
  });

  // Selected Stock metadata for detailed historical analysis or drawer view
  const [selectedStock, setSelectedStock] = useState<StockMetadata | null>(() => {
    const params = new URLSearchParams(window.location.search);
    const symbol = params.get('symbol');
    if (symbol) {
      return {
        symbol: symbol.toUpperCase(),
        sector: 'Unknown',
        industry: 'Unknown',
        daily_support: 0.0,
        daily_resistance: 0.0,
        daily_atr: 0.0,
        daily_rsi: 50.0,
        daily_adx: 0.0,
        daily_macd: 0.0,
        last_updated: new Date().toISOString()
      };
    }
    return null;
  });

  // Synchronize URL query parameters with active state
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    let changed = false;

    // Sync tab
    if (params.get('tab') !== currentPage) {
      params.set('tab', currentPage);
      changed = true;
    }

    // Sync symbol
    if (selectedStock) {
      if (params.get('symbol') !== selectedStock.symbol) {
        params.set('symbol', selectedStock.symbol);
        changed = true;
      }
    } else {
      if (params.has('symbol')) {
        params.delete('symbol');
        changed = true;
      }
    }

    if (changed) {
      const newUrl = `${window.location.pathname}?${params.toString()}`;
      window.history.replaceState({}, '', newUrl);
    }
  }, [currentPage, selectedStock]);

  // Data States
  const [stocks, setStocks] = useState<StockMetadata[]>([]);
  const [signals, setSignals] = useState<BreakoutSignal[]>([]);
  const [momentumSignals, setMomentumSignals] = useState<OneWayMomentumSignal[]>([]);
  const [stockHistory, setStockHistory] = useState<IntradaySnapshot[]>([]);
  const [selectedStockBreakouts, setSelectedStockBreakouts] = useState<BreakoutSignal[]>([]);
  const [loadingMomentum, setLoadingMomentum] = useState(true);

  // Delta sorting, filtering, and deduplication states
  const [deltaSortConfig, setDeltaSortConfig] = useState<{ key: keyof OneWayMomentumSignal; direction: 'asc' | 'desc' | null }>({ key: 'timestamp', direction: 'desc' });
  const [deltaColumnFilters, setDeltaColumnFilters] = useState<{ [key: string]: string }>({});
  const [deltaRemoveDuplicates, setDeltaRemoveDuplicates] = useState(true);


  
  // UI states
  const [loadingSignals, setLoadingSignals] = useState(true);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const [loadingStockBreakouts, setLoadingStockBreakouts] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  
  // View states
  const [viewMode, setViewMode] = useState<'table' | 'cards' | 'heatmap'>('table');
  const [detailTab, setDetailTab] = useState<'chart' | 'metrics' | 'breakouts' | 'snapshots'>('chart');
  
  // Filter States
  const [selectedStrategy, setSelectedStrategy] = useState('ALL');
  const [selectedType, setSelectedType] = useState('ALL');
  const [selectedSector, setSelectedSector] = useState<string>('ALL');
  
  // Custom Table Columns Sorting and Filtering
  const [sortConfig, setSortConfig] = useState<{ key: string; direction: 'asc' | 'desc' | null }>({ key: 'timestamp', direction: 'desc' });
  // const [momentumSortConfig, setMomentumSortConfig] = useState<{ key: keyof OneWayMomentumSignal; direction: 'asc' | 'desc' | null }>({ key: 'timestamp', direction: 'desc' });
  const [columnFilters, setColumnFilters] = useState<{ [key: string]: string }>({});
  
  // WebSocket and Notification States
  const [wsConnected, setWsConnected] = useState(false);
  const [wsConnecting, setWsConnecting] = useState(true);
  const [notificationsEnabled, setNotificationsEnabled] = useState(false);
  const [toasts, setToasts] = useState<ToastMessage[]>([]);
  
  const wsRef = useRef<WebSocket | null>(null);
  const reconnectTimeoutRef = useRef<number | null>(null);
  const reconnectDelayRef = useRef(1000);
  const recentAlertsRef = useRef<{ [key: string]: number }>({});

  // Market Status & Sectoral Indices States
  const [marketStatus, setMarketStatus] = useState<{ is_open: boolean; next_trading_time: string | null; server_time: string }>({
    is_open: true,
    next_trading_time: null,
    server_time: ''
  });
  const [indices, setIndices] = useState<{ [key: string]: number }>({});

  // Date Navigation & Heatmap History States
  const getTodayDateString = () => {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  };

  const [selectedDate, setSelectedDate] = useState<string>(getTodayDateString());
  const [availableDates, setAvailableDates] = useState<string[]>([]);

  const formatDisplayDate = (dateStr: string) => {
    try {
      const parts = dateStr.split('-');
      if (parts.length < 3) return dateStr;
      const year = parseInt(parts[0], 10);
      const month = parseInt(parts[1], 10) - 1;
      const day = parseInt(parts[2], 10);
      const date = new Date(year, month, day);
      return date.toLocaleDateString('en-US', { weekday: 'short', day: '2-digit', month: 'short', year: 'numeric' });
    } catch (e) {
      return dateStr;
    }
  };

  const fetchMarketStatus = async () => {
    try {
      const response = await fetch(`${API_BASE_URL}/api/v1/market-status`);
      if (response.ok) {
        const data = await response.json();
        setMarketStatus(data);
        return data;
      }
    } catch (err) {
      console.error('Error fetching market status:', err);
    }
    return null;
  };

  const fetchIndices = async () => {
    try {
      let url = `${API_BASE_URL}/api/v1/indices`;
      if (selectedDate !== getTodayDateString()) {
        url = `${API_BASE_URL}/api/v1/indices/history?date=${selectedDate}`;
      }
      const response = await fetch(url);
      if (response.ok) {
        const data = await response.json();
        if (Array.isArray(data)) {
          // Historical data snapshot list, map to {[index_name]: percent_change} using the latest for each index
          const mapped: { [key: string]: number } = {};
          // Sort ascending so latest entries overwrite earlier ones
          data.forEach((item: any) => {
            mapped[item.index_name] = item.percent_change;
          });
          setIndices(mapped);
        } else {
          setIndices(data);
        }
      }
    } catch (err) {
      console.error('Error fetching indices performance:', err);
    }
  };

  const fetchAvailableDates = async () => {
    try {
      const response = await fetch(`${API_BASE_URL}/api/v1/breakouts/dates`);
      if (response.ok) {
        const datesList = await response.json();
        const todayStr = getTodayDateString();
        
        // Ensure today's date is always present in the selection dropdown
        const updatedDates = [...datesList];
        if (!updatedDates.includes(todayStr)) {
          updatedDates.unshift(todayStr);
        }
        setAvailableDates(updatedDates);
      }
    } catch (err) {
      console.error('Error fetching available breakout dates:', err);
    }
  };

  const handlePrevDay = () => {
    const currentIndex = availableDates.indexOf(selectedDate);
    if (currentIndex >= 0 && currentIndex < availableDates.length - 1) {
      setSelectedDate(availableDates[currentIndex + 1]);
    } else {
      try {
        const d = new Date(selectedDate);
        d.setDate(d.getDate() - 1);
        setSelectedDate(`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`);
      } catch (e) {}
    }
  };

  const handleNextDay = () => {
    const currentIndex = availableDates.indexOf(selectedDate);
    if (currentIndex > 0) {
      setSelectedDate(availableDates[currentIndex - 1]);
    } else {
      try {
        const d = new Date(selectedDate);
        d.setDate(d.getDate() + 1);
        setSelectedDate(`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`);
      } catch (e) {}
    }
  };

  // Ask for browser notification permission
  const requestNotificationPermission = async () => {
    if (!('Notification' in window)) {
      alert('This browser does not support desktop notifications');
      return;
    }
    
    const permission = await Notification.requestPermission();
    if (permission === 'granted') {
      setNotificationsEnabled(true);
      showDesktopNotification('System Alert Enabled', 'You will now receive desktop alerts for live stock breakouts.');
    } else {
      setNotificationsEnabled(false);
    }
  };

  // Check initial notification state
  useEffect(() => {
    if ('Notification' in window) {
      setNotificationsEnabled(Notification.permission === 'granted');
    }
  }, []);

  // Fetch initial REST data
  const fetchStocks = async () => {
    try {
      const response = await fetch(`${API_BASE_URL}/api/v1/stocks`);
      if (response.ok) {
        const data = await response.json();
        setStocks(data);
        
        // If we loaded a stock symbol from URL but sector/industry is Unknown, resolve it from fetched list
        setSelectedStock(prev => {
          if (prev && prev.sector === 'Unknown') {
            const match = data.find((s: StockMetadata) => s.symbol.toUpperCase() === prev.symbol.toUpperCase());
            if (match) return match;
          }
          return prev;
        });
      }
    } catch (error) {
      console.error('Error fetching stock list:', error);
    }
  };

  const fetchSignals = async () => {
    try {
      const response = await fetch(`${API_BASE_URL}/api/v1/breakouts?date=${selectedDate}`);
      if (response.ok) {
        const data = await response.json();
        setSignals(data);
      }
    } catch (error) {
      console.error('Error fetching recent breakout signals:', error);
    } finally {
      setLoadingSignals(false);
    }
  };

  const fetchMomentumSignals = async (silent = false) => {
    try {
      if (!silent) setLoadingMomentum(true);
      const response = await fetch(`${API_BASE_URL}/api/v1/momentum/signals?date=${selectedDate}`);
      if (response.ok) {
        const data = await response.json();
        setMomentumSignals(data);
      }
    } catch (error) {
      console.error('Error fetching momentum signals:', error);
    } finally {
      if (!silent) setLoadingMomentum(false);
    }
  };

  const refreshAllData = async () => {
    setRefreshing(true);
    await Promise.all([
      fetchStocks(), 
      fetchSignals(), 
      fetchAvailableDates(), 
      fetchMomentumSignals()
    ]);
    setRefreshing(false);
  };

  // Sync state back from URL on back/forward browser navigation
  useEffect(() => {
    const handlePopState = () => {
      const params = new URLSearchParams(window.location.search);
      const tab = params.get('tab');
      const symbol = params.get('symbol');
      
      const targetPage = (tab === 'dashboard' || tab === 'history' || tab === 'delta_engines') ? tab : (tab === 'momentum' ? 'delta_engines' : 'dashboard');
      setCurrentPage(targetPage);
      
      if (symbol) {
        setSelectedStock(prev => {
          if (prev && prev.symbol === symbol.toUpperCase()) return prev;
          const match = stocks.find(s => s.symbol.toUpperCase() === symbol.toUpperCase());
          if (match) return match;
          return {
            symbol: symbol.toUpperCase(),
            sector: 'Unknown',
            industry: 'Unknown',
            daily_support: 0.0,
            daily_resistance: 0.0,
            daily_atr: 0.0,
            daily_rsi: 50.0,
            daily_adx: 0.0,
            daily_macd: 0.0,
            last_updated: new Date().toISOString()
          };
        });
      } else {
        setSelectedStock(null);
      }
    };

    window.addEventListener('popstate', handlePopState);
    return () => window.removeEventListener('popstate', handlePopState);
  }, [stocks]);

  // Fetch signals & indices when selectedDate changes
  useEffect(() => {
    setLoadingSignals(true);
    fetchSignals();
    fetchIndices();
    fetchMomentumSignals();
  }, [selectedDate]);

  useEffect(() => {
    fetchStocks();
    fetchAvailableDates();
    fetchMarketStatus();
    
    const interval = setInterval(async () => {
      const status = await fetchMarketStatus();
      if (status && !status.is_open) {
        // Market is closed, skip further fetching to avoid reloads/flicker
        return;
      }
      fetchIndices();
      // Periodically refresh signals if looking at today
      if (selectedDate === getTodayDateString()) {
        fetchSignals();
        fetchMomentumSignals(true);
      }
    }, 30000);
    
    // Cleanup WebSockets on unmount
    return () => {
      clearInterval(interval);
      if (wsRef.current) {
        wsRef.current.close();
      }
      if (reconnectTimeoutRef.current) {
        window.clearTimeout(reconnectTimeoutRef.current);
      }
    };
  }, [selectedDate]);

  // Fetch historical snapshots & breakouts when stock is selected
  useEffect(() => {
    if (!selectedStock) return;
    
    const fetchHistory = async () => {
      setLoadingHistory(true);
      try {
        const response = await fetch(`${API_BASE_URL}/api/v1/stocks/${selectedStock.symbol}/history?limit=500`);
        if (response.ok) {
          const data = await response.json();
          setStockHistory(data);
        }
      } catch (error) {
        console.error(`Error fetching history for ${selectedStock.symbol}:`, error);
      } finally {
        setLoadingHistory(false);
      }
    };

    const fetchStockBreakouts = async () => {
      setLoadingStockBreakouts(true);
      try {
        const response = await fetch(`${API_BASE_URL}/api/v1/breakouts?symbol=${selectedStock.symbol}&limit=100`);
        if (response.ok) {
          const data = await response.json();
          setSelectedStockBreakouts(data);
        }
      } catch (error) {
        console.error(`Error fetching breakouts for ${selectedStock.symbol}:`, error);
      } finally {
        setLoadingStockBreakouts(false);
      }
    };

    fetchHistory();
    fetchStockBreakouts();
    setDetailTab('chart');
  }, [selectedStock]);

  // Connect to live updates WebSocket
  useEffect(() => {
    let isUnmounted = false;

    const connectWS = () => {
      if (isUnmounted) return;
      setWsConnecting(true);
      console.log('🔌 Connecting to WebSocket...', WS_URL);
      
      const socket = new WebSocket(WS_URL);
      wsRef.current = socket;
      
      socket.onopen = () => {
        if (isUnmounted) {
          socket.close();
          return;
        }
        console.log('✅ WebSocket Connected');
        setWsConnected(true);
        setWsConnecting(false);
        reconnectDelayRef.current = 1000;
      };
      
      socket.onmessage = (event) => {
        if (isUnmounted) return;
        try {
          const payload = JSON.parse(event.data);
          console.log('📥 WebSocket Message:', payload);
          
          if (payload.event === 'new_breakout' && payload.data) {
            const signal: BreakoutSignal = {
              id: Date.now(),
              symbol: payload.data.symbol,
              timestamp: payload.data.timestamp,
              strategy: payload.data.triggers?.[0]?.split(':')[0] || 'S1',
              signal_type: payload.data.trend || 'BREAKOUT',
              score: payload.data.score || 0,
              price: payload.data.latest_price || 0,
              suggested_sl: payload.data.suggested_sl || 0,
              suggested_target: payload.data.suggested_target || 0,
              reasons: payload.data.reasons || '',
              future_discount_pct: payload.data.future_discount_pct || 0,
              trading_premium_pct: payload.data.trading_premium_pct || 0,
              ce_coi: payload.data.ce_coi || 0,
              pe_coi: payload.data.pe_coi || 0,
              vwap: payload.data.vwap || 0.0,
              vwap_status: payload.data.vwap_status || 'Consolidated'
            };
            
            if (selectedDate === getTodayDateString()) {
              setSignals(prev => [signal, ...prev]);
            }
            fetchStocks();

            const isBullish = ['BREAKOUT', 'CONTINUATION', 'BULLISH'].some(x => signal.signal_type.toUpperCase().includes(x));
            const signalTypeDesc = signal.signal_type.replace('_', ' ');
            const strategyName = getStrategyName(signal.strategy);
            const emoji = isBullish ? '🟢 🚀' : '🔴 📉';
            
            // Check for duplicate popup notifications within 15 seconds
            const alertKey = `${signal.symbol}-${signal.signal_type}-${signal.strategy}`.toLowerCase();
            const now = Date.now();
            const lastAlertTime = recentAlertsRef.current[alertKey];
            
            // Prune old entries (> 60s) to keep memory clean
            const entryLimit = now - 60000;
            Object.keys(recentAlertsRef.current).forEach(k => {
              if (recentAlertsRef.current[k] < entryLimit) {
                delete recentAlertsRef.current[k];
              }
            });

            if (lastAlertTime && (now - lastAlertTime) < 15000) {
              console.log(`🚫 Deduplicated WebSocket popup alert for ${alertKey}`);
            } else {
              recentAlertsRef.current[alertKey] = now;
              
              addToast({
                id: `${Date.now()}-${Math.random()}`,
                title: `${emoji} ${signal.symbol}`,
                strategy: strategyName,
                trend: signal.signal_type.toUpperCase().replace('_', ' '),
                price: signal.price,
                score: signal.score,
                timestamp: new Date().toLocaleTimeString(),
                type: isBullish ? 'BULLISH' : 'BEARISH',
                reasons: signal.reasons
              });

              if (Notification.permission === 'granted') {
                showDesktopNotification(
                  `${emoji} ${signal.symbol} - ${strategyName} ${signalTypeDesc}`,
                  `Price: ₹${signal.price.toFixed(2)} | Score: ${signal.score} | Reasons: ${signal.reasons}`
                );
              }
            }
          } else if (payload.event === 'oneway_momentum' && payload.data) {
            const signal: OneWayMomentumSignal = {
              id: payload.data.id || Date.now(),
              symbol: payload.data.symbol,
              timestamp: payload.data.timestamp,
              score: payload.data.score || 0,
              price: payload.data.price || 0,
              vwap: payload.data.vwap || 0,
              vwap_status: payload.data.vwap_status || '',
              oi_spurt_pct: payload.data.oi_spurt_pct || 0,
              turnover: payload.data.turnover || 0,
              volume: payload.data.volume || 0,
              direction: payload.data.direction,
              reasons: payload.data.reasons || '',
              is_oneway_trend: payload.data.is_oneway_trend,
              oneway_correlation: payload.data.oneway_correlation,
              oneway_vwap_adherence: payload.data.oneway_vwap_adherence,
              oneway_max_drawdown: payload.data.oneway_max_drawdown
            };
            
            if (selectedDate === getTodayDateString()) {
              setMomentumSignals(prev => [signal, ...prev]);
            }
            fetchStocks();

            const isBullish = signal.direction === 'BULLISH';
            const baseEmoji = isBullish ? '🟢 🚀' : '🔴 📉';

            let emoji = baseEmoji;
            let strategyName = 'One-Way Momentum';
            let alertTitle = `${emoji} ${signal.symbol} ONE-WAY`;
            let desktopTitle = `${emoji} ${signal.symbol} - One-Way Momentum ${signal.direction}`;
            let desktopBody = `Price: ₹${signal.price.toFixed(2)} | Score: ${signal.score}/10 | Reasons: ${signal.reasons}`;
            
            addToast({
              id: `${Date.now()}-${Math.random()}`,
              title: alertTitle,
              strategy: strategyName,
              trend: signal.direction,
              price: signal.price,
              score: signal.score,
              timestamp: new Date().toLocaleTimeString(),
              type: isBullish ? 'BULLISH' : 'BEARISH',
              reasons: signal.reasons
            });

            if (Notification.permission === 'granted') {
              showDesktopNotification(desktopTitle, desktopBody);
            }
          }
        } catch (err) {
          console.error('Error parsing WebSocket message:', err);
        }
      };
      
      socket.onerror = (error) => {
        if (isUnmounted) return;
        console.error('⚠️ WebSocket error:', error);
      };
      
      socket.onclose = () => {
        if (isUnmounted) {
          console.log('🔌 WebSocket connection closed intentionally (cleaned up).');
          return;
        }
        console.log('🔌 WebSocket disconnected. Reconnecting...');
        setWsConnected(false);
        setWsConnecting(false);
        
        const delay = reconnectDelayRef.current;
        reconnectDelayRef.current = Math.min(delay * 2, 30000);
        
        reconnectTimeoutRef.current = window.setTimeout(() => {
          connectWS();
        }, delay);
      };
    };

    connectWS();

    return () => {
      isUnmounted = true;
      if (wsRef.current) {
        wsRef.current.close();
      }
      if (reconnectTimeoutRef.current) {
        window.clearTimeout(reconnectTimeoutRef.current);
      }
    };
  }, []);

  // Show HTML5 native push notification
  const showDesktopNotification = (title: string, body: string) => {
    if (Notification.permission === 'granted') {
      try {
        new Notification(title, {
          body,
          icon: '/favicon.ico',
          tag: 'breakout-alerts',
          requireInteraction: false
        });
      } catch (err) {
        console.error('Failed to trigger native notification', err);
      }
    }
  };

  // Toast Stack management
  const addToast = (toast: ToastMessage) => {
    setToasts(prev => [toast, ...prev].slice(0, 5));
  };

  const removeToast = (id: string) => {
    setToasts(prev => 
      prev.map(t => t.id === id ? { ...t, isRemoving: true } : t)
    );
    setTimeout(() => {
      setToasts(prev => prev.filter(t => t.id !== id));
    }, 300);
  };

  // Clickable Symbol Selector helper
  const handleSelectSymbol = (symbol: string) => {
    const meta = stocks.find(s => s.symbol.toUpperCase() === symbol.toUpperCase());
    if (meta) {
      setSelectedStock(meta);
    } else {
      setSelectedStock({
        symbol: symbol.toUpperCase(),
        sector: 'Unknown',
        industry: 'Unknown',
        daily_support: 0.0,
        daily_resistance: 0.0,
        daily_atr: 0.0,
        daily_rsi: 50.0,
        daily_adx: 0.0,
        daily_macd: 0.0,
        last_updated: new Date().toISOString()
      });
    }
  };

  // Filters computed lists
  const filteredSignals = useMemo(() => {
    const list = signals.filter(sig => {
      const matchesStrategy = selectedStrategy === 'ALL' || sig.strategy === selectedStrategy;
      const matchesType = selectedType === 'ALL' || sig.signal_type.toUpperCase() === selectedType;
      
      if (selectedSector !== 'ALL') {
        const meta = stocks.find(s => s.symbol === sig.symbol);
        const sectorIndex = getSectorIndex(meta?.sector, sig.symbol);
        if (sectorIndex !== selectedSector) return false;
      }
      return matchesStrategy && matchesType;
    });
    return list.sort((a, b) => parseTimestamp(b.timestamp).getTime() - parseTimestamp(a.timestamp).getTime());
  }, [signals, selectedStrategy, selectedType, selectedSector, stocks]);

  // Synchronized card-specific filtered list applying column filters
  const filteredSignalsForCards = useMemo(() => {
    const list = filteredSignals.filter(sig => {
      // Check symbol filter
      if (columnFilters['symbol']) {
        const fSym = columnFilters['symbol'].toLowerCase().trim();
        if (fSym && !sig.symbol.toLowerCase().includes(fSym)) return false;
      }
      // Check macro/sector filter
      if (columnFilters['macro']) {
        const fMacro = columnFilters['macro'].toLowerCase().trim();
        if (fMacro) {
          const meta = stocks.find(s => s.symbol === sig.symbol);
          const sector = meta?.sector || 'Unknown';
          if (!sector.toLowerCase().includes(fMacro)) return false;
        }
      }
      // Check reasons filter
      if (columnFilters['reasons']) {
        const fReasons = columnFilters['reasons'].toLowerCase().trim();
        if (fReasons && !sig.reasons.toLowerCase().includes(fReasons)) return false;
      }
      return true;
    });
    return list.sort((a, b) => parseTimestamp(b.timestamp).getTime() - parseTimestamp(a.timestamp).getTime());
  }, [filteredSignals, columnFilters, stocks]);

  // Reconstruct exact tabular log rows equivalent to momentum_stocks.csv
  const csvRows = useMemo(() => {
    return filteredSignals.map(sig => {
      const symbolSignals = signals.filter(s => s.symbol === sig.symbol);
      
      const getStrategyStatus = (strat: string) => {
        const match = symbolSignals
          .filter(s => s.strategy === strat && s.timestamp <= sig.timestamp)
          .sort((a, b) => b.timestamp.localeCompare(a.timestamp))[0];
          
        if (match) {
          const timeOnly = match.timestamp.split(' ')[1] || match.timestamp;
          const isBullish = ['BREAKOUT', 'CONTINUATION', 'BULLISH'].some(x => match.signal_type.toUpperCase().includes(x));
          return {
            time: timeOnly,
            type: `${match.signal_type} (${match.score > 0 ? '+' : ''}${match.score})`,
            color: isBullish ? 'text-bullish' : 'text-bearish'
          };
        }
        return { time: '-', type: '-', color: '' };
      };

      const s1 = getStrategyStatus('S1');
      const s2 = getStrategyStatus('S2');
      const s3 = getStrategyStatus('S3');
      const s4 = getStrategyStatus('S4');

      const meta = stocks.find(s => s.symbol === sig.symbol);

      return {
        id: sig.id,
        date: sig.timestamp.split(' ')[0] || '',
        timestamp: sig.timestamp,
        symbol: sig.symbol,
        macro: meta?.sector || 'Unknown',
        price: sig.price,
        rsi: meta?.daily_rsi || 0.0,
        adx: meta?.daily_adx || 0.0,
        atr: meta?.daily_atr || 0.0,
        macd: meta?.daily_macd || 0.0,
        futureDiscount: sig.future_discount_pct,
        tradingPremium: sig.trading_premium_pct,
        score: sig.score,
        suggestedSL: sig.suggested_sl,
        suggestedTarget: sig.suggested_target,
        ceCoi: sig.ce_coi || 0,
        peCoi: sig.pe_coi || 0,
        vwap: sig.vwap || 0.0,
        vwapStatus: sig.vwap_status || 'Consolidated',
        reasons: sig.reasons,
        s1Time: s1.time,
        s1Type: s1.type,
        s1Color: s1.color,
        s2Time: s2.time,
        s2Type: s2.type,
        s2Color: s2.color,
        s3Time: s3.time,
        s3Type: s3.type,
        s3Color: s3.color,
        s4Time: s4.time,
        s4Type: s4.type,
        s4Color: s4.color
      };
    });
  }, [filteredSignals, signals, stocks]);

  // Handle column sorting
  const handleSort = (key: string) => {
    setSortConfig(prev => {
      if (prev.key === key) {
        if (prev.direction === 'asc') {
          return { key, direction: 'desc' };
        } else if (prev.direction === 'desc') {
          return { key: '', direction: null };
        }
      }
      return { key, direction: 'asc' };
    });
  };

  // Get sorting arrow indicator
  const getSortIcon = (key: string) => {
    if (sortConfig.key !== key) return '↕';
    if (sortConfig.direction === 'asc') return '▲';
    return '▼';
  };

  // Handle One-Way Momentum column sorting
  /*
  const handleMomentumSort = (key: keyof OneWayMomentumSignal) => {
    setMomentumSortConfig(prev => {
      if (prev.key === key) {
        if (prev.direction === 'asc') {
          return { key, direction: 'desc' };
        } else if (prev.direction === 'desc') {
          return { key: 'timestamp', direction: 'desc' }; // fallback to default
        }
      }
      return { key, direction: 'asc' };
    });
  };
  */

  // Get One-Way Momentum sorting arrow indicator
  /*
  const getMomentumSortIcon = (key: keyof OneWayMomentumSignal) => {
    if (momentumSortConfig.key !== key) return '↕';
    if (momentumSortConfig.direction === 'asc') return '▲';
    return '▼';
  };
  */

  const handleDeltaSort = (key: keyof OneWayMomentumSignal) => {
    setDeltaSortConfig(prev => {
      if (prev.key === key) {
        if (prev.direction === 'asc') {
          return { key, direction: 'desc' };
        } else if (prev.direction === 'desc') {
          return { key: 'timestamp', direction: 'desc' }; // fallback
        }
      }
      return { key, direction: 'asc' };
    });
  };

  const getDeltaSortIcon = (key: keyof OneWayMomentumSignal) => {
    if (deltaSortConfig.key !== key) return '↕';
    if (deltaSortConfig.direction === 'asc') return '▲';
    return '▼';
  };

  const handleDeltaFilterChange = (key: string, value: string) => {
    setDeltaColumnFilters(prev => ({ ...prev, [key]: value }));
  };



  // Handle column filtering
  const handleFilterChange = (key: string, val: string) => {
    setColumnFilters(prev => ({
      ...prev,
      [key]: val
    }));
  };

  // Check if any custom table column filter is active
  const hasActiveFilters = useMemo(() => {
    return Object.values(columnFilters).some(v => v !== '') || 
           sortConfig.key !== 'timestamp' || 
           sortConfig.direction !== 'desc' ||
           selectedStrategy !== 'ALL' ||
           selectedType !== 'ALL' ||
           selectedSector !== 'ALL';
  }, [columnFilters, sortConfig, selectedStrategy, selectedType, selectedSector]);

  // Reset custom table column sorting and filtering
  const handleResetFilters = () => {
    setColumnFilters({});
    setSortConfig({ key: 'timestamp', direction: 'desc' });
    setSelectedStrategy('ALL');
    setSelectedType('ALL');
    setSelectedSector('ALL');
  };

  // Compute final sorted and filtered list for rendering
  const sortedAndFilteredRows = useMemo(() => {
    let rows = [...csvRows];

    // Apply column filters (case-insensitive substring match)
    Object.keys(columnFilters).forEach(key => {
      const filterVal = columnFilters[key].toLowerCase().trim();
      if (!filterVal) return;
      rows = rows.filter(row => {
        const val = row[key as keyof typeof row];
        if (val === undefined || val === null) return false;
        return String(val).toLowerCase().includes(filterVal);
      });
    });

    // Apply column sorting
    if (sortConfig.key && sortConfig.direction) {
      rows.sort((a, b) => {
        const aVal = a[sortConfig.key as keyof typeof a];
        const bVal = b[sortConfig.key as keyof typeof b];

        if (aVal === undefined || aVal === null) return 1;
        if (bVal === undefined || bVal === null) return -1;

        if (sortConfig.key === 'timestamp') {
          const dateA = parseTimestamp(String(aVal)).getTime();
          const dateB = parseTimestamp(String(bVal)).getTime();
          return sortConfig.direction === 'asc' ? dateA - dateB : dateB - dateA;
        }

        if (typeof aVal === 'number' && typeof bVal === 'number') {
          return sortConfig.direction === 'asc' ? aVal - bVal : bVal - aVal;
        }

        const aStr = String(aVal).toLowerCase();
        const bStr = String(bVal).toLowerCase();
        if (aStr < bStr) return sortConfig.direction === 'asc' ? -1 : 1;
        if (aStr > bStr) return sortConfig.direction === 'asc' ? 1 : -1;
        return 0;
      });
    }

    return rows;
  }, [csvRows, sortConfig, columnFilters]);

  // Compute final sorted candidates for One-Way Momentum
  /*
  const sortedMomentumSignals = useMemo(() => {
    let sorted = [...momentumSignals];
    if (momentumSortConfig.key && momentumSortConfig.direction) {
      sorted.sort((a, b) => {
        const aVal = a[momentumSortConfig.key];
        const bVal = b[momentumSortConfig.key];

        if (aVal === undefined || aVal === null) return 1;
        if (bVal === undefined || bVal === null) return -1;

        if (momentumSortConfig.key === 'timestamp') {
          const dateA = parseTimestamp(String(aVal)).getTime();
          const dateB = parseTimestamp(String(bVal)).getTime();
          return momentumSortConfig.direction === 'asc' ? dateA - dateB : dateB - dateA;
        }

        if (typeof aVal === 'number' && typeof bVal === 'number') {
          return momentumSortConfig.direction === 'asc' ? aVal - bVal : bVal - aVal;
        }

        const aStr = String(aVal).toLowerCase();
        const bStr = String(bVal).toLowerCase();
        if (aStr < bStr) return momentumSortConfig.direction === 'asc' ? -1 : 1;
        if (aStr > bStr) return momentumSortConfig.direction === 'asc' ? 1 : -1;
        return 0;
      });
    }
    return sorted;
  }, [momentumSignals, momentumSortConfig]);
  */

  // Compute final sorted candidates for Delta Engines (Strict)
  const sortedDeltaSignals = useMemo(() => {
    let filtered = [...momentumSignals];

    if (deltaRemoveDuplicates) {
      const earliestMap: { [symbol: string]: OneWayMomentumSignal } = {};
      filtered.forEach(sig => {
        const sym = sig.symbol.toUpperCase();
        const existing = earliestMap[sym];
        if (!existing) {
          earliestMap[sym] = sig;
        } else {
          const timeA = parseTimestamp(sig.timestamp).getTime();
          const timeB = parseTimestamp(existing.timestamp).getTime();
          if (timeA < timeB) {
            earliestMap[sym] = sig;
          }
        }
      });
      filtered = Object.values(earliestMap);
    }

    Object.keys(deltaColumnFilters).forEach(key => {
      const filterVal = deltaColumnFilters[key].toLowerCase().trim();
      if (!filterVal) return;
      filtered = filtered.filter(sig => {
        const val = sig[key as keyof OneWayMomentumSignal];
        if (val === undefined || val === null) return false;
        return String(val).toLowerCase().includes(filterVal);
      });
    });

    if (deltaSortConfig.key && deltaSortConfig.direction) {
      filtered.sort((a, b) => {
        const aVal = a[deltaSortConfig.key];
        const bVal = b[deltaSortConfig.key];

        if (aVal === undefined || aVal === null) return 1;
        if (bVal === undefined || bVal === null) return -1;

        if (deltaSortConfig.key === 'timestamp') {
          const dateA = parseTimestamp(String(aVal)).getTime();
          const dateB = parseTimestamp(String(bVal)).getTime();
          return deltaSortConfig.direction === 'asc' ? dateA - dateB : dateB - dateA;
        }

        if (typeof aVal === 'number' && typeof bVal === 'number') {
          return deltaSortConfig.direction === 'asc' ? aVal - bVal : bVal - aVal;
        }

        const aStr = String(aVal).toLowerCase();
        const bStr = String(bVal).toLowerCase();
        if (aStr < bStr) return deltaSortConfig.direction === 'asc' ? -1 : 1;
        if (aStr > bStr) return deltaSortConfig.direction === 'asc' ? 1 : -1;
        return 0;
      });
    }

    return filtered;
  }, [momentumSignals, deltaRemoveDuplicates, deltaColumnFilters, deltaSortConfig]);



  // Custom SVG Sparkline Component
  const Sparkline = ({ data, height = 100, width = 360 }: { data: IntradaySnapshot[], height?: number, width?: number }) => {
    if (!data || data.length === 0) {
      return (
        <div style={{ display: 'flex', height: `${height}px`, width: '100%', alignItems: 'center', justifyContent: 'center' }}>
          <p style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>No historical snapshots</p>
        </div>
      );
    }
    
    const prices = data.map(d => d.price);
    const minVal = Math.min(...prices);
    const maxVal = Math.max(...prices);
    const range = maxVal - minVal || 1.0;
    const padding = 12;
    
    const points = data.map((d, index) => {
      const x = padding + (index / (data.length - 1)) * (width - 2 * padding);
      const y = height - padding - ((d.price - minVal) / range) * (height - 2 * padding);
      return { x, y };
    });

    const pathD = points.reduce((acc, p, idx) => {
      return idx === 0 ? `M ${p.x} ${p.y}` : `${acc} L ${p.x} ${p.y}`;
    }, '');

    const areaD = points.length > 0 
      ? `${pathD} L ${points[points.length - 1].x} ${height - padding} L ${points[0].x} ${height - padding} Z`
      : '';

    const isUp = prices[prices.length - 1] >= prices[0];
    const strokeColor = isUp ? 'var(--bullish)' : 'var(--bearish)';
    const gradColor = isUp ? 'hsla(142, 76%, 45%, 0.15)' : 'hsla(350, 89%, 60%, 0.15)';

    return (
      <div className="sparkline-container" style={{ height: `${height + 25}px` }}>
        <svg className="sparkline-svg" viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none">
          <defs>
            <linearGradient id="sparkline-grad-large" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={gradColor} />
              <stop offset="100%" stopColor="transparent" />
            </linearGradient>
          </defs>
          
          <line className="sparkline-grid-line" x1={0} y1={padding} x2={width} y2={padding} />
          <line className="sparkline-grid-line" x1={0} y1={height/2} x2={width} y2={height/2} />
          <line className="sparkline-grid-line" x1={0} y1={height - padding} x2={width} y2={height - padding} />

          {areaD && <path className="sparkline-gradient" d={areaD} fill="url(#sparkline-grad-large)" />}
          {pathD && <path className="sparkline-path" d={pathD} stroke={strokeColor} />}

          {points.length > 0 && (
            <>
              <circle cx={points[0].x} cy={points[0].y} r="3.5" fill="var(--text-muted)" />
              <circle cx={points[points.length - 1].x} cy={points[points.length - 1].y} r="4.5" fill={strokeColor} />
            </>
          )}
        </svg>
        
        <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '0.65rem', color: 'var(--text-muted)', marginTop: '4px', fontFamily: 'var(--font-mono)' }}>
          <span>Low: ₹{minVal.toFixed(1)}</span>
          <span>High: ₹{maxVal.toFixed(1)}</span>
        </div>
      </div>
    );
  };

  return (
    <div className="app-container">
      {/* TOP TICKER & STATUS BAR */}
      <div className="top-ticker-bar">
        <div className="market-status-badge">
          <span className={`status-pill-indicator ${marketStatus.is_open ? 'open' : 'closed'}`}></span>
          <span style={{ fontSize: '0.85rem' }}>
            MARKET: {marketStatus.is_open ? 'OPEN' : 'CLOSED'}
          </span>
          {!marketStatus.is_open && marketStatus.next_trading_time && (
            <span className="next-session-time">
              (Next: {marketStatus.next_trading_time})
            </span>
          )}
        </div>
        
        <div className="ticker-marquee-wrapper">
          <div className="ticker-marquee">
            {Object.keys(indices).length > 0 ? (
              Array(2).fill(0).map((_, groupIdx) => (
                <div key={groupIdx} className="ticker-item-group">
                  {!marketStatus.is_open && (
                    <div className="ticker-item" style={{ color: 'var(--bearish)', fontWeight: 'bold' }}>
                      ⚠️ MARKET CLOSED (Showing Last Performance) ⚠️
                    </div>
                  )}
                  {Object.entries(indices)
                    .filter(([name]) => BROAD_INDICES.includes(name.toUpperCase()) || SECTOR_INDICES.includes(name.toUpperCase()))
                    .map(([name, pctChange]) => {
                      const isUp = pctChange >= 0;
                      return (
                        <div key={name} className="ticker-item">
                          <span className="index-name">{name}</span>
                          <span className={`index-change ${isUp ? 'up' : 'down'}`}>
                            {isUp ? '▲' : '▼'} {Math.abs(pctChange).toFixed(2)}%
                          </span>
                        </div>
                      );
                    })}
                </div>
              ))
            ) : (
              <div className="ticker-item-group">
                <div className="ticker-item" style={{ color: 'var(--text-muted)' }}>
                  Loading Live Sectoral Indices performance...
                </div>
              </div>
            )}
          </div>
        </div>
      </div>

      {/* HEADER SECTION */}
      <header className="main-header">
        <div className="brand-section">
          <div className="logo-container">
            <Activity size={22} />
          </div>
          <div className="brand-title">
            <h1>MOMENTUM STOCK FINDER</h1>
            <p>ADVANCED OPTIONS AND SNAPSHOT ALERTS ENGINE</p>
          </div>
        </div>

        <div className="header-navigation-tabs" style={{ display: 'flex', gap: '8px', marginLeft: '24px' }}>
          <button 
            className={`tab-btn ${currentPage === 'dashboard' ? 'active' : ''}`}
            onClick={() => {
              setCurrentPage('dashboard');
              setSelectedStock(null);
            }}
            style={{ padding: '8px 16px', fontSize: '0.85rem' }}
          >
            <Activity size={14} style={{ marginRight: '6px' }} />
            <span>Breakouts Dashboard</span>
          </button>
          <button 
            className={`tab-btn ${currentPage === 'delta_engines' ? 'active' : ''}`}
            onClick={() => {
              setCurrentPage('delta_engines');
              setSelectedStock(null);
            }}
            style={{ padding: '8px 16px', fontSize: '0.85rem' }}
          >
            <Zap size={14} style={{ marginRight: '6px' }} />
            <span>Delta Engines (Strict)</span>
          </button>

        </div>

        <div className="status-dashboard">
          <button 
            className={`btn ${notificationsEnabled ? 'btn-primary' : ''}`}
            onClick={requestNotificationPermission}
            title="Configure System Push Notifications"
          >
            {notificationsEnabled ? <Bell size={15} /> : <BellOff size={15} />}
            <span>{notificationsEnabled ? 'Notifications Enabled' : 'Enable Desktop Alerts'}</span>
          </button>

          <div className="status-pill">
            <span className={`status-dot ${wsConnected ? 'connected' : 'disconnected'}`}></span>
            <span>
              {wsConnected 
                ? 'Live Engine Connected' 
                : wsConnecting 
                  ? 'Reconnecting...' 
                  : 'Engine Disconnected'
              }
            </span>
          </div>

          <button className="btn" onClick={refreshAllData} disabled={refreshing}>
            <RefreshCw size={14} className={refreshing ? 'spin' : ''} />
            <span>Refresh</span>
          </button>
        </div>
      </header>

      {/* DASHBOARD CURRENT PAGE SWITCHER */}
      {currentPage === 'history' && selectedStock ? (
        /* ==================== DEDICATED FULL HISTORY ROUTING PAGE ==================== */
        <div className="history-page-container">
          <div className="history-page-header">
            <button className="btn" onClick={() => setCurrentPage('dashboard')}>
              <ArrowLeft size={16} />
              <span>Back to Dashboard</span>
            </button>
            <div className="history-page-title-section">
              <span className="stock-sym" style={{ fontSize: '1.6rem' }}>{selectedStock.symbol}</span>
              <span className="badge" style={{ backgroundColor: 'var(--bg-secondary)', fontSize: '0.8rem', padding: '6px 12px' }}>
                {selectedStock.sector} - {selectedStock.industry}
              </span>
            </div>
            <div style={{ width: '100px' }}></div> {/* Spacer */}
          </div>

          <div className="history-page-grid">
            {/* Left side: Huge Chart */}
            <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
              <div className="history-section-title">
                <span>Interactive Candlestick Chart (5m Interval)</span>
                <span>Local & TradingView Reference</span>
              </div>
              <div className="history-card-detail" style={{ padding: '16px', overflow: 'hidden' }}>
                <TradingViewChart symbol={selectedStock.symbol} history={stockHistory} height={450} loading={loadingHistory} />
              </div>

              <div className="history-section-title">
                <span>Multi-Day Intraday History Curve (Scraper Sparkline)</span>
                <span>Scraper Snapshots ({stockHistory.length} data points)</span>
              </div>
              {loadingHistory ? (
                <div className="chart-large-container" style={{ display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                  <RefreshCw size={30} className="spin" style={{ color: 'var(--accent-purple)' }} />
                  <span style={{ marginLeft: '12px' }}>Loading historical timeline...</span>
                </div>
              ) : (
                <div className="history-card-detail" style={{ padding: '24px' }}>
                  <Sparkline data={stockHistory} height={200} width={800} />
                </div>
              )}

              {/* Multi-day tables grid */}
              <div className="history-tables-grid">
                {/* Historical Breakouts */}
                <div>
                  <div className="history-section-title">
                    <span>Breakout Triggers Log (All Days)</span>
                    <span className="badge bg-bullish-badge">{selectedStockBreakouts.length} Signals</span>
                  </div>
                  <div className="history-log-scroll" style={{ maxHeight: '380px' }}>
                    {loadingStockBreakouts ? (
                      <div style={{ padding: '24px', textAlign: 'center' }}><p>Loading...</p></div>
                    ) : selectedStockBreakouts.length === 0 ? (
                      <div style={{ padding: '24px', textAlign: 'center', color: 'var(--text-muted)' }}><p>No historical breakouts</p></div>
                    ) : (
                      selectedStockBreakouts.map(sig => {
                        const isBullish = ['BREAKOUT', 'CONTINUATION', 'BULLISH'].some(x => sig.signal_type.toUpperCase().includes(x));
                        return (
                          <div key={sig.id} className="detail-list-item">
                            <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                              <span style={{ fontWeight: 'bold', fontSize: '0.8rem' }}>
                                {getStrategyName(sig.strategy)}: <span className={isBullish ? 'text-bullish' : 'text-bearish'}>{sig.signal_type}</span>
                              </span>
                              <span style={{ color: 'var(--text-muted)', fontSize: '0.65rem' }}>{sig.timestamp}</span>
                              <span style={{ color: 'var(--text-secondary)', fontSize: '0.7rem', marginTop: '2px', lineHeight: '1.3' }}>{sig.reasons}</span>
                            </div>
                            <div style={{ textAlign: 'right', display: 'flex', flexDirection: 'column', justifyContent: 'center' }}>
                              <span style={{ fontWeight: 'bold' }}>₹{sig.price.toFixed(2)}</span>
                              <span style={{ fontSize: '0.65rem', color: sig.score > 0 ? 'var(--bullish)' : sig.score < 0 ? 'var(--bearish)' : 'inherit' }}>
                                Score: {sig.score}
                              </span>
                            </div>
                          </div>
                        );
                      })
                    )}
                  </div>
                </div>

                {/* Raw Snapshot Logs */}
                <div>
                  <div className="history-section-title">
                    <span>Raw Intraday Price Logs</span>
                    <span className="badge" style={{ backgroundColor: 'var(--border-color)' }}>{stockHistory.length} Snaps</span>
                  </div>
                  <div className="history-log-scroll" style={{ maxHeight: '380px' }}>
                    {loadingHistory ? (
                      <div style={{ padding: '24px', textAlign: 'center' }}><p>Loading...</p></div>
                    ) : stockHistory.length === 0 ? (
                      <div style={{ padding: '24px', textAlign: 'center', color: 'var(--text-muted)' }}><p>No raw snapshots logged</p></div>
                    ) : (
                      [...stockHistory].reverse().map(snap => (
                        <div key={snap.id} className="detail-list-item" style={{ fontFamily: 'var(--font-mono)' }}>
                          <div>
                            <span style={{ fontWeight: 'bold' }}>₹{snap.price.toFixed(2)}</span>
                            <div style={{ color: 'var(--text-muted)', fontSize: '0.65rem', fontFamily: 'var(--font-sans)', marginTop: '2px' }}>
                              {snap.timestamp}
                            </div>
                          </div>
                          <div style={{ textAlign: 'right', fontSize: '0.7rem' }}>
                            <span>Vol: {snap.volume.toLocaleString()}</span>
                            <div style={{ color: 'var(--text-muted)', fontSize: '0.6rem', marginTop: '2px' }}>
                              CE: {snap.ce_coi.toLocaleString()} | PE: {snap.pe_coi.toLocaleString()}
                            </div>
                          </div>
                        </div>
                      ))
                    )}
                  </div>
                </div>
              </div>
            </div>

            {/* Right side: Calibrations and TA scans */}
            <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
              <div className="history-section-title">Daily swing Calibrations</div>
              <div className="history-card-detail" style={{ gap: '20px' }}>
                <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                  <span style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>Daily Resistance</span>
                  <span style={{ fontSize: '1.25rem', fontWeight: 'bold', color: 'var(--bullish)', fontFamily: 'var(--font-mono)' }}>
                    ₹{selectedStock.daily_resistance.toFixed(2)}
                  </span>
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                  <span style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>Daily Support</span>
                  <span style={{ fontSize: '1.25rem', fontWeight: 'bold', color: 'var(--bearish)', fontFamily: 'var(--font-mono)' }}>
                    ₹{selectedStock.daily_support.toFixed(2)}
                  </span>
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                  <span style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>Average True Range (ATR)</span>
                  <span style={{ fontSize: '1.1rem', fontWeight: 'bold', fontFamily: 'var(--font-mono)' }}>
                    ₹{selectedStock.daily_atr.toFixed(2)}
                  </span>
                </div>
                <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                  <span style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>Daily MACD</span>
                  <span style={{ fontSize: '1.1rem', fontWeight: 'bold', fontFamily: 'var(--font-mono)', color: selectedStock.daily_macd >= 0 ? 'var(--bullish)' : 'var(--bearish)' }}>
                    {selectedStock.daily_macd.toFixed(2)}
                  </span>
                </div>
              </div>

              <div className="history-section-title">Indicators Scan</div>
              <div className="history-card-detail" style={{ gap: '16px' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', borderBottom: '1px solid var(--border-color)', paddingBottom: '10px' }}>
                  <span style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>Daily RSI (14)</span>
                  <span style={{ fontWeight: 'bold', fontFamily: 'var(--font-mono)', color: selectedStock.daily_rsi > 60 ? 'var(--bullish)' : selectedStock.daily_rsi < 40 ? 'var(--bearish)' : 'inherit' }}>
                    {selectedStock.daily_rsi.toFixed(1)}
                  </span>
                </div>
                <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                  <span style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>Daily ADX (14)</span>
                  <span style={{ fontWeight: 'bold', fontFamily: 'var(--font-mono)' }}>
                    {selectedStock.daily_adx.toFixed(1)}
                  </span>
                </div>
                <div style={{ display: 'flex', gap: '8px', padding: '10px', backgroundColor: 'var(--bg-primary)', borderRadius: '6px', fontSize: '0.65rem', color: 'var(--text-muted)' }}>
                  <Info size={14} style={{ flexShrink: 0, color: 'var(--accent-blue)' }} />
                  <span>RSI &gt; 60 suggests bullish momentum. ADX &gt; 25 confirms a strong trending profile.</span>
                </div>
              </div>

              <div className="history-section-title">Intraday & Trade Metrics</div>
              <div className="history-card-detail" style={{ gap: '16px' }}>
                {loadingHistory ? (
                  <div style={{ padding: '12px', textAlign: 'center', color: 'var(--text-muted)' }}>
                    <RefreshCw size={18} className="spin" />
                    <span style={{ marginLeft: '8px', fontSize: '0.75rem' }}>Loading metrics...</span>
                  </div>
                ) : stockHistory.length === 0 ? (
                  <div style={{ padding: '12px', textAlign: 'center', color: 'var(--text-muted)', fontSize: '0.75rem' }}>
                    No snapshot history found to extract metrics.
                  </div>
                ) : (() => {
                  const latest = stockHistory[stockHistory.length - 1];
                  const changePct = latest.p_change ?? 0;
                  const changeColor = changePct >= 0 ? 'var(--bullish)' : 'var(--bearish)';
                  const changeSign = changePct >= 0 ? '+' : '';
                  const buySellRatio = latest.total_sell_qty && latest.total_sell_qty > 0 
                    ? (latest.total_buy_qty ?? 0) / latest.total_sell_qty 
                    : 0;
                  
                  const formatVolume = (vol: number) => {
                    if (vol >= 10000000) return `${(vol / 10000000).toFixed(2)} Cr`;
                    if (vol >= 100000) return `${(vol / 100000).toFixed(2)} L`;
                    if (vol >= 1000) return `${(vol / 1000).toFixed(1)} K`;
                    return vol.toFixed(0);
                  };

                  return (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
                      {/* Price Metrics */}
                      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '12px', borderBottom: '1px solid var(--border-color)', paddingBottom: '12px' }}>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
                          <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>Open Price</span>
                          <span style={{ fontSize: '0.85rem', fontWeight: 'bold', fontFamily: 'var(--font-mono)' }}>
                            ₹{latest.open ? latest.open.toFixed(2) : '-'}
                          </span>
                        </div>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
                          <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>Prev Close</span>
                          <span style={{ fontSize: '0.85rem', fontWeight: 'bold', fontFamily: 'var(--font-mono)' }}>
                            ₹{latest.prev_close ? latest.prev_close.toFixed(2) : '-'}
                          </span>
                        </div>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
                          <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>Day High</span>
                          <span style={{ fontSize: '0.85rem', fontWeight: 'bold', fontFamily: 'var(--font-mono)', color: 'var(--bullish)' }}>
                            ₹{latest.high ? latest.high.toFixed(2) : '-'}
                          </span>
                        </div>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
                          <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>Day Low</span>
                          <span style={{ fontSize: '0.85rem', fontWeight: 'bold', fontFamily: 'var(--font-mono)', color: 'var(--bearish)' }}>
                            ₹{latest.low ? latest.low.toFixed(2) : '-'}
                          </span>
                        </div>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '2px', gridColumn: 'span 2' }}>
                          <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>VWAP / Change</span>
                          <span style={{ fontSize: '0.85rem', fontWeight: 'bold', fontFamily: 'var(--font-mono)' }}>
                            ₹{latest.vwap ? latest.vwap.toFixed(2) : '-'} | <span style={{ color: changeColor }}>{changeSign}{changePct.toFixed(2)}%</span>
                          </span>
                        </div>
                      </div>

                      {/* Depth & Delivery */}
                      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '12px', borderBottom: '1px solid var(--border-color)', paddingBottom: '12px' }}>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
                          <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>Total Bid Qty</span>
                          <span style={{ fontSize: '0.85rem', fontWeight: 'bold', fontFamily: 'var(--font-mono)', color: 'var(--bullish)' }}>
                            {latest.total_buy_qty ? formatVolume(latest.total_buy_qty) : '-'}
                          </span>
                        </div>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
                          <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>Total Ask Qty</span>
                          <span style={{ fontSize: '0.85rem', fontWeight: 'bold', fontFamily: 'var(--font-mono)', color: 'var(--bearish)' }}>
                            {latest.total_sell_qty ? formatVolume(latest.total_sell_qty) : '-'}
                          </span>
                        </div>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
                          <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>Buy/Sell Ratio</span>
                          <span style={{ fontSize: '0.85rem', fontWeight: 'bold', fontFamily: 'var(--font-mono)', color: buySellRatio >= 1.0 ? 'var(--bullish)' : 'var(--bearish)' }}>
                            {buySellRatio > 0 ? buySellRatio.toFixed(2) : '-'}
                          </span>
                        </div>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
                          <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>Delivery %</span>
                          <span style={{ fontSize: '0.85rem', fontWeight: 'bold', fontFamily: 'var(--font-mono)' }}>
                            {latest.delivery_pct ? `${latest.delivery_pct.toFixed(2)}%` : '-'}
                          </span>
                        </div>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '2px', gridColumn: 'span 2' }}>
                          <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>Deliverable Qty</span>
                          <span style={{ fontSize: '0.85rem', fontWeight: 'bold', fontFamily: 'var(--font-mono)' }}>
                            {latest.delivery_qty ? formatVolume(latest.delivery_qty) : '-'}
                          </span>
                        </div>
                      </div>

                      {/* Year Range */}
                      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '12px', borderBottom: '1px solid var(--border-color)', paddingBottom: '12px' }}>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
                          <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>52W High</span>
                          <span style={{ fontSize: '0.85rem', fontWeight: 'bold', fontFamily: 'var(--font-mono)', color: 'var(--bullish)' }}>
                            ₹{latest.fifty_two_week_high ? latest.fifty_two_week_high.toFixed(2) : '-'}
                          </span>
                        </div>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
                          <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>52W Low</span>
                          <span style={{ fontSize: '0.85rem', fontWeight: 'bold', fontFamily: 'var(--font-mono)', color: 'var(--bearish)' }}>
                            ₹{latest.fifty_two_week_low ? latest.fifty_two_week_low.toFixed(2) : '-'}
                          </span>
                        </div>
                      </div>

                      {/* Option Chain Summary */}
                      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '12px' }}>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
                          <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>Call OI Change</span>
                          <span style={{ fontSize: '0.85rem', fontWeight: 'bold', fontFamily: 'var(--font-mono)', color: latest.ce_coi < 0 ? 'var(--bearish)' : 'inherit' }}>
                            {latest.ce_coi ? `${latest.ce_coi > 0 ? '+' : ''}${latest.ce_coi.toLocaleString()}` : '-'}
                          </span>
                        </div>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
                          <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>Put OI Change</span>
                          <span style={{ fontSize: '0.85rem', fontWeight: 'bold', fontFamily: 'var(--font-mono)', color: latest.pe_coi > 0 ? 'var(--bullish)' : 'inherit' }}>
                            {latest.pe_coi ? `${latest.pe_coi > 0 ? '+' : ''}${latest.pe_coi.toLocaleString()}` : '-'}
                          </span>
                        </div>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
                          <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>Max Call Strike</span>
                          <span style={{ fontSize: '0.85rem', fontWeight: 'bold', fontFamily: 'var(--font-mono)' }}>
                            ₹{latest.max_ce_strike ? latest.max_ce_strike.toLocaleString() : '-'}
                          </span>
                        </div>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
                          <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>Max Put Strike</span>
                          <span style={{ fontSize: '0.85rem', fontWeight: 'bold', fontFamily: 'var(--font-mono)' }}>
                            ₹{latest.max_pe_strike ? latest.max_pe_strike.toLocaleString() : '-'}
                          </span>
                        </div>
                      </div>
                    </div>
                  );
                })()}
              </div>
            </div>
          </div>
        </div>
      ) : currentPage === 'delta_engines' ? (
        /* ==================== DELTA ENGINES (STRICT) VIEW ==================== */
        <div className="dashboard-body">
          <main className="main-panel" style={{ borderLeft: 'none' }}>
            <div className="panel-header">
              <div className="panel-title" style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: '16px' }}>
                <Zap size={18} className="text-warning" />
                <h2 style={{ marginRight: '8px' }}>Delta Engines (Strict Scan)</h2>
                {/* Date Navigation Panel */}
                <div className="date-navigation-panel" style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
                  <button className="btn-nav" onClick={handlePrevDay} disabled={availableDates.indexOf(selectedDate) >= availableDates.length - 1} title="Previous Day">◀</button>
                  <select value={selectedDate} onChange={(e) => setSelectedDate(e.target.value)} className="date-select-dropdown">
                    {availableDates.length > 0 ? (availableDates.map(d => (<option key={d} value={d}>{formatDisplayDate(d)}</option>))) : (<option value={selectedDate}>{formatDisplayDate(selectedDate)}</option>)}
                  </select>
                  <input type="date" value={selectedDate} onChange={(e) => { if (e.target.value) setSelectedDate(e.target.value); }} className="date-input-picker" />
                  <button className="btn-nav" onClick={handleNextDay} disabled={availableDates.indexOf(selectedDate) <= 0} title="Next Day">▶</button>
                  {selectedDate !== getTodayDateString() && (<button className="btn-today" onClick={() => setSelectedDate(getTodayDateString())}>Today</button>)}
                  <button className="btn" onClick={() => setDeltaRemoveDuplicates(prev => !prev)} style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', fontSize: '0.8rem', padding: '6px 12px', borderRadius: '6px', backgroundColor: deltaRemoveDuplicates ? 'rgba(59, 130, 246, 0.15)' : 'rgba(255, 255, 255, 0.05)', color: deltaRemoveDuplicates ? '#60a5fa' : '#9ca3af', border: deltaRemoveDuplicates ? '1px solid rgba(59, 130, 246, 0.3)' : '1px solid rgba(255, 255, 255, 0.1)' }}>
                    <span>{deltaRemoveDuplicates ? '🎯 Showing Earliest Trigger' : '⚡ Showing All Triggers'}</span>
                  </button>
                </div>
              </div>
            </div>
            {loadingMomentum ? (
              <div className="empty-state" style={{ height: '300px' }}>
                <RefreshCw size={30} className="spin" style={{ color: 'var(--accent-purple)' }} />
                <span>Scanning one-way momentum candidates...</span>
              </div>
            ) : sortedDeltaSignals.length === 0 ? (
              <div className="empty-state" style={{ height: '300px', border: '1px dashed var(--border-color)', borderRadius: '8px', padding: '40px', boxSizing: 'border-box' }}>
                <Zap size={32} style={{ color: 'var(--text-muted)' }} />
                <h4 style={{ margin: '12px 0 6px 0' }}>No Delta Momentum Signals</h4>
                <p style={{ margin: 0, fontSize: '0.8rem', color: 'var(--text-muted)' }}>
                  Looking at {formatDisplayDate(selectedDate)}. Signals trigger when a stock holds above/below VWAP with high score.
                </p>
              </div>
            ) : (
              <div className="csv-table-container">
                <table className="csv-table">
                  <thead>
                    <tr>
                      <th className="sortable-header" onClick={() => handleDeltaSort('timestamp')}><div className="header-title-row"><span>Time</span><span className="sort-icon">{getDeltaSortIcon('timestamp')}</span></div></th>
                      <th className="sortable-header" onClick={() => handleDeltaSort('symbol')}><div className="header-title-row"><span>Symbol</span><span className="sort-icon">{getDeltaSortIcon('symbol')}</span></div></th>
                      <th className="sortable-header" onClick={() => handleDeltaSort('direction')}><div className="header-title-row"><span>Direction</span><span className="sort-icon">{getDeltaSortIcon('direction')}</span></div></th>
                      <th className="sortable-header" onClick={() => handleDeltaSort('score')}><div className="header-title-row"><span>Score</span><span className="sort-icon">{getDeltaSortIcon('score')}</span></div></th>
                      <th className="sortable-header" onClick={() => handleDeltaSort('price')}><div className="header-title-row"><span>LTP / Spot</span><span className="sort-icon">{getDeltaSortIcon('price')}</span></div></th>
                      <th className="sortable-header" onClick={() => handleDeltaSort('vwap')}><div className="header-title-row"><span>5m VWAP</span><span className="sort-icon">{getDeltaSortIcon('vwap')}</span></div></th>
                      <th className="sortable-header" onClick={() => handleDeltaSort('oi_spurt_pct')}><div className="header-title-row"><span>OI Change</span><span className="sort-icon">{getDeltaSortIcon('oi_spurt_pct')}</span></div></th>
                      <th className="sortable-header" onClick={() => handleDeltaSort('turnover')}><div className="header-title-row"><span>Total Value (Lakhs)</span><span className="sort-icon">{getDeltaSortIcon('turnover')}</span></div></th>
                      <th className="sortable-header" onClick={() => handleDeltaSort('volume')}><div className="header-title-row"><span>Total Live Volume</span><span className="sort-icon">{getDeltaSortIcon('volume')}</span></div></th>
                      <th className="sortable-header" onClick={() => handleDeltaSort('reasons')}><div className="header-title-row"><span>Momentum Indicators</span><span className="sort-icon">{getDeltaSortIcon('reasons')}</span></div></th>
                    </tr>
                    <tr className="filter-row">
                      <th><input type="text" placeholder="Filter..." value={deltaColumnFilters['timestamp'] || ''} onChange={(e) => handleDeltaFilterChange('timestamp', e.target.value)} onClick={(e) => e.stopPropagation()} className="column-filter-input" style={{ width: '100%', boxSizing: 'border-box' }} /></th>
                      <th><input type="text" placeholder="Filter..." value={deltaColumnFilters['symbol'] || ''} onChange={(e) => handleDeltaFilterChange('symbol', e.target.value)} onClick={(e) => e.stopPropagation()} className="column-filter-input" style={{ width: '100%', boxSizing: 'border-box' }} /></th>
                      <th><input type="text" placeholder="Filter..." value={deltaColumnFilters['direction'] || ''} onChange={(e) => handleDeltaFilterChange('direction', e.target.value)} onClick={(e) => e.stopPropagation()} className="column-filter-input" style={{ width: '100%', boxSizing: 'border-box' }} /></th>
                      <th><input type="text" placeholder="Filter..." value={deltaColumnFilters['score'] || ''} onChange={(e) => handleDeltaFilterChange('score', e.target.value)} onClick={(e) => e.stopPropagation()} className="column-filter-input" style={{ width: '100%', boxSizing: 'border-box' }} /></th>
                      <th><input type="text" placeholder="Filter..." value={deltaColumnFilters['price'] || ''} onChange={(e) => handleDeltaFilterChange('price', e.target.value)} onClick={(e) => e.stopPropagation()} className="column-filter-input" style={{ width: '100%', boxSizing: 'border-box' }} /></th>
                      <th><input type="text" placeholder="Filter..." value={deltaColumnFilters['vwap'] || ''} onChange={(e) => handleDeltaFilterChange('vwap', e.target.value)} onClick={(e) => e.stopPropagation()} className="column-filter-input" style={{ width: '100%', boxSizing: 'border-box' }} /></th>
                      <th><input type="text" placeholder="Filter..." value={deltaColumnFilters['oi_spurt_pct'] || ''} onChange={(e) => handleDeltaFilterChange('oi_spurt_pct', e.target.value)} onClick={(e) => e.stopPropagation()} className="column-filter-input" style={{ width: '100%', boxSizing: 'border-box' }} /></th>
                      <th><input type="text" placeholder="Filter..." value={deltaColumnFilters['turnover'] || ''} onChange={(e) => handleDeltaFilterChange('turnover', e.target.value)} onClick={(e) => e.stopPropagation()} className="column-filter-input" style={{ width: '100%', boxSizing: 'border-box' }} /></th>
                      <th><input type="text" placeholder="Filter..." value={deltaColumnFilters['volume'] || ''} onChange={(e) => handleDeltaFilterChange('volume', e.target.value)} onClick={(e) => e.stopPropagation()} className="column-filter-input" style={{ width: '100%', boxSizing: 'border-box' }} /></th>
                      <th><input type="text" placeholder="Filter..." value={deltaColumnFilters['reasons'] || ''} onChange={(e) => handleDeltaFilterChange('reasons', e.target.value)} onClick={(e) => e.stopPropagation()} className="column-filter-input" style={{ width: '100%', boxSizing: 'border-box' }} /></th>
                    </tr>
                  </thead>
                  <tbody>
                    {sortedDeltaSignals.map((sig, idx) => {
                      const isBullish = sig.direction === 'BULLISH';
                      return (
                        <tr key={sig.id + '-' + idx}>
                          <td style={{ fontWeight: 'bold' }}>{sig.timestamp.split(' ')[1] || sig.timestamp}</td>
                          <td><button className="symbol-link-btn" onClick={() => handleSelectSymbol(sig.symbol)}>{sig.symbol}</button></td>
                          <td style={{ color: isBullish ? 'var(--bullish)' : 'var(--bearish)', fontWeight: 'bold' }}>
                            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '4px', backgroundColor: isBullish ? 'var(--bullish-glow)' : 'var(--bearish-glow)', padding: '2px 8px', borderRadius: '12px' }}>
                              {isBullish ? '▲ BULLISH' : '▼ BEARISH'}
                            </span>
                          </td>
                          <td style={{ fontWeight: 'bold' }}><span style={{ color: 'var(--text-primary)', backgroundColor: 'rgba(255, 255, 255, 0.05)', padding: '2px 6px', borderRadius: '4px' }}>{sig.score}/10</span></td>
                          <td>₹{sig.price.toFixed(2)}</td>
                          <td>₹{sig.vwap ? sig.vwap.toFixed(2) : '-'}</td>
                          <td style={{ color: isBullish ? 'var(--bullish)' : 'var(--bearish)', fontWeight: 'bold' }}>{isBullish ? '+' : ''}{sig.oi_spurt_pct.toFixed(2)}%</td>
                          <td>₹{sig.turnover ? sig.turnover.toLocaleString(undefined, { maximumFractionDigits: 1 }) : '-'} L</td>
                          <td style={{ fontFamily: 'var(--font-mono)' }}>{sig.volume ? sig.volume.toLocaleString() : '-'}</td>
                          <td style={{ maxWidth: '400px', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }} title={sig.reasons}>{sig.reasons}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </main>
          {selectedStock && (
            <aside className="details-drawer">
              <div className="details-drawer-header">
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <LineChart size={18} className="text-blue" />
                  <h2 style={{ fontSize: '1.1rem', fontFamily: 'var(--font-mono)' }}>{selectedStock.symbol}</h2>
                </div>
                <button className="toast-close-btn" onClick={() => setSelectedStock(null)}><X size={18} /></button>
              </div>
              <div style={{ padding: '12px 24px', borderBottom: '1px solid var(--border-color)', backgroundColor: 'var(--bg-card)' }}>
                <button className="btn btn-primary" style={{ width: '100%', justifyContent: 'center' }} onClick={() => setCurrentPage('history')}><ArrowUpRight size={15} /><span>Analyze Full Historical Page</span></button>
              </div>
              <div className="tab-bar">
                <button className={`tab-btn ${detailTab === 'chart' ? 'active' : ''}`} onClick={() => setDetailTab('chart')}>Sparkline Chart</button>
                <button className={`tab-btn ${detailTab === 'metrics' ? 'active' : ''}`} onClick={() => setDetailTab('metrics')}>Key Metrics</button>
              </div>
              <div className="details-drawer-body">
                {detailTab === 'chart' && (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
                    <div className="sparkline-container">
                      {loadingHistory ? (<div style={{ display: 'flex', height: '100%', alignItems: 'center', justifyContent: 'center' }}><RefreshCw size={20} className="spin" /></div>) : (<Sparkline data={stockHistory} />)}
                    </div>
                    <div className="history-card-detail" style={{ padding: '12px' }}><TradingViewChart symbol={selectedStock.symbol} history={stockHistory} height={250} loading={loadingHistory} /></div>
                  </div>
                )}
                {detailTab === 'metrics' && (
                  <div className="details-section">
                    <span className="details-section-title">F&O Metrics Snap</span>
                    {loadingHistory ? (<div style={{ padding: '20px', textAlign: 'center', color: 'var(--text-muted)' }}><RefreshCw size={20} className="spin" /></div>) : stockHistory.length > 0 ? (
                      (() => {
                        const latest = stockHistory[stockHistory.length - 1];
                        return (
                          <div style={{ display: 'flex', flexDirection: 'column', gap: '10px', fontSize: '0.8rem' }}>
                            <div style={{ display: 'flex', justifyContent: 'space-between', borderBottom: '1px solid var(--border-color)', paddingBottom: '6px' }}><span>Spot Price:</span><strong style={{ color: 'var(--text-primary)' }}>₹{latest.price.toFixed(2)}</strong></div>
                            <div style={{ display: 'flex', justifyContent: 'space-between', borderBottom: '1px solid var(--border-color)', paddingBottom: '6px' }}><span>Volume:</span><strong style={{ color: 'var(--text-primary)' }}>{latest.volume.toLocaleString()}</strong></div>
                            <div style={{ display: 'flex', justifyContent: 'space-between', borderBottom: '1px solid var(--border-color)', paddingBottom: '6px' }}><span>VWAP:</span><strong style={{ color: 'var(--text-primary)' }}>₹{latest.vwap ? latest.vwap.toFixed(2) : '-'}</strong></div>
                            <div style={{ display: 'flex', justifyContent: 'space-between', borderBottom: '1px solid var(--border-color)', paddingBottom: '6px' }}><span>Call OI change:</span><strong style={{ color: 'var(--text-primary)' }}>{latest.ce_coi ? latest.ce_coi.toLocaleString() : '-'}</strong></div>
                            <div style={{ display: 'flex', justifyContent: 'space-between', borderBottom: '1px solid var(--border-color)', paddingBottom: '6px' }}><span>Put OI change:</span><strong style={{ color: 'var(--text-primary)' }}>{latest.pe_coi ? latest.pe_coi.toLocaleString() : '-'}</strong></div>
                          </div>
                        );
                      })()
                    ) : (<span style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>No historical snapshots.</span>)}
                  </div>
                )}
              </div>
            </aside>
          )}
        </div>
      ) : (
        <div className="dashboard-body">
          <main className="main-panel" style={{ borderLeft: 'none' }}>
            {/* Top Single Row Sector Heatmap */}
            {Object.keys(indices).length > 0 && (
              <div className="top-sector-heatmap-row">
                {Object.entries(indices)
                  .filter(([name]) => SECTOR_INDICES.includes(name.toUpperCase()))
                  .map(([name, pctChange]) => {
                    const isUp = pctChange >= 0;
                    const style = getHeatmapStyle(pctChange);
                    return (
                      <div 
                        key={name} 
                        className={`top-sector-tile ${selectedSector === name ? 'active' : ''}`} 
                        style={style}
                        onClick={() => setSelectedSector(prev => prev === name ? 'ALL' : name)}
                      >
                        <span className="top-sector-name">{name.replace('NIFTY ', '')}</span>
                        <span className="top-sector-pct">
                          {isUp ? '+' : ''}{pctChange.toFixed(2)}%
                        </span>
                      </div>
                    );
                  })}
              </div>
            )}

            <div className="panel-header">
              <div className="panel-title" style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: '16px' }}>
                <Zap size={18} className="text-warning" />
                <h2 style={{ marginRight: '8px' }}>Breakouts Log</h2>

                {/* Date Navigation Panel */}
                <div className="date-navigation-panel">
                  <button 
                    className="btn-nav"
                    onClick={handlePrevDay}
                    disabled={availableDates.indexOf(selectedDate) >= availableDates.length - 1}
                    title="Previous Day"
                  >
                    ◀
                  </button>
                  
                  <select 
                    value={selectedDate} 
                    onChange={(e) => setSelectedDate(e.target.value)}
                    className="date-select-dropdown"
                  >
                    {availableDates.length > 0 ? (
                      availableDates.map(d => (
                        <option key={d} value={d}>
                          {formatDisplayDate(d)}
                        </option>
                      ))
                    ) : (
                      <option value={selectedDate}>{formatDisplayDate(selectedDate)}</option>
                    )}
                  </select>
                  
                  <input 
                    type="date"
                    value={selectedDate}
                    onChange={(e) => {
                      if (e.target.value) setSelectedDate(e.target.value);
                    }}
                    className="date-input-picker"
                  />
                  
                  <button 
                    className="btn-nav"
                    onClick={handleNextDay}
                    disabled={availableDates.indexOf(selectedDate) <= 0}
                    title="Next Day"
                  >
                    ▶
                  </button>

                  {selectedDate !== getTodayDateString() && (
                    <button 
                      className="btn-today"
                      onClick={() => setSelectedDate(getTodayDateString())}
                    >
                      Today
                    </button>
                  )}
                </div>
                
                {/* View toggles */}
                <div className="filter-pills">
                  <button 
                    className={`filter-pill ${viewMode === 'table' ? 'active' : ''}`}
                    onClick={() => setViewMode('table')}
                    title="CSV Tabular Grid layout"
                  >
                    <FileSpreadsheet size={13} style={{ marginRight: '4px', verticalAlign: 'middle' }} />
                    CSV Table
                  </button>
                  <button 
                    className={`filter-pill ${viewMode === 'cards' ? 'active' : ''}`}
                    onClick={() => setViewMode('cards')}
                    title="Cards Grid visual layout"
                  >
                    <LayoutGrid size={13} style={{ marginRight: '4px', verticalAlign: 'middle' }} />
                    Cards Grid
                  </button>
                  <button 
                    className={`filter-pill ${viewMode === 'heatmap' ? 'active' : ''}`}
                    onClick={() => setViewMode('heatmap')}
                    title="Visual Sector performance Heatmap"
                  >
                    <Activity size={13} style={{ marginRight: '4px', verticalAlign: 'middle' }} />
                    Sector Heatmap
                  </button>
                </div>
                
                {/* Active sector filter pill */}
                {selectedSector !== 'ALL' && (
                  <div className="active-sector-pill" style={{
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: '6px',
                    backgroundColor: 'var(--accent-purple-glow)',
                    border: '1px solid var(--accent-purple)',
                    borderRadius: '20px',
                    padding: '4px 10px',
                    fontSize: '0.75rem',
                    fontWeight: 'bold',
                    color: 'var(--text-primary)',
                    fontFamily: 'var(--font-sans)',
                  }}>
                    <span>Sector: {selectedSector.replace('NIFTY ', '')}</span>
                    <button 
                      onClick={() => setSelectedSector('ALL')}
                      style={{
                        background: 'transparent',
                        border: 'none',
                        padding: 0,
                        margin: 0,
                        display: 'inline-flex',
                        alignItems: 'center',
                        justifyContent: 'center',
                        cursor: 'pointer',
                        color: 'var(--text-muted)',
                      }}
                      onMouseEnter={(e) => e.currentTarget.style.color = 'var(--text-primary)'}
                      onMouseLeave={(e) => e.currentTarget.style.color = 'var(--text-muted)'}
                      title="Clear Sector Filter"
                    >
                      <X size={14} />
                    </button>
                  </div>
                )}
              </div>
              
              <div className="panel-actions">
                {hasActiveFilters && (
                  <button 
                    className="btn btn-primary" 
                    onClick={handleResetFilters}
                    style={{ padding: '6px 12px', fontSize: '0.75rem', border: '1px solid var(--accent-purple)' }}
                  >
                    Reset Table Filters
                  </button>
                )}

                <div className="filter-pills">
                  <span className="score-label" style={{ alignSelf: 'center', marginRight: '6px' }}>Strategy:</span>
                  {['ALL', 'S1', 'S2', 'S3', 'S4'].map(strat => (
                    <button
                      key={strat}
                      className={`filter-pill ${selectedStrategy === strat ? 'active' : ''}`}
                      onClick={() => setSelectedStrategy(strat)}
                    >
                      {strat === 'ALL' ? 'ALL' : getStrategyName(strat)}
                    </button>
                  ))}
                </div>

                <div className="filter-pills">
                  <span className="score-label" style={{ alignSelf: 'center', marginRight: '6px' }}>Type:</span>
                  {['ALL', 'BREAKOUT', 'BREAKDOWN', 'CONTINUATION', 'REVERSAL'].map(type => (
                    <button
                      key={type}
                      className={`filter-pill ${selectedType === type ? 'active' : ''}`}
                      onClick={() => setSelectedType(type)}
                    >
                      {type}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            <div className="signals-log-container">
              {loadingSignals ? (
                <div className="empty-state">
                  <RefreshCw size={40} className="spin" />
                  <h3>Fetching recent alerts...</h3>
                </div>
              ) : filteredSignals.length === 0 ? (
                <div className="empty-state">
                  <FileSpreadsheet size={44} />
                  <h3>No Breakouts Logged</h3>
                  <p>Monitored strategies will post breakouts here as they trigger during trading hours.</p>
                </div>
              ) : viewMode === 'table' ? (
                /* TABULAR LOG: MATCHING MOMENTUM_STOCKS.CSV */
                <div className="csv-table-container">
                  <table className="csv-table">
                    <thead>
                      <tr>
                        {columns.map(col => (
                          <th 
                            key={col.key} 
                            className="sortable-header"
                            onClick={() => handleSort(col.key)}
                          >
                            <div className="header-title-row">
                              <span>{col.label}</span>
                              <span className="sort-icon">{getSortIcon(col.key)}</span>
                            </div>
                            <input 
                              type="text" 
                              placeholder={`Filter...`}
                              value={columnFilters[col.key] || ''} 
                              onChange={(e) => handleFilterChange(col.key, e.target.value)}
                              onClick={(e) => e.stopPropagation()} // Prevent sorting when clicking input
                              className="column-filter-input"
                            />
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {sortedAndFilteredRows.map((row, idx) => (
                        <tr key={row.id + '-' + idx}>
                          <td>{row.date}</td>
                          <td style={{ fontWeight: 'bold' }}>{row.timestamp.split(' ')[1] || row.timestamp}</td>
                          {/* Symbol Column: Clickable button to trigger drawer */}
                          <td>
                            <button 
                              className="symbol-link-btn" 
                              onClick={() => handleSelectSymbol(row.symbol)}
                            >
                              {row.symbol}
                            </button>
                          </td>
                          <td>{row.macro}</td>
                          <td>₹{row.price.toFixed(2)}</td>
                          <td style={{ color: row.score > 0 ? 'var(--bullish)' : row.score < 0 ? 'var(--bearish)' : 'inherit', fontWeight: 'bold' }}>
                            {row.score > 0 ? `+${row.score}` : row.score}
                          </td>
                          <td>{row.rsi.toFixed(1)}</td>
                          <td>{row.adx.toFixed(1)}</td>
                          <td>₹{row.atr.toFixed(1)}</td>
                          <td className="text-bearish">{row.futureDiscount > 0 ? `-${row.futureDiscount.toFixed(2)}%` : '0.00%'}</td>
                          <td className="text-bullish">{row.tradingPremium > 0 ? `+${row.tradingPremium.toFixed(2)}%` : '0.00%'}</td>
                          <td>₹{row.suggestedSL.toFixed(1)}</td>
                          <td>₹{row.suggestedTarget.toFixed(1)}</td>
                          <td style={{ color: row.ceCoi < 0 ? 'var(--bullish)' : row.ceCoi > 0 ? 'var(--bearish)' : 'inherit', fontWeight: 'bold', fontFamily: 'var(--font-mono)' }}>
                            {row.ceCoi ? `${row.ceCoi > 0 ? '+' : ''}${row.ceCoi.toLocaleString()}` : '0'}
                          </td>
                          <td style={{ color: row.peCoi > 0 ? 'var(--bullish)' : row.peCoi < 0 ? 'var(--bearish)' : 'inherit', fontWeight: 'bold', fontFamily: 'var(--font-mono)' }}>
                            {row.peCoi ? `${row.peCoi > 0 ? '+' : ''}${row.peCoi.toLocaleString()}` : '0'}
                          </td>
                          <td>₹{row.vwap ? row.vwap.toFixed(2) : '0.00'}</td>
                          <td style={{ color: row.vwapStatus.includes("Sustained") ? 'var(--bullish)' : row.vwapStatus.includes("Reverted") ? 'var(--bearish)' : 'inherit', fontWeight: 'bold' }}>
                            {row.vwapStatus}
                          </td>
                          <td className={row.s2Color}>{row.s2Type}</td>
                          <td>{row.s2Time}</td>
                          <td className={row.s1Color}>{row.s1Type}</td>
                          <td>{row.s1Time}</td>
                          <td className={row.s4Color}>{row.s4Type}</td>
                          <td>{row.s4Time}</td>
                          <td className={row.s3Color}>{row.s3Type}</td>
                          <td>{row.s3Time}</td>
                          <td style={{ maxWidth: '300px', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }} title={row.reasons}>
                            {row.reasons}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : viewMode === 'cards' ? (
                /* CARDS GRID VIEW */
                <div style={{ display: 'flex', flexDirection: 'column', gap: '16px', width: '100%' }}>
                  {/* Grid filters bar */}
                  <div className="grid-filters-bar" style={{
                    display: 'flex',
                    gap: '16px',
                    alignItems: 'center',
                    backgroundColor: 'var(--bg-secondary)',
                    padding: '12px 16px',
                    borderRadius: '8px',
                    border: '1px solid var(--border-color)',
                    flexWrap: 'wrap'
                  }}>
                    <span style={{ fontSize: '0.8rem', fontWeight: 'bold', color: 'var(--text-muted)' }}>Quick Grid Filters:</span>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                      <span style={{ fontSize: '0.75rem', color: 'var(--text-secondary)' }}>Symbol:</span>
                      <input 
                        type="text" 
                        placeholder="Filter Symbol..."
                        value={columnFilters['symbol'] || ''}
                        onChange={(e) => handleFilterChange('symbol', e.target.value)}
                        className="column-filter-input"
                        style={{ width: '140px' }}
                      />
                    </div>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                      <span style={{ fontSize: '0.75rem', color: 'var(--text-secondary)' }}>Sector:</span>
                      <input 
                        type="text" 
                        placeholder="Filter Sector..."
                        value={columnFilters['macro'] || ''}
                        onChange={(e) => handleFilterChange('macro', e.target.value)}
                        className="column-filter-input"
                        style={{ width: '140px' }}
                      />
                    </div>
                  </div>

                  {filteredSignalsForCards.length === 0 ? (
                    <div className="empty-state" style={{ border: '1px dashed var(--border-color)', borderRadius: '8px', padding: '40px', width: '100%', boxSizing: 'border-box' }}>
                      <FileSpreadsheet size={32} style={{ color: 'var(--text-muted)' }} />
                      <h4 style={{ margin: '12px 0 6px 0' }}>No Cards Match Grid Filters</h4>
                      <p style={{ margin: 0, fontSize: '0.8rem', color: 'var(--text-muted)' }}>Try resetting or modifying your Quick Grid Filters.</p>
                    </div>
                  ) : (
                    <div className="signals-grid">
                      {filteredSignalsForCards.map(sig => {
                        const isBullish = ['BREAKOUT', 'CONTINUATION', 'BULLISH'].some(x => sig.signal_type.toUpperCase().includes(x));
                        const signalTypeClean = sig.signal_type.replace('_', ' ');
                        const meta = stocks.find(s => s.symbol === sig.symbol);
                        
                        return (
                          <div 
                            key={sig.id} 
                            className={`signal-card ${isBullish ? 'bullish-border' : 'bearish-border'}`}
                          >
                            <div className="signal-card-header">
                              <div className="signal-meta">
                                <span 
                                  className="signal-sym clickable" 
                                  onClick={() => handleSelectSymbol(sig.symbol)}
                                  title="Click to view history"
                                >
                                  {sig.symbol}
                                  <span className={`badge ${isBullish ? 'bg-bullish-badge' : 'bg-bearish-badge'}`}>
                                    {isBullish ? <TrendingUp size={10} /> : <TrendingDown size={10} />}
                                    {signalTypeClean}
                                  </span>
                                </span>
                                <span className="signal-date" style={{ fontWeight: 'bold', color: '#000000' }}>
                                  <Clock size={10} style={{ marginRight: '4px', verticalAlign: 'middle', color: '#000000' }} />
                                  {sig.timestamp}
                                </span>
                              </div>
                              <div className="signal-type-badges">
                                <span className="strategy-badge">{getStrategyName(sig.strategy)}</span>
                                <div className="score-display">
                                  <span className="score-label">Score</span>
                                  <span className="score-val" style={{ color: sig.score > 0 ? 'var(--bullish)' : sig.score < 0 ? 'var(--bearish)' : 'inherit' }}>
                                    {sig.score > 0 ? `+${sig.score}` : sig.score}
                                  </span>
                                </div>
                              </div>
                            </div>

                            <div className="signal-metrics">
                              <div className="metric-box">
                                <span className="metric-lbl">Signal Price</span>
                                <span className="metric-val">₹{sig.price.toFixed(2)}</span>
                              </div>
                              <div className="metric-box" style={{ textAlign: 'right' }}>
                                <span className="metric-lbl">Target / SL</span>
                                <span className="metric-val" style={{ fontSize: '0.8rem' }}>
                                  T: ₹{sig.suggested_target.toFixed(1)} <br />
                                  SL: ₹{sig.suggested_sl.toFixed(1)}
                                </span>
                              </div>
                            </div>

                            <div className="card-technical-details" style={{ display: 'grid', gridTemplateColumns: '1.2fr 1fr', gap: '6px 8px', fontSize: '0.72rem', borderTop: '1px solid var(--border-color)', paddingTop: '8px', marginTop: '2px' }}>
                              <div>
                                <span style={{ color: 'var(--text-muted)' }}>Sector: </span>
                                <span style={{ fontWeight: 'bold' }}>{meta?.sector || 'Unknown'}</span>
                              </div>
                              <div style={{ textAlign: 'right' }}>
                                <span style={{ color: 'var(--text-muted)' }}>Intraday: </span>
                                <span style={{ fontWeight: 'bold', color: (meta?.p_change ?? 0) >= 0 ? 'var(--bullish)' : 'var(--bearish)' }}>
                                  {(meta?.p_change ?? 0) >= 0 ? '+' : ''}{(meta?.p_change ?? 0).toFixed(2)}%
                                </span>
                              </div>
                              <div>
                                <span style={{ color: 'var(--text-muted)' }}>Daily Support: </span>
                                <span>₹{meta?.daily_support ? meta.daily_support.toFixed(1) : '-'}</span>
                              </div>
                              <div style={{ textAlign: 'right' }}>
                                <span style={{ color: 'var(--text-muted)' }}>Daily Resist: </span>
                                <span>₹{meta?.daily_resistance ? meta.daily_resistance.toFixed(1) : '-'}</span>
                              </div>
                              <div>
                                <span style={{ color: 'var(--text-muted)' }}>RSI / ADX: </span>
                                <span>{meta?.daily_rsi ? meta.daily_rsi.toFixed(1) : '-'} / {meta?.daily_adx ? meta.daily_adx.toFixed(1) : '-'}</span>
                              </div>
                              <div style={{ textAlign: 'right' }}>
                                <span style={{ color: 'var(--text-muted)' }}>ATR: </span>
                                <span>₹{meta?.daily_atr ? meta.daily_atr.toFixed(1) : '-'}</span>
                              </div>
                            </div>

                            {sig.reasons && (
                              <div className="signal-reasons" title={sig.reasons}>
                                {sig.reasons}
                              </div>
                            )}

                            <div className="premium-discounts">
                              <div>
                                <span>Premium: </span>
                                <span className="prem-disc-val text-bullish">
                                  {sig.trading_premium_pct > 0 ? `+${sig.trading_premium_pct.toFixed(2)}%` : '0.00%'}
                                </span>
                              </div>
                              <div>
                                <span>Discount: </span>
                                <span className="prem-disc-val text-bearish">
                                  {sig.future_discount_pct > 0 ? `-${sig.future_discount_pct.toFixed(2)}%` : '0.00%'}
                                </span>
                              </div>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              ) : (
                /* SECTOR & MARKET HEATMAP VIEW */
                <div className="heatmap-container" style={{ display: 'flex', flexDirection: 'column', gap: '28px' }}>
                  {/* Sectoral Indices Section */}
                  <div>
                    <h3 style={{ fontSize: '0.9rem', textTransform: 'uppercase', color: 'var(--text-muted)', marginBottom: '14px', letterSpacing: '0.05em' }}>
                      Sectoral Indices Performance heatmap
                    </h3>
                    <div className="heatmap-grid">
                      {Object.entries(indices)
                        .filter(([name]) => SECTOR_INDICES.includes(name.toUpperCase()))
                        .map(([name, pctChange]) => {
                          const isUp = pctChange >= 0;
                          const style = getHeatmapStyle(pctChange);
                          return (
                            <div 
                              key={name} 
                              className={`heatmap-tile ${selectedSector === name ? 'active' : ''}`} 
                              style={style}
                              onClick={() => setSelectedSector(prev => prev === name ? 'ALL' : name)}
                            >
                              <span className="heatmap-tile-name">{name.replace('NIFTY ', '')}</span>
                              <span className="heatmap-tile-pct">
                                {isUp ? '+' : ''}{pctChange.toFixed(2)}%
                              </span>
                            </div>
                          );
                        })}
                    </div>
                  </div>

                  {/* Broad Market Indices Section */}
                  <div>
                    <h3 style={{ fontSize: '0.9rem', textTransform: 'uppercase', color: 'var(--text-muted)', marginBottom: '14px', letterSpacing: '0.05em' }}>
                      Broad Market Indices Performance heatmap
                    </h3>
                    <div className="heatmap-grid">
                      {Object.entries(indices)
                        .filter(([name]) => BROAD_INDICES.includes(name.toUpperCase()))
                        .map(([name, pctChange]) => {
                          const isUp = pctChange >= 0;
                          const style = getHeatmapStyle(pctChange);
                          return (
                            <div key={name} className="heatmap-tile" style={style}>
                              <span className="heatmap-tile-name">{name}</span>
                              <span className="heatmap-tile-pct">
                                {isUp ? '+' : ''}{pctChange.toFixed(2)}%
                              </span>
                            </div>
                          );
                        })}
                    </div>
                  </div>
                </div>
              )}
            </div>
          </main>

          {/* RIGHT DRAWER: DETAILED STOCK METRICS EXPLORER */}
          {selectedStock && (
            <aside className="details-drawer">
              <div className="details-drawer-header">
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                  <LineChart size={18} className="text-blue" />
                  <h2 style={{ fontSize: '1.1rem', fontFamily: 'var(--font-mono)' }}>{selectedStock.symbol}</h2>
                </div>
                <button className="toast-close-btn" onClick={() => setSelectedStock(null)}>
                  <X size={18} />
                </button>
              </div>

              {/* NAVIGATE TO FULL HISTORICAL PAGE BUTTON */}
              <div style={{ padding: '12px 24px', borderBottom: '1px solid var(--border-color)', backgroundColor: 'var(--bg-card)' }}>
                <button 
                  className="btn btn-primary" 
                  style={{ width: '100%', justifyContent: 'center' }}
                  onClick={() => setCurrentPage('history')}
                >
                  <ArrowUpRight size={15} />
                  <span>Analyze Full Historical Page</span>
                </button>
              </div>

              <div className="tab-bar">
                <button 
                  className={`tab-btn ${detailTab === 'chart' ? 'active' : ''}`}
                  onClick={() => setDetailTab('chart')}
                >
                  Sparkline Chart
                </button>
                <button 
                  className={`tab-btn ${detailTab === 'metrics' ? 'active' : ''}`}
                  onClick={() => setDetailTab('metrics')}
                >
                  Key Metrics
                </button>
                <button 
                  className={`tab-btn ${detailTab === 'breakouts' ? 'active' : ''}`}
                  onClick={() => setDetailTab('breakouts')}
                >
                  Breakouts ({selectedStockBreakouts.length})
                </button>
                <button 
                  className={`tab-btn ${detailTab === 'snapshots' ? 'active' : ''}`}
                  onClick={() => setDetailTab('snapshots')}
                >
                  Price Logs ({stockHistory.length})
                </button>
              </div>

              <div className="details-drawer-body">
                {detailTab === 'chart' && (
                  <>
                    <div className="details-section">
                      <span className="details-section-title">Industry Profile</span>
                      <div className="detail-item" style={{ marginTop: '4px' }}>
                        <span className="detail-lbl">Sector / Industry</span>
                        <span className="detail-val" style={{ fontFamily: 'var(--font-sans)', fontSize: '0.85rem' }}>
                          {selectedStock.sector} - {selectedStock.industry}
                        </span>
                      </div>
                    </div>

                    <div className="details-section">
                      <span className="details-section-title">Interactive Candlestick Chart</span>
                      <div style={{ marginTop: '8px' }}>
                        <TradingViewChart symbol={selectedStock.symbol} history={stockHistory} height={300} loading={loadingHistory} />
                      </div>
                    </div>

                    <div className="details-section">
                      <span className="details-section-title">Intraday Activity Sparkline (All History)</span>
                      {loadingHistory ? (
                        <div style={{ height: '120px', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
                          <p style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>Loading history...</p>
                        </div>
                      ) : (
                        <Sparkline data={stockHistory} height={100} width={360} />
                      )}
                    </div>
                  </>
                )}

                {detailTab === 'breakouts' && (
                  <div className="details-section">
                    <span className="details-section-title">Historical Breakout Triggers (All Days)</span>
                    {loadingStockBreakouts ? (
                      <div style={{ padding: '24px', textAlign: 'center', color: 'var(--text-muted)' }}>
                        <RefreshCw size={24} className="spin" />
                        <p style={{ fontSize: '0.75rem', marginTop: '8px' }}>Loading breakouts...</p>
                      </div>
                    ) : selectedStockBreakouts.length === 0 ? (
                      <div style={{ padding: '24px', textAlign: 'center', color: 'var(--text-muted)' }}>
                        <p style={{ fontSize: '0.75rem' }}>No breakouts recorded for this stock yet.</p>
                      </div>
                    ) : (
                      <div className="detail-list-scroll">
                        {selectedStockBreakouts.map(sig => {
                          const isBullish = ['BREAKOUT', 'CONTINUATION', 'BULLISH'].some(x => sig.signal_type.toUpperCase().includes(x));
                          return (
                            <div key={sig.id} className="detail-list-item">
                              <div style={{ display: 'flex', flexDirection: 'column', gap: '2px' }}>
                                <span style={{ fontWeight: 'bold', fontSize: '0.8rem' }}>
                                  {getStrategyName(sig.strategy)}: <span className={isBullish ? 'text-bullish' : 'text-bearish'}>{sig.signal_type}</span>
                                </span>
                                <span style={{ color: 'var(--text-muted)', fontSize: '0.65rem' }}>{sig.timestamp}</span>
                                <span style={{ color: 'var(--text-secondary)', fontSize: '0.7rem', marginTop: '2px' }}>{sig.reasons}</span>
                              </div>
                              <div style={{ textAlign: 'right', display: 'flex', flexDirection: 'column', justifyContent: 'center' }}>
                                <span style={{ fontWeight: 'bold' }}>₹{sig.price.toFixed(2)}</span>
                                <span style={{ fontSize: '0.65rem', color: sig.score > 0 ? 'var(--bullish)' : sig.score < 0 ? 'var(--bearish)' : 'inherit' }}>
                                  Score: {sig.score}
                                </span>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                )}

                {detailTab === 'snapshots' && (
                  <div className="details-section">
                    <span className="details-section-title">Historic Price Snapshot Logs (All Days)</span>
                    {loadingHistory ? (
                      <div style={{ padding: '24px', textAlign: 'center', color: 'var(--text-muted)' }}>
                        <RefreshCw size={24} className="spin" />
                        <p style={{ fontSize: '0.75rem', marginTop: '8px' }}>Loading price logs...</p>
                      </div>
                    ) : stockHistory.length === 0 ? (
                      <div style={{ padding: '24px', textAlign: 'center', color: 'var(--text-muted)' }}>
                        <p style={{ fontSize: '0.75rem' }}>No price snapshots found.</p>
                      </div>
                    ) : (
                      <div className="detail-list-scroll">
                        {[...stockHistory].reverse().map(snap => (
                          <div key={snap.id} className="detail-list-item" style={{ fontFamily: 'var(--font-mono)' }}>
                            <div>
                              <span style={{ fontWeight: 'bold' }}>₹{snap.price.toFixed(2)}</span>
                              <div style={{ color: 'var(--text-muted)', fontSize: '0.65rem', fontFamily: 'var(--font-sans)', marginTop: '2px' }}>
                                {snap.timestamp}
                              </div>
                            </div>
                            <div style={{ textAlign: 'right', fontSize: '0.7rem' }}>
                              <span>Vol: {snap.volume.toLocaleString()}</span>
                              <div style={{ color: 'var(--text-muted)', fontSize: '0.6rem', marginTop: '2px' }}>
                                CE: {snap.ce_coi.toLocaleString()} | PE: {snap.pe_coi.toLocaleString()}
                              </div>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}

                {detailTab === 'metrics' && (
                  <div className="details-section">
                    <span className="details-section-title">NSE Real-Time Metrics & Order Book</span>
                    {loadingHistory ? (
                      <div style={{ padding: '24px', textAlign: 'center', color: 'var(--text-muted)' }}>
                        <RefreshCw size={24} className="spin" />
                        <p style={{ fontSize: '0.75rem', marginTop: '8px' }}>Loading metrics...</p>
                      </div>
                    ) : stockHistory.length === 0 ? (
                      <div style={{ padding: '24px', textAlign: 'center', color: 'var(--text-muted)' }}>
                        <p style={{ fontSize: '0.75rem' }}>No snapshot history found to extract metrics.</p>
                      </div>
                    ) : (() => {
                      const latest = stockHistory[stockHistory.length - 1];
                      const changePct = latest.p_change ?? 0;
                      const changeColor = changePct >= 0 ? 'var(--bullish)' : 'var(--bearish)';
                      const changeSign = changePct >= 0 ? '+' : '';
                      const buySellRatio = latest.total_sell_qty && latest.total_sell_qty > 0 
                        ? (latest.total_buy_qty ?? 0) / latest.total_sell_qty 
                        : 0;
                      
                      const formatVolume = (vol: number) => {
                        if (vol >= 10000000) return `${(vol / 10000000).toFixed(2)} Cr`;
                        if (vol >= 100000) return `${(vol / 100000).toFixed(2)} L`;
                        if (vol >= 1000) return `${(vol / 1000).toFixed(1)} K`;
                        return vol.toFixed(0);
                      };

                      return (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '16px', marginTop: '12px' }}>
                          {/* Intraday Quote Info */}
                          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: '12px' }}>
                            <div className="detail-item">
                              <span className="detail-lbl">Open Price</span>
                              <span className="detail-val">₹{latest.open ? latest.open.toFixed(2) : '-'}</span>
                            </div>
                            <div className="detail-item">
                              <span className="detail-lbl">Previous Close</span>
                              <span className="detail-val">₹{latest.prev_close ? latest.prev_close.toFixed(2) : '-'}</span>
                            </div>
                            <div className="detail-item">
                              <span className="detail-lbl">Day High</span>
                              <span className="detail-val" style={{ color: 'var(--bullish)' }}>
                                ₹{latest.high ? latest.high.toFixed(2) : '-'}
                              </span>
                            </div>
                            <div className="detail-item">
                              <span className="detail-lbl">Day Low</span>
                              <span className="detail-val" style={{ color: 'var(--bearish)' }}>
                                ₹{latest.low ? latest.low.toFixed(2) : '-'}
                              </span>
                            </div>
                            <div className="detail-item">
                              <span className="detail-lbl">Intraday Change</span>
                              <span className="detail-val" style={{ color: changeColor }}>
                                {latest.change ? `₹${latest.change.toFixed(2)}` : '-'} ({changeSign}{changePct.toFixed(2)}%)
                              </span>
                            </div>
                            <div className="detail-item">
                              <span className="detail-lbl">VWAP</span>
                              <span className="detail-val">₹{latest.vwap ? latest.vwap.toFixed(2) : '-'}</span>
                            </div>
                          </div>

                          {/* Order Book Depth & Delivery */}
                          <div style={{ borderTop: '1px solid var(--border-color)', paddingTop: '12px' }}>
                            <span className="details-section-title" style={{ fontSize: '0.75rem', marginBottom: '8px', opacity: 0.8 }}>
                              Order Book Depth & Delivery Watch
                            </span>
                            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: '12px' }}>
                              <div className="detail-item">
                                <span className="detail-lbl">Total Buy Quantity</span>
                                <span className="detail-val" style={{ color: 'var(--bullish)' }}>
                                  {latest.total_buy_qty ? formatVolume(latest.total_buy_qty) : '-'}
                                </span>
                              </div>
                              <div className="detail-item">
                                <span className="detail-lbl">Total Sell Quantity</span>
                                <span className="detail-val" style={{ color: 'var(--bearish)' }}>
                                  {latest.total_sell_qty ? formatVolume(latest.total_sell_qty) : '-'}
                                </span>
                              </div>
                              <div className="detail-item">
                                <span className="detail-lbl">Buy/Sell Ratio</span>
                                <span className="detail-val" style={{ color: buySellRatio >= 1.0 ? 'var(--bullish)' : 'var(--bearish)' }}>
                                  {buySellRatio > 0 ? buySellRatio.toFixed(2) : '-'}
                                </span>
                              </div>
                              <div className="detail-item">
                                <span className="detail-lbl">Deliverable Qty</span>
                                <span className="detail-val">
                                  {latest.delivery_qty ? formatVolume(latest.delivery_qty) : '-'}
                                </span>
                              </div>
                              <div className="detail-item" style={{ gridColumn: 'span 2' }}>
                                <span className="detail-lbl">Delivery % of Traded Qty</span>
                                <span className="detail-val" style={{ fontWeight: '600' }}>
                                  {latest.delivery_pct ? `${latest.delivery_pct.toFixed(2)}%` : '-'}
                                </span>
                              </div>
                            </div>
                          </div>

                          {/* Options Analysis Summary */}
                          <div style={{ borderTop: '1px solid var(--border-color)', paddingTop: '12px' }}>
                            <span className="details-section-title" style={{ fontSize: '0.75rem', marginBottom: '8px', opacity: 0.8 }}>
                              Intraday Options Summary
                            </span>
                            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: '12px' }}>
                              <div className="detail-item">
                                <span className="detail-lbl">Call Change in OI (COI)</span>
                                <span className="detail-val" style={{ color: latest.ce_coi < 0 ? 'var(--bearish)' : 'inherit' }}>
                                  {latest.ce_coi ? `${latest.ce_coi > 0 ? '+' : ''}${latest.ce_coi.toLocaleString()}` : '-'}
                                </span>
                              </div>
                              <div className="detail-item">
                                <span className="detail-lbl">Put Change in OI (POI)</span>
                                <span className="detail-val" style={{ color: latest.pe_coi > 0 ? 'var(--bullish)' : 'inherit' }}>
                                  {latest.pe_coi ? `${latest.pe_coi > 0 ? '+' : ''}${latest.pe_coi.toLocaleString()}` : '-'}
                                </span>
                              </div>
                              <div className="detail-item">
                                <span className="detail-lbl">Max Call OI Strike</span>
                                <span className="detail-val">₹{latest.max_ce_strike ? latest.max_ce_strike.toLocaleString() : '-'}</span>
                              </div>
                              <div className="detail-item">
                                <span className="detail-lbl">Max Put OI Strike</span>
                                <span className="detail-val">₹{latest.max_pe_strike ? latest.max_pe_strike.toLocaleString() : '-'}</span>
                              </div>
                              <div className="detail-item">
                                <span className="detail-lbl">52-Week High</span>
                                <span className="detail-val" style={{ color: 'var(--bullish)', fontSize: '0.8rem' }}>
                                  ₹{latest.fifty_two_week_high ? latest.fifty_two_week_high.toFixed(2) : '-'}
                                </span>
                              </div>
                              <div className="detail-item">
                                <span className="detail-lbl">52-Week Low</span>
                                <span className="detail-val" style={{ color: 'var(--bearish)', fontSize: '0.8rem' }}>
                                  ₹{latest.fifty_two_week_low ? latest.fifty_two_week_low.toFixed(2) : '-'}
                                </span>
                              </div>
                            </div>
                          </div>
                        </div>
                      );
                    })()}
                  </div>
                )}

                <div className="details-section">
                  <span className="details-section-title">Daily Swing Calibration</span>
                  <div className="details-grid">
                    <div className="detail-item">
                      <span className="detail-lbl">Daily Resistance</span>
                      <span className="detail-val" style={{ color: 'var(--bullish)' }}>₹{selectedStock.daily_resistance.toFixed(2)}</span>
                    </div>
                    <div className="detail-item">
                      <span className="detail-lbl">Daily Support</span>
                      <span className="detail-val" style={{ color: 'var(--bearish)' }}>₹{selectedStock.daily_support.toFixed(2)}</span>
                    </div>
                    <div className="detail-item">
                      <span className="detail-lbl">ATR (20 Day volatility)</span>
                      <span className="detail-val">₹{selectedStock.daily_atr.toFixed(2)}</span>
                    </div>
                    <div className="detail-item">
                      <span className="detail-lbl">Daily MACD</span>
                      <span className="detail-val" style={{ color: selectedStock.daily_macd >= 0 ? 'var(--bullish)' : 'var(--bearish)' }}>
                        {selectedStock.daily_macd.toFixed(2)}
                      </span>
                    </div>
                  </div>
                </div>

                <div className="details-section">
                  <span className="details-section-title">Indicators Scan</span>
                  <div className="details-grid">
                    <div className="detail-item">
                      <span className="detail-lbl">Relative Strength Index (RSI)</span>
                      <span className="detail-val" style={{ color: selectedStock.daily_rsi > 60 ? 'var(--bullish)' : selectedStock.daily_rsi < 40 ? 'var(--bearish)' : 'inherit' }}>
                        {selectedStock.daily_rsi.toFixed(2)}
                      </span>
                    </div>
                    <div className="detail-item">
                      <span className="detail-lbl">Average Directional Index (ADX)</span>
                      <span className="detail-val">{selectedStock.daily_adx.toFixed(2)}</span>
                    </div>
                  </div>
                  <div style={{ display: 'flex', gap: '8px', padding: '10px', backgroundColor: 'var(--bg-primary)', borderRadius: '6px', fontSize: '0.7rem', color: 'var(--text-muted)', marginTop: '8px' }}>
                    <Info size={14} style={{ flexShrink: 0, color: 'var(--accent-blue)' }} />
                    <span>RSI &gt; 60 suggests bullish momentum. ADX &gt; 25 confirms a strong trending profile.</span>
                  </div>
                </div>
              </div>
            </aside>
          )}
        </div>
      )}

      {/* TOAST STACK OVERLAY */}
      <div className="toast-container">
        {toasts.map(t => (
          <DraggableToast 
            key={t.id} 
            toast={t} 
            onClose={() => removeToast(t.id)} 
          />
        ))}
      </div>
    </div>
  );
}
