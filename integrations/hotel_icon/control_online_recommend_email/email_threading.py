from __future__ import annotations

import datetime as dt
import json
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path
from typing import Any, Dict
from zoneinfo import ZoneInfo


HK_TZ = ZoneInfo("Asia/Hong_Kong")


def current_hk_date_key(now: dt.datetime | None = None) -> str:
    if now is None:
        local_now = dt.datetime.now(HK_TZ)
    elif now.tzinfo is None:
        local_now = now.replace(tzinfo=HK_TZ)
    else:
        local_now = now.astimezone(HK_TZ)
    return local_now.strftime("%Y-%m-%d")


def load_thread_state(path: str | Path) -> Dict[str, Any]:
    state_path = Path(path)
    if not state_path.exists():
        return {}
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_thread_state(path: str | Path, state: Dict[str, Any]) -> None:
    state_path = Path(path)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def thread_info_for_date(
    state: Dict[str, Any],
    thread_kind: str,
    date_key: str,
) -> Dict[str, Any]:
    threads = state.get("threads", {})
    if not isinstance(threads, dict):
        return {}
    kind_threads = threads.get(thread_kind, {})
    if not isinstance(kind_threads, dict):
        return {}
    info = kind_threads.get(date_key, {})
    return info if isinstance(info, dict) else {}


def subject_for_date(subject: str, date_key: str) -> str:
    suffix = f" - {date_key}"
    return subject if subject.endswith(suffix) else f"{subject}{suffix}"


def apply_daily_thread_headers(
    msg: EmailMessage,
    subject: str,
    thread_info: Dict[str, Any] | None,
    date_key: str,
) -> None:
    info = thread_info or {}
    root_message_id = info.get("root_message_id")
    last_message_id = info.get("last_message_id")
    dated_subject = subject_for_date(subject, date_key)

    if "Subject" in msg:
        del msg["Subject"]
    msg["Subject"] = dated_subject

    if "Message-ID" in msg:
        del msg["Message-ID"]
    msg["Message-ID"] = make_msgid()

    reply_to_id = last_message_id or root_message_id
    if reply_to_id:
        msg["In-Reply-To"] = str(reply_to_id)

    reference_ids = []
    for message_id in (root_message_id, last_message_id):
        if message_id and message_id not in reference_ids:
            reference_ids.append(str(message_id))
    if reference_ids:
        msg["References"] = " ".join(reference_ids)


def record_sent_message(
    state: Dict[str, Any],
    thread_kind: str,
    date_key: str,
    msg: EmailMessage,
    keep_days: int = 45,
) -> Dict[str, Any]:
    message_id = msg.get("Message-ID")
    if not message_id:
        return state

    state["version"] = 2
    threads = state.setdefault("threads", {})
    if not isinstance(threads, dict):
        threads = {}
        state["threads"] = threads

    kind_threads = threads.setdefault(thread_kind, {})
    if not isinstance(kind_threads, dict):
        kind_threads = {}
        threads[thread_kind] = kind_threads

    previous = kind_threads.get(date_key, {})
    if not isinstance(previous, dict):
        previous = {}

    kind_threads[date_key] = {
        "date_hkt": date_key,
        "root_message_id": previous.get("root_message_id") or message_id,
        "last_message_id": message_id,
        "subject": msg.get("Subject"),
        "last_sent_time_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    _prune_old_threads(kind_threads, keep_days=keep_days)
    return state


def _prune_old_threads(kind_threads: Dict[str, Any], keep_days: int) -> None:
    if keep_days <= 0:
        return
    cutoff = dt.datetime.now(HK_TZ).date() - dt.timedelta(days=keep_days)
    for key in list(kind_threads.keys()):
        try:
            key_date = dt.datetime.strptime(key, "%Y-%m-%d").date()
        except ValueError:
            continue
        if key_date < cutoff:
            kind_threads.pop(key, None)
