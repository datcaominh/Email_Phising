"""Email Fetcher: ket noi Gmail IMAP, doc email moi va phan tich phishing.

Ket hop ML Engine + Telegram Notifier de tu dong canh bao.
"""

from __future__ import annotations

import email
import imaplib
import json
import os
import sys
import tempfile
from datetime import datetime
from email.header import decode_header
from pathlib import Path
from typing import Any, Dict, List, Optional

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if sys.stderr.encoding and sys.stderr.encoding.lower() != "utf-8":
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from dotenv import load_dotenv

from app.ml_engine import predict_phishing
from app.orchestrator import extract_text_body, extract_urls
from app.telegram_notifier import send_alert


load_dotenv()

IMAP_SERVER = "imap.gmail.com"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
LOG_DIR = PROJECT_ROOT / "logs"
SEEN_IDS_FILE = LOG_DIR / "seen_email_ids.txt"
UID_CURSOR_FILE = LOG_DIR / "imap_uid_cursor.json"


def _load_seen_ids() -> set[str]:
    if not SEEN_IDS_FILE.exists():
        return set()
    with SEEN_IDS_FILE.open("r", encoding="utf-8") as f:
        return {line.strip() for line in f if line.strip()}


def _save_seen_ids(ids: set[str]) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with SEEN_IDS_FILE.open("w", encoding="utf-8", errors="replace") as f:
        for id_ in sorted(ids):
            f.write(id_ + "\n")


def _response_number(mail: imaplib.IMAP4, name: str) -> Optional[int]:
    try:
        _, values = mail.response(name)
        if values and values[0]:
            return int(values[0])
    except (imaplib.IMAP4.error, TypeError, ValueError):
        pass
    return None


