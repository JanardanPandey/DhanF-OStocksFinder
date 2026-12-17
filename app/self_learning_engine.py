from __future__ import annotations

import argparse
import datetime
import json
import logging
import math
import os
import sys
import time
from pathlib import Path
from typing import Any

# Ensure project root is in sys.path BEFORE any app imports
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import numpy as np
import pandas as pd

from app.database import db
from app.playbook_engine import is_valid_fno_symbol
from app.liquidity_engine import get_htf_liquidity_levels
from app.ai_confluence_engine import (
    score_setup_confluence,
    train_confluence_model,
    reload_confluence_model,
    MODEL_PATH,
)

DATA_DIR = BASE_DIR / "data"
AUDIT_DIR = DATA_DIR / "daily_audits"
REGISTRY_FILE = DATA_DIR / "learning_registry.json"
LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
AUDIT_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOG_DIR / "self_learning.log"

logger = logging.getLogger("self_learning")
logger.setLevel(logging.INFO)
if not logger.handlers:
    fh = logging.FileHandler(LOG_FILE, encoding="utf-8")
    fh.setFormatter(logging.Formatter("[%(asctime)s] %(levelname)s: %(message)s"))
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(logging.Formatter("[%(asctime)s] %(message)s"))
    logger.addHandler(fh)
    logger.addHandler(sh)


