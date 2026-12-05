# AI Confluence Engine — Trading Concepts, Blocker Matrix & Backtest Guide

This document records the core intraday F&O strategies, blocker/supporter rules, and multi-day backtest findings integrated into [ai_confluence_engine.py](../app/ai_confluence_engine.py). All upgrades are **additive** — no prior ML weights, pattern memory, or historical setup records are removed.

---

## 1. The 4 Trigger Families

### Family 1: `Lowest-Vol Pullback` (Continuation Pullback Sniper)
* **Concept:** Wait for opening volatility (`09:15–09:30 IST`) to settle, track the running **Day's Lowest 5-min Volume (`min_day_vol`)** from the first 3 candles, and enter on a **pending stop break** of an opposite-color pullback candle that sets a **new `min_day_vol`** (`09:30–10:30 IST` window).
* **Setup Rules:**
  * `09:30` trend move from previous close: `0.80% <= |pct_chg| < 5.0%` (skip `>= 5.0%` already-exhausted movers).
  * Pullback candle must close on the trend side of `VWAP` (`Close > VWAP` for LONG, `Close < VWAP` for SHORT).
  * **Stop Loss:** Single pullback candle's Low (LONG) / High (SHORT), bounded to `0.12%–1.20%` risk.
  * **Target:** `1:2` (`50%` book at `1:2` + Cost SL till `15:15` — **no `10 EMA` trail**, as Cost SL outperformed `10 EMA` in 65-day backtesting).
* **Blockers:**
  * Immediate **`Max Call/Put OI Wall < 0.40%`** ahead of entry.
  * Sector not aligned with `Top 2 Leading/Lagging` (unless `R-Factor >= 1.5`).
  * *(Note: `PDH/PDL` and `Cam R4/S4` within `0.40%` do **not** block this setup — backtest showed `PF 2.21` when pausing right before a level and breaking through it.)*

### Family 2: `VWAP + Pivot Cross / Hold`
*(Standard Floor Pivot `P`, Camarilla `R2/S2` & `R4/S4` — excluding `R3`/`R5`)*

1. **`Pivot Launchpad` (`P ↔ Cam R2/S2` Tight + Room to `R4/S4`):**
   * `|Std P - Cam R2/S2| <= 0.25%` (compressed launchpad) **AND** `Room to Cam R4/S4 >= 0.70%`.
   * Session `VWAP` visits the lower edge (`P` or `R2` for LONG) and freshly crosses above both `P & R2` (`09:20–10:15 IST`) with `r_factor >= 1.5` (or bar volume `>= 2.0x`) and clean wick (`< 35%`).
2. **`Tight Cluster BO` (`All-3 Tight Cluster <= 1.25%`):**
   * When `P`, `Cam R2`, and `Cam R4` (or `P, Cam S2, Cam S4`) are all within `<= 1.25%` span and `VWAP` breaks `R4/S4` with volume (`>= 1.5 RF` or `2.0x` bar vol) and clean wick (`< 35%`).
3. **`Camarilla R4 / S4 Cross` & `Camarilla R4 / S4 Hold`:**
   * **Cross:** Fresh `VWAP` crossover of `R4/S4` with opposite rejection wick `< 45%` (blocks extreme hammer/shooting-star traps).
   * **Hold Blockers:** `Hold` (`VWAP` already beyond `R4/S4`) is blocked unless `r_factor >= 1.25` (or bar vol `>= 1.5x`), wick `< 38%`, no `Dead-Cat Bounce` (`Bar 0` opposing move), and not capped by `Max CE/PE OI Wall`.

### Family 3: `Swing / HTF Breakout` (`PDH / PDL`, `Contraction BO`, `Wall Squeeze`)
* **Trigger:** Intraday breakout through `PDH/PDL`, `Max Call/Put OI Wall`, or contraction range expansion.
* **Blockers (`-12` Quality Gate Penalty):**
  * Low relative volume (`rvol_10 < 1.20`) at `PDH/PDL` cross.
  * `Zero Air-Pocket` where uncrossed `Cam R4/S4` sits `< 0.35%` ahead of `PDH/PDL`.

### Family 4: `Candle Pattern Reversal` (`Call / Put Wall Defense`)
* **Trigger:** Bullish/Bearish defense or rejection wick (`>= 40%`) at `Max Call/Put OI Wall` while respecting `VWAP`.
* **Blocker (`-15` Quality Gate Penalty):**
  * **Intraday `ATR > 105%` already consumed:** Reversals against `2x-ATR` trend days fail heavily (`PF 0.72` in backtest) and are penalized so counter-trend traps are suppressed.

---

## 2. Verified Backtest Benchmarks (5m DB)

| Strategy / Filter Tested | Sample (`N`) | Win Rate | Profit Factor | Avg Result |
| :--- | :---: | :---: | :---: | :---: |
| **`Lowest-Vol Pullback` (`09:30–10:30`, `50% 1:2 + Cost SL`, No `10 EMA`)** | `2,178` | `48.9%` | **`2.15`** | `+0.59R` |
| **`Lowest-Vol Pullback` (`10:35–12:00` late window)** | `1,319` | `46.4%` | `1.87` | `+0.47R` |
| **`Lowest-Vol Pullback` (`ATR > 75%` Trend Days)** | `501` | `53%+` | **`2.29–2.75`** | `+0.63R+` |
| **`Pivot Launchpad` (`Tight P↔R2/S2 <=0.25% + Room>=0.7% + Vol>=2x + Wick<35%`)** | `83` | `37.5%` | **`1.46`** | `+0.14%` |
| **`All-3 Tight Cluster` (`P, R2/S2, R4/S4 <= 1.2%` + `VWAP` cross)** | `607` | `36.2%` | **`1.45`** | `+0.14%` |
| **`Cam R4/S4 Cross` (Clean Opp Wick `< 45%` vs `>= 45%`)** | `420` vs `118` | `42.6%` vs `39.7%` | **`1.69`** vs `1.45` | `+0.19%` vs `+0.15%` |
| **`Cam R4/S4 Hold` (Clean `Vol>=1.5x + Wick<35%` vs Blocked Junk)** | `1,016` vs `1,322` | `37.5%` vs `26.2%` | **`1.34`** vs **`0.92`** | `+0.11%` vs `-0.03%` |
| **`PDH/PDL` Breakout (`Vol >= 2.0x` vs `Low Vol < 1.2x` / `R4<0.35%`)** | `1,410` vs `1,430` | `34.1%` vs `25.0%` | **`1.25`** vs `1.04` | `+0.07%` vs `+0.01%` |
| **`Candle Reversal` (`ATR <= 100%` vs `ATR > 100%` Trend Day)** | `1,618` vs `75` | `31%+` vs `22.4%` | `1.11–1.23` vs **`0.72`** | `+0.06%` vs **`-0.11%`** |

---

## 3. Core Takeaway
* **Breakouts & Pullbacks (Families 1–3)** thrive when intraday ATR is expanding (`ATR 75%–100%+`), volume is confirming (`>= 1.5x–2.0x` or `min_day_vol` pullback exhaustion), and opposite candle wicks are clean (`< 35%–45%`).
* **Reversals (Family 4)** only work when intraday ATR is **not** stretched (`<= 100%`) and must be suppressed on high-velocity trend days.