def _load_uid_cursor() -> Optional[Dict[str, int]]:
    try:
        data = json.loads(UID_CURSOR_FILE.read_text(encoding="utf-8"))
        return {
            "uidvalidity": int(data["uidvalidity"]),
            "last_uid": int(data["last_uid"]),
        }
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _save_uid_cursor(uidvalidity: int, last_uid: int) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {"uidvalidity": uidvalidity, "last_uid": last_uid}, indent=2
    )
    fd, temp_name = tempfile.mkstemp(
        prefix="imap_uid_cursor_", suffix=".tmp", dir=LOG_DIR
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(temp_name, UID_CURSOR_FILE)
    finally:
        if os.path.exists(temp_name):
            os.remove(temp_name)


def _uid_search(mail: imaplib.IMAP4, criterion: str) -> List[bytes]:
    status, data = mail.uid("SEARCH", None, criterion)
    if status != "OK" or not data or not data[0]:
        return []
    return data[0].split()


def _decode_subject(subject: str) -> str:
    if not subject:
        return ""
    decoded_parts = decode_header(subject)
    result = []
    for part, charset in decoded_parts:
        if isinstance(part, bytes):
            result.append(part.decode(charset or "utf-8", errors="replace"))
        else:
            result.append(part)
    return "".join(result)


def _parse_email_message(msg: email.message.Message) -> Dict[str, Any]:
    sender = msg.get("From", "")
    subject = _decode_subject(msg.get("Subject", ""))
    date = msg.get("Date", "")
    message_id = msg.get("Message-ID", "")

    body = extract_text_body(msg)
    urls = extract_urls(body)
    attachments = [
        part.get_filename() or "(tệp đính kèm không có tên)"
        for part in msg.walk()
        if part.get_content_disposition() == "attachment" or part.get_filename()
    ]

    return {
        "message_id": message_id,
        "sender": sender,
        "subject": subject,
        "date": date,
        "body": body,
        "urls": urls,
        "attachments": attachments,
    }


def fetch_and_analyze(
    gmail_address: Optional[str] = None,
    app_password: Optional[str] = None,
    max_emails: int = 10,
    min_risk_score: float = 60.0,
) -> List[Dict[str, Any]]:
    gmail_address = gmail_address or os.getenv("GMAIL_ADDRESS", "")
    app_password = (app_password or os.getenv("GMAIL_APP_PASSWORD", "")).replace(" ", "")

    if not gmail_address or not app_password:
        print("[Fetcher] THIEU GMAIL_ADDRESS hoac GMAIL_APP_PASSWORD trong .env")
        return []

    seen_ids = _load_seen_ids()
    results: List[Dict[str, Any]] = []
    mail: Optional[imaplib.IMAP4_SSL] = None

    try:
        print(f"[Fetcher] Dang ket noi {IMAP_SERVER}...")
        mail = imaplib.IMAP4_SSL(IMAP_SERVER)
        mail.login(gmail_address, app_password)
        mail.select("INBOX")

        uidvalidity = _response_number(mail, "UIDVALIDITY")
        if uidvalidity is None:
            raise RuntimeError("IMAP khong tra ve UIDVALIDITY cho INBOX.")

        all_uids = _uid_search(mail, "ALL")
        current_max_uid = max((int(uid) for uid in all_uids), default=0)
        cursor = _load_uid_cursor()

        # Lần đầu chạy: lấy mốc hiện tại để không quét lại thư cũ/chưa đọc.
        # Nếu UIDVALIDITY đổi, Gmail đã tạo không gian UID mới nên đặt lại mốc.
        if cursor is None or cursor["uidvalidity"] != uidvalidity:
            _save_uid_cursor(uidvalidity, current_max_uid)
            reason = "lan dau khoi tao" if cursor is None else "UIDVALIDITY thay doi"
            print(
                f"[Fetcher] Da dat moc UID {current_max_uid} ({reason}); "
                "se chi xu ly email den sau moc nay."
            )
            return []

        last_uid = cursor["last_uid"]
        if current_max_uid <= last_uid:
            print("[Fetcher] Khong co email moi sau moc UID.")
            return []

        id_list = [
            uid for uid in _uid_search(mail, f"UID {last_uid + 1}:{current_max_uid}")
            if int(uid) > last_uid
        ]
        if not id_list:
            print("[Fetcher] Khong co email moi sau moc UID.")
            return []

        print(f"[Fetcher] Tim thay {len(id_list)} email moi sau moc UID {last_uid}.")

        # Xử lý UID cũ trước; nếu còn thư chờ, lần quét kế tiếp sẽ tiếp tục từ đó.
        for raw_id in id_list[:max_emails]:
            uid = int(raw_id)
            status, msg_data = mail.uid("FETCH", raw_id, "(BODY.PEEK[])")
            if status != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                print(f"[Fetcher] Khong doc duoc email UID {uid}; se thu lai o lan quet sau.")
                break
            raw_email = msg_data[0][1]

            msg = email.message_from_bytes(raw_email)
            email_data = _parse_email_message(msg)

            mid = email_data.get("message_id", "") or f"{uidvalidity}:{uid}"
            if mid in seen_ids:
                last_uid = uid
                _save_uid_cursor(uidvalidity, last_uid)
                continue

            ml_result = predict_phishing(email_data)
            score = float(ml_result.get("score", 0))

            try:
                print(f"[Fetcher] {email_data['subject'][:50]}... -> Diem: {score}%")
            except Exception:
                print(f"[Fetcher] (encoding issue) -> Diem: {score}%")

            result = {
                "email_data": email_data,
                "ml_result": ml_result,
            }

            if score >= min_risk_score:
                print(f"[Fetcher] GUI CANH BAO VE TELEGRAM (diem {score}%)")
                try:
                    send_alert(email_data, ml_result)
                    result["notified"] = True
                except Exception as notify_error:
                    print(f"[Fetcher] Gui Telegram that bai: {notify_error}")
                    result["notified"] = False
                    result["notification_error"] = str(notify_error)
            else:
                result["notified"] = False

            results.append(result)
            seen_ids.add(mid)
            last_uid = uid
            _save_uid_cursor(uidvalidity, last_uid)
            _save_seen_ids(seen_ids)

        print(f"[Fetcher] Hoan tat. {len(results)} email duoc phan tich.")

    except imaplib.IMAP4.error as e:
        print(f"[Fetcher] Loi IMAP: {e}")
    except Exception as e:
        print(f"[Fetcher] Loi: {e}")
    finally:
        if mail is not None:
            try:
                mail.logout()
            except Exception:
                pass

    return results