def load_learning_registry() -> dict[str, Any]:
    """Load or initialize historical learning registry."""
    if REGISTRY_FILE.exists():
        try:
            with open(REGISTRY_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.warning(f"Failed to read learning registry: {e}. Reinitializing.")
    return {
        "version": "2.0.0",
        "last_updated": None,
        "total_audited_sessions": 0,
        "cumulative_trades": 0,
        "cumulative_winners": 0,
        "cumulative_chops": 0,
        "cumulative_stopped": 0,
        "catalyst_performance": {
            "fresh_camarilla_cross": {"trades": 0, "winners": 0, "win_rate": 0.0},
            "option_wall_defense": {"trades": 0, "winners": 0, "win_rate": 0.0},
            "open_drive": {"trades": 0, "winners": 0, "win_rate": 0.0},
            "htf_aligned": {"trades": 0, "winners": 0, "win_rate": 0.0},
            "futures_oi_confirmed": {"trades": 0, "winners": 0, "win_rate": 0.0},
        },
        "mistake_distribution": {
            "GAP_OR_MOVE_EXHAUSTION": 0,
            "COUNTER_HTF_CHOP": 0,
            "OI_WALL_HEADWIND": 0,
            "VOLUME_DRYUP": 0,
            "DEAD_CAT_BOUNCE": 0,
            "LATE_CHASE_TRAP": 0,
            "MARKET_NOISE": 0,
        },
        "dynamic_weights": {
            "fresh_cam_bonus": 10,
            "opt_wall_bonus": 15,
            "open_drive_bonus": 10,
            "dead_cat_penalty": -25,
            "falling_knife_penalty": -30,
            "gap_exhaustion_penalty": -20,
        },
        "session_history": [],
    }


def save_learning_registry(reg: dict[str, Any]) -> None:
    """Save learning registry atomically."""
    temp_file = REGISTRY_FILE.with_suffix(".tmp")
    with open(temp_file, "w", encoding="utf-8") as f:
        json.dump(reg, f, indent=2)
    temp_file.replace(REGISTRY_FILE)


def audit_daily_session(
    trade_date: datetime.date | str | None = None,
    min_score: int = 65,
) -> dict[str, Any]:
    """
    Perform deep post-mortem analysis of all candidate setups generated on trade_date.
    Tracks exact candle-wise forward trajectory (MFE, MAE, EOD PnL, Win/Loss).
    """
    tz_ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
    if trade_date is None:
        target_date = datetime.datetime.now(tz_ist).date()
    elif isinstance(trade_date, str):
        target_date = datetime.date.fromisoformat(trade_date)
    else:
        target_date = trade_date

    date_str = target_date.isoformat()
    logger.info(f"🔍 Starting Post-Mortem Session Audit for Date: {date_str} (Min Score: {min_score})")

    start_dt = datetime.datetime(target_date.year, target_date.month, target_date.day, 9, 15, tzinfo=tz_ist)
    end_dt = datetime.datetime(target_date.year, target_date.month, target_date.day, 15, 30, tzinfo=tz_ist)
    start_epoch = int(start_dt.timestamp())
    end_epoch = int(end_dt.timestamp())

    with db.connect() as conn:
        candles = conn.execute(
            """
            SELECT symbol, ts, open, high, low, close, volume 
            FROM candles 
            WHERE timeframe = '5m' AND ts >= ? AND ts <= ?
            ORDER BY symbol, ts ASC
            """,
            (start_epoch, end_epoch),
        ).fetchall()

    if not candles:
        logger.warning(f"No 5m candle data found for date {date_str} in database.")
        return {
            "trade_date": date_str,
            "total_candidates": 0,
            "audited_trades": [],
            "summary": {"total": 0, "winners": 0, "chops": 0, "stopped": 0, "win_rate": 0.0},
        }

    df_day = pd.DataFrame([dict(r) for r in candles])
    sym_dfs = {s: g.sort_values("ts").reset_index(drop=True) for s, g in df_day.groupby("symbol") if is_valid_fno_symbol(s)}

    # Market breadth calculation
    mb = {"abv_vwap_pct": 50.0, "green_open_pct": 50.0}
    try:
        first_bars = df_day.groupby("symbol").first()
        if len(first_bars) > 10:
            green_pct = (first_bars["close"] >= first_bars["open"]).mean() * 100
            mb["green_open_pct"] = round(green_pct, 1)
    except Exception:
        pass

    audited_trades: list[dict[str, Any]] = []

    for sym, sym_df in sym_dfs.items():
        if len(sym_df) < 15:
            continue

        # Calculate Intraday VWAP
        cum_vol = sym_df["volume"].cumsum()
        cum_vol_px = (sym_df["volume"] * (sym_df["high"] + sym_df["low"] + sym_df["close"]) / 3.0).cumsum()
        sym_df["vwap"] = (cum_vol_px / cum_vol.replace(0, 1.0)).round(2)

        levels = get_htf_liquidity_levels(sym, target_date)
        if not levels:
            continue

        # Evaluate morning candidate entries (09:20 to 11:30, bars 1 to 26)
        max_scan_bars = min(27, len(sym_df) - 5)
        for b_idx in range(1, max_scan_bars):
            bar = sym_df.iloc[b_idx]
            entry_px = float(bar["close"])
            bar_ts = int(bar["ts"])
            bar_time = datetime.datetime.fromtimestamp(bar_ts, tz=tz_ist).strftime("%H:%M")

            # Determine potential directions
            directions = []
            if float(bar["close"]) > float(bar["open"]):
                directions.append("LONG")
            if float(bar["close"]) < float(bar["open"]):
                directions.append("SHORT")
            if b_idx == 1 and not directions:
                directions = ["LONG", "SHORT"]

            for direction in directions:
                ai_res = score_setup_confluence(sym_df, b_idx, levels, direction)
                score = ai_res["confluence_score"]

                if score < min_score:
                    continue

                # Forward Trajectory from bar_idx + 1 to 15:30
                post_df = sym_df.iloc[b_idx + 1 :].reset_index(drop=True)
                if len(post_df) < 3:
                    continue

                eod_px = float(post_df.iloc[-1]["close"])

                if direction == "LONG":
                    mfe_px = float(post_df["high"].max())
                    mfe_pct = round((mfe_px - entry_px) / entry_px * 100, 2)
                    mae_px = float(post_df["low"].min())
                    mae_pct = round((entry_px - mae_px) / entry_px * 100, 2)
                    eod_pnl_pct = round((eod_px - entry_px) / entry_px * 100, 2)
                    # Check if stop loss was hit before reaching target
                    sl_level = entry_px * 0.992  # 0.8% SL
                    tp_level = entry_px * 1.012  # 1.2% TP
                    stopped_first = False
                    for _, p_row in post_df.iterrows():
                        if float(p_row["low"]) <= sl_level:
                            stopped_first = True
                            break
                        if float(p_row["high"]) >= tp_level:
                            break
                else:  # SHORT
                    mfe_px = float(post_df["low"].min())
                    mfe_pct = round((entry_px - mfe_px) / entry_px * 100, 2)
                    mae_px = float(post_df["high"].max())
                    mae_pct = round((mae_px - entry_px) / entry_px * 100, 2)
                    eod_pnl_pct = round((entry_px - eod_px) / entry_px * 100, 2)
                    sl_level = entry_px * 1.008
                    tp_level = entry_px * 0.988
                    stopped_first = False
                    for _, p_row in post_df.iterrows():
                        if float(p_row["high"]) >= sl_level:
                            stopped_first = True
                            break
                        if float(p_row["low"]) <= tp_level:
                            break

                # Outcome Classification
                if mfe_pct >= 2.5 and eod_pnl_pct >= 1.2 and not stopped_first:
                    outcome = "RUNNER_JACKPOT"
                    is_win = True
                elif mfe_pct >= 1.4 and (mfe_pct / max(0.1, mae_pct)) >= 2.0 and eod_pnl_pct >= 0.4 and not stopped_first:
                    outcome = "WINNER"
                    is_win = True
                elif stopped_first or (mae_pct >= 0.8 and mfe_pct < 1.0):
                    outcome = "STOPPED_OUT"
                    is_win = False
                else:
                    outcome = "CHOP"
                    is_win = False

                # Catalyst attribution
                drivers = ai_res.get("key_drivers", [])
                has_fresh_cam = any("Camarilla" in d or "R4" in d or "S4" in d for d in drivers)
                has_opt_wall = any("Option Wall" in d or "Defense" in d for d in drivers)
                has_open_drive = any("Open-Drive" in d for d in drivers)
                has_htf = any("Day-2" in d or "Air Pocket" in d for d in drivers)
                has_oi_conf = any("Buildup" in d or "Covering" in d for d in drivers)

                trade_record = {
                    "symbol": sym,
                    "trade_date": date_str,
                    "time": bar_time,
                    "bar_idx": b_idx,
                    "direction": direction,
                    "entry_px": entry_px,
                    "eod_px": eod_px,
                    "ai_score": score,
                    "ai_grade": ai_res.get("grade", "B"),
                    "mfe_pct": mfe_pct,
                    "mae_pct": mae_pct,
                    "eod_pnl_pct": eod_pnl_pct,
                    "outcome": outcome,
                    "is_winner": is_win,
                    "catalysts": {
                        "fresh_camarilla_cross": has_fresh_cam,
                        "option_wall_defense": has_opt_wall,
                        "open_drive": has_open_drive,
                        "htf_aligned": has_htf,
                        "futures_oi_confirmed": has_oi_conf,
                    },
                    "key_drivers": drivers,
                }
                audited_trades.append(trade_record)

    # De-duplicate: Keep highest scoring setup per symbol & direction
    best_trades: dict[str, dict[str, Any]] = {}
    for t in audited_trades:
        key = f"{t['symbol']}_{t['direction']}"
        if key not in best_trades or t["ai_score"] > best_trades[key]["ai_score"]:
            best_trades[key] = t

    final_trades = sorted(best_trades.values(), key=lambda x: -x["ai_score"])

    # Summary Statistics
    total = len(final_trades)
    winners = sum(1 for t in final_trades if t["is_winner"])
    jackpots = sum(1 for t in final_trades if t["outcome"] == "RUNNER_JACKPOT")
    chops = sum(1 for t in final_trades if t["outcome"] == "CHOP")
    stopped = sum(1 for t in final_trades if t["outcome"] == "STOPPED_OUT")
    win_rate = round((winners / max(1, total)) * 100, 2)
    avg_mfe = round(np.mean([t["mfe_pct"] for t in final_trades]) if final_trades else 0.0, 2)
    avg_mae = round(np.mean([t["mae_pct"] for t in final_trades]) if final_trades else 0.0, 2)
    avg_pnl = round(np.mean([t["eod_pnl_pct"] for t in final_trades]) if final_trades else 0.0, 2)

    logger.info(
        f"📊 Post-Mortem Audit Complete for {date_str}: Total={total} | "
        f"Winners={winners} ({win_rate}%) [Jackpots={jackpots}] | "
        f"Chops={chops} | Stopped={stopped} | Avg PnL={avg_pnl:+.2f}%"
    )

    return {
        "trade_date": date_str,
        "total_candidates": total,
        "summary": {
            "total": total,
            "winners": winners,
            "jackpots": jackpots,
            "chops": chops,
            "stopped": stopped,
            "win_rate": win_rate,
            "avg_mfe_pct": avg_mfe,
            "avg_mae_pct": avg_mae,
            "avg_eod_pnl_pct": avg_pnl,
        },
        "audited_trades": final_trades,
    }


def diagnose_mistakes(audited_trades: list[dict[str, Any]]) -> dict[str, Any]:
    """
    Examine stopped-out and chop trades to extract root-cause failure mechanisms.
    Teaches the engine what traps to avoid next time.
    """
    mistakes: list[dict[str, Any]] = []
    failure_counts = {
        "GAP_OR_MOVE_EXHAUSTION": 0,
        "COUNTER_HTF_CHOP": 0,
        "OI_WALL_HEADWIND": 0,
        "VOLUME_DRYUP": 0,
        "DEAD_CAT_BOUNCE": 0,
        "LATE_CHASE_TRAP": 0,
        "MARKET_NOISE": 0,
    }

    for t in audited_trades:
        if t["is_winner"]:
            continue

        drivers = t.get("key_drivers", [])
        mfe = t["mfe_pct"]
        mae = t["mae_pct"]

        # Failure mode classification
        reasons = []
        if any("Dead-Cat" in d for d in drivers):
            reasons.append("DEAD_CAT_BOUNCE")
            failure_counts["DEAD_CAT_BOUNCE"] += 1
        elif any("Capped by Max" in d for d in drivers):
            reasons.append("OI_WALL_HEADWIND")
            failure_counts["OI_WALL_HEADWIND"] += 1
        elif any("Falling Knife" in d for d in drivers) or (t["direction"] == "LONG" and t["eod_pnl_pct"] < -1.0):
            reasons.append("COUNTER_HTF_CHOP")
            failure_counts["COUNTER_HTF_CHOP"] += 1
        elif t["bar_idx"] >= 15:
            reasons.append("LATE_CHASE_TRAP")
            failure_counts["LATE_CHASE_TRAP"] += 1
        elif mae >= 0.8 and mfe < 0.5:
            reasons.append("GAP_OR_MOVE_EXHAUSTION")
            failure_counts["GAP_OR_MOVE_EXHAUSTION"] += 1
        else:
            reasons.append("MARKET_NOISE")
            failure_counts["MARKET_NOISE"] += 1

        mistakes.append({
            "symbol": t["symbol"],
            "direction": t["direction"],
            "time": t["time"],
            "ai_score": t["ai_score"],
            "mae_pct": mae,
            "eod_pnl_pct": t["eod_pnl_pct"],
            "reasons": reasons,
            "drivers": drivers,
        })

    logger.info(f"🔎 Loss Diagnosis Complete: {len(mistakes)} mistakes categorized across failure modes.")
    return {
        "total_mistakes": len(mistakes),
        "failure_breakdown": failure_counts,
        "detailed_mistakes": mistakes,
    }


def recalibrate_scoring_matrix(
    audited_trades: list[dict[str, Any]],
    diagnosis: dict[str, Any],
    reg: dict[str, Any],
) -> dict[str, Any]:
    """
    Recalibrate scoring number system based on empirical performance.
    Boosts high-alpha catalysts and penalizes frequent loss drivers.
    """
    logger.info("⚙️ Recalibrating Confluence Scoring Number System...")

    # Update catalyst metrics
    cat_perf = reg["catalyst_performance"]
    for t in audited_trades:
        cats = t.get("catalysts", {})
        is_win = t["is_winner"]
        for cat_name, is_present in cats.items():
            if is_present and cat_name in cat_perf:
                cat_perf[cat_name]["trades"] += 1
                if is_win:
                    cat_perf[cat_name]["winners"] += 1
                tr = cat_perf[cat_name]["trades"]
                wi = cat_perf[cat_name]["winners"]
                cat_perf[cat_name]["win_rate"] = round((wi / tr) * 100, 2)

    # Update mistake distribution
    for k, v in diagnosis["failure_breakdown"].items():
        if k in reg["mistake_distribution"]:
            reg["mistake_distribution"][k] += v

    # Dynamic Weight Adjustments
    dw = reg["dynamic_weights"]

    # 1. Fresh Camarilla Crossover adjustment
    cam_wr = cat_perf["fresh_camarilla_cross"]["win_rate"]
    if cat_perf["fresh_camarilla_cross"]["trades"] >= 5:
        if cam_wr >= 65.0:
            dw["fresh_cam_bonus"] = min(15, dw["fresh_cam_bonus"] + 1)
        elif cam_wr < 45.0:
            dw["fresh_cam_bonus"] = max(5, dw["fresh_cam_bonus"] - 1)

    # 2. Option Wall Defense adjustment
    ow_wr = cat_perf["option_wall_defense"]["win_rate"]
    if cat_perf["option_wall_defense"]["trades"] >= 5:
        if ow_wr >= 65.0:
            dw["opt_wall_bonus"] = min(18, dw["opt_wall_bonus"] + 1)
        elif ow_wr < 45.0:
            dw["opt_wall_bonus"] = max(8, dw["opt_wall_bonus"] - 1)

    # 3. Penalties for high-loss failure modes
    total_m = max(1, sum(reg["mistake_distribution"].values()))
    if (reg["mistake_distribution"]["DEAD_CAT_BOUNCE"] / total_m) >= 0.15:
        dw["dead_cat_penalty"] = max(-35, dw["dead_cat_penalty"] - 2)
    if (reg["mistake_distribution"]["COUNTER_HTF_CHOP"] / total_m) >= 0.20:
        dw["falling_knife_penalty"] = max(-35, dw["falling_knife_penalty"] - 2)

    logger.info(f"Updated Dynamic Scoring Weights: {dw}")
    return reg


def run_incremental_retrain(db_path: str | None = None) -> dict[str, Any]:
    """
    Trigger full model retraining including today's updated session data.
    Hot-reloads the newly trained bundle into active memory and live server.
    """
    logger.info("🧠 Executing Autonomous Machine Learning Retraining on Historical Corpus...")
    start_t = time.time()
    bundle = train_confluence_model(db_path=db_path)
    elapsed = round(time.time() - start_t, 2)
    logger.info(f"✅ Retraining Completed in {elapsed}s! Holdout Metrics: {bundle.get('metrics')}")

    # Hot reload model in active process memory
    reload_confluence_model()

    # Attempt to ping running Uvicorn server to reload model bundle in live server memory
    try:
        import urllib.request
        req = urllib.request.Request("http://127.0.0.1:8000/api/ai/reload-model", method="POST")
        with urllib.request.urlopen(req, timeout=3) as resp:
            data = json.loads(resp.read().decode())
            logger.info(f"📡 Notified live Uvicorn server: Model hot-reloaded successfully! ({data})")
    except Exception as e:
        logger.info(f"Live server reload notice (Uvicorn might be local/standalone): {e}")

    return {
        "status": "success",
        "duration_sec": elapsed,
        "trained_at": bundle.get("trained_at"),
        "metrics": bundle.get("metrics"),
        "top_features": bundle.get("top_features"),
    }


def run_daily_pipeline(
    trade_date: str | None = None,
    auto_retrain: bool = True,
    min_score: int = 65,
) -> dict[str, Any]:
    """
    Full End-Of-Day Self-Learning & Auto-Upgrade Orchestration Pipeline.
    """
    from app.market_calendar import is_trading_day
    from app.error_logger import log_app_error

    if trade_date is None and not is_trading_day():
        logger.info("Market closed today (Weekend / NSE Holiday) — skipping EOD self-learning.")
        return {"skipped": True, "reason": "weekend_or_nse_holiday"}

    logger.info("=" * 80)
    logger.info("🚀 DAILY EOD PROP-DESK SELF-LEARNING & AUTO-UPGRADE PIPELINE LAUNCHED")
    logger.info("=" * 80)

    # 1. Audit Session
    audit_res = audit_daily_session(trade_date=trade_date, min_score=min_score)
    actual_date = audit_res["trade_date"]

    # 2. Diagnose Mistakes
    diagnosis = diagnose_mistakes(audit_res["audited_trades"])

    # 3. Recalibrate Number System & Registry
    reg = load_learning_registry()
    reg["total_audited_sessions"] += 1
    reg["cumulative_trades"] += audit_res["summary"]["total"]
    reg["cumulative_winners"] += audit_res["summary"]["winners"]
    reg["cumulative_chops"] += audit_res["summary"]["chops"]
    reg["cumulative_stopped"] += audit_res["summary"]["stopped"]
    reg["last_updated"] = datetime.datetime.now().isoformat()

    recalibrated_reg = recalibrate_scoring_matrix(audit_res["audited_trades"], diagnosis, reg)

    # Append session summary
    session_entry = {
        "trade_date": actual_date,
        "summary": audit_res["summary"],
        "failure_breakdown": diagnosis["failure_breakdown"],
    }
    recalibrated_reg["session_history"].append(session_entry)
    save_learning_registry(recalibrated_reg)

    # 4. Save Daily Audit Report
    audit_file = AUDIT_DIR / f"audit_{actual_date.replace('-', '')}.json"
    full_report = {
        "trade_date": actual_date,
        "generated_at": datetime.datetime.now().isoformat(),
        "summary": audit_res["summary"],
        "failure_diagnosis": diagnosis,
        "recalibrated_weights": recalibrated_reg["dynamic_weights"],
        "audited_trades": audit_res["audited_trades"],
    }
    with open(audit_file, "w", encoding="utf-8") as f:
        json.dump(full_report, f, indent=2)
    logger.info(f"💾 Full Daily Audit Report written to: {audit_file}")

    # 5. Autonomous Incremental Retraining + Multi-Window Walk-Forward Pattern Update
    retrain_res = {}
    if auto_retrain:
        try:
            retrain_res = run_incremental_retrain()
        except Exception as e:
            logger.error(f"Error during incremental retrain: {e}", exc_info=True)
            retrain_res = {"status": "failed", "error": str(e)}
        try:
            from app.walk_forward_learning_engine import run_multi_window_walk_forward
            wf_res = run_multi_window_walk_forward(lookback_days=500, warmup_days=90, retrain_freq=10)
            logger.info(f"📈 Walk-Forward Pattern Memory Updated: Accuracy={wf_res.get('overall_accuracy_pct')}% | Best Window={wf_res.get('best_lookback_window')}D")
        except Exception as wf_err:
            logger.warning(f"Walk-forward EOD update note: {wf_err}")

    logger.info("=" * 80)
    logger.info("🏆 DAILY SELF-LEARNING & CONTINUOUS UPGRADE COMPLETED SUCCESSFULLY")
    logger.info("=" * 80)

    return {
        "trade_date": actual_date,
        "audit_summary": audit_res["summary"],
        "diagnosis": diagnosis["failure_breakdown"],
        "updated_weights": recalibrated_reg["dynamic_weights"],
        "retraining": retrain_res,
        "report_file": str(audit_file),
    }


def main():
    parser = argparse.ArgumentParser(description="Prop-Desk Daily EOD Self-Learning Engine")
    parser.add_argument("--date", type=str, default=None, help="Target trade date (YYYY-MM-DD)")
    parser.add_argument("--min-score", type=int, default=65, help="Minimum confluence score to audit")
    parser.add_argument("--no-retrain", action="store_true", help="Skip model retraining step")
    parser.add_argument("--audit-only", action="store_true", help="Only run audit & diagnosis")
    parser.add_argument("--retrain-only", action="store_true", help="Only run model retraining")

    args = parser.parse_args()

    if args.retrain_only:
        run_incremental_retrain()
    elif args.audit_only:
        audit_res = audit_daily_session(trade_date=args.date, min_score=args.min_score)
        diagnosis = diagnose_mistakes(audit_res["audited_trades"])
        print(json.dumps({"summary": audit_res["summary"], "diagnosis": diagnosis["failure_breakdown"]}, indent=2))
    else:
        run_daily_pipeline(trade_date=args.date, auto_retrain=not args.no_retrain, min_score=args.min_score)


if __name__ == "__main__":
    main()
