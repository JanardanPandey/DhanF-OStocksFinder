"""Centralized structured error logger for daily evening review."""
from __future__ import annotations

import datetime
import json
import threading
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional

TZ_IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
ERROR_JSONL_PATH = LOG_DIR / "app_errors.jsonl"
ERROR_TEXT_PATH = LOG_DIR / "app_errors.log"

_write_lock = threading.Lock()


def log_app_error(
    component: str,
    purpose: str,
    exc: BaseException | str,
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    """Append a structured error entry to logs/app_errors.jsonl and logs/app_errors.log."""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        now = datetime.datetime.now(TZ_IST)
        date_str = now.date().isoformat()
        ts_str = now.strftime("%Y-%m-%d %H:%M:%S IST")

        if isinstance(exc, BaseException):
            err_type = type(exc).__name__
            err_msg = str(exc) or repr(exc)
            tb_lines = traceback.format_exception(type(exc), exc, exc.__traceback__)
            tb_tail = "".join(tb_lines[-4:]).strip()
        else:
            err_type = "Error"
            err_msg = str(exc)
            tb_tail = ""

        record: Dict[str, Any] = {
            "date": date_str,
            "timestamp_ist": ts_str,
            "component": component,
            "purpose": purpose,
            "error_type": err_type,
            "message": err_msg[:500],
            "traceback_tail": tb_tail[-800:],
        }
        if extra:
            record["extra"] = extra

        text_line = f"[{ts_str}] [{component}] ({purpose}) {err_type}: {err_msg[:300]}\n"
        if tb_tail:
            text_line += f"  Traceback: {tb_tail.splitlines()[-1]}\n"

        with _write_lock:
            with ERROR_JSONL_PATH.open("a", encoding="utf-8") as fj:
                fj.write(json.dumps(record, ensure_ascii=False) + "\n")
            with ERROR_TEXT_PATH.open("a", encoding="utf-8") as ft:
                ft.write(text_line)
    except Exception:
        pass


def read_errors_for_date(date_str: Optional[str] = None) -> List[Dict[str, Any]]:
    """Return all logged errors for the given YYYY-MM-DD date (defaults to today IST)."""
    if not date_str:
        date_str = datetime.datetime.now(TZ_IST).date().isoformat()
    if not ERROR_JSONL_PATH.exists():
        return []
    out: List[Dict[str, Any]] = []
    try:
        with ERROR_JSONL_PATH.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                    if rec.get("date") == date_str:
                        out.append(rec)
                except Exception:
                    continue
    except Exception:
        pass
    return out
