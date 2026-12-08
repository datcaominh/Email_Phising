"""Local case history for manual and automatic email analysis."""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List


PROJECT_ROOT = Path(__file__).resolve().parents[1]
LOG_DIR = PROJECT_ROOT / "logs"
CASE_FILE = LOG_DIR / "cases.json"
MONITOR_LOG = LOG_DIR / "monitor_history.jsonl"
REVIEW_STATUSES = ["Chưa rà soát", "Phishing xác nhận", "Email hợp lệ", "Chưa chắc chắn"]


def _read_json_cases() -> List[Dict[str, Any]]:
    try:
        data = json.loads(CASE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return data if isinstance(data, list) else []


def _legacy_monitor_cases() -> List[Dict[str, Any]]:
    """Expose records written before the unified case center was introduced."""
    if not MONITOR_LOG.exists():
        return []
    cases: List[Dict[str, Any]] = []
    try:
        lines = MONITOR_LOG.read_text(encoding="utf-8").splitlines()[-500:]
    except OSError:
        return []
    for index, line in enumerate(lines):
        try:
            old = json.loads(line)
        except json.JSONDecodeError:
            continue
        details = old.get("case_details") or {}
        timestamp = str(old.get("timestamp", ""))
        fingerprint = "|".join((timestamp, str(old.get("sender", "")), str(old.get("subject", "")), str(old.get("score", ""))))
        cases.append({
            "case_id": old.get("case_id") or f"legacy-{uuid.uuid5(uuid.NAMESPACE_URL, fingerprint or str(index)).hex[:12]}",
            "timestamp": timestamp,
            "origin": "Auto Monitor",
            "sender": old.get("sender", ""),
            "subject": old.get("subject", ""),
            "date": details.get("date", ""),
            "score": old.get("score", 0),
            "model": (details.get("signals") or {}).get("model", ""),
            "source": details.get("source", ""),
            "signals": details.get("signals", {}),
            "urls": details.get("urls", []),
            "attachments": [],
            "notified": bool(old.get("notified", False)),
            "review_status": "Chưa rà soát",
            "analyst_note": "",
        })
    return cases


def load_cases() -> List[Dict[str, Any]]:
    """Load persistent cases and include older Auto Monitor history entries."""
    stored = _read_json_cases()
    seen = {str(case.get("case_id", "")) for case in stored}
    fingerprints = {
        "|".join((str(case.get("timestamp", "")), str(case.get("sender", "")), str(case.get("subject", "")), str(case.get("score", ""))))
        for case in stored
    }
    for case in _legacy_monitor_cases():
        fingerprint = "|".join((str(case.get("timestamp", "")), str(case.get("sender", "")), str(case.get("subject", "")), str(case.get("score", ""))))
        if case["case_id"] not in seen and fingerprint not in fingerprints:
            stored.append(case)
            seen.add(case["case_id"])
            fingerprints.add(fingerprint)
    return sorted(stored, key=lambda case: str(case.get("timestamp", "")), reverse=True)


def _save_cases(cases: List[Dict[str, Any]]) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix="cases_", suffix=".tmp", dir=LOG_DIR)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(cases, stream, ensure_ascii=False, indent=2)
        os.replace(temp_name, CASE_FILE)
    finally:
        if os.path.exists(temp_name):
            os.remove(temp_name)


def save_case(
    email_data: Dict[str, Any],
    ml_result: Dict[str, Any],
    origin: str,
    notified: bool = False,
) -> str:
    """Persist only case metadata and risk evidence; email body is never stored."""
    signals = ml_result.get("signals") or {}
    case = {
        "case_id": uuid.uuid4().hex[:12],
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "origin": origin,
        "sender": str(email_data.get("sender", ""))[:300],
        "subject": str(email_data.get("subject", ""))[:300],
        "date": str(email_data.get("date", ""))[:120],
        "score": float(ml_result.get("score", 0) or 0),
        "model": str(signals.get("model", "")),
        "source": str(ml_result.get("source", "")),
        "signals": signals,
        "urls": [str(url)[:1000] for url in (email_data.get("urls") or [])[:30]],
        "attachments": [str(name)[:300] for name in (email_data.get("attachments") or [])[:30]],
        "notified": bool(notified),
        "review_status": "Chưa rà soát",
        "analyst_note": "",
    }
    cases = _read_json_cases()
    cases.append(case)
    _save_cases(cases[-1000:])
    return case["case_id"]


def update_case_review(case_id: str, status: str, note: str) -> bool:
    if status not in REVIEW_STATUSES:
        raise ValueError("Trạng thái rà soát không hợp lệ.")
    cases = load_cases()
    for case in cases:
        if case.get("case_id") == case_id:
            case["review_status"] = status
            case["analyst_note"] = note.strip()[:2000]
            case["reviewed_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
            _save_cases(cases[:1000])
            return True
    return False


def delete_cases_by_origin(origin: str) -> None:
    """Delete cases from one intake path while keeping other case sources."""
    cases = [case for case in load_cases() if case.get("origin") != origin]
    _save_cases(cases[:1000])
