"""The B2 alerts contract: GET /api/v1/alerts, a cursor poll over the audit log for Android's background
notifications (no socket). Reads what `_record`/`AuditLog.write` already wrote; emits one alert per
record that maps to one of the six kinds (crew.settings.BOT_ALERTS) and that the asking bot's resolved
notification prefs allow.

All six kinds now carry a bot id in their own audit record: `approval_needed` (approval_requested),
`task_done` / `task_failed` (task_finished, split by status), `message` (room_message_routed,
`answered_by` as the bot), `job_done` (job_ran, `bot` as set when the job was created -- a `chat`-kind
routine still carries no bot, since it is not bot-scoped, and so still never surfaces), and `turn_done`
(chat_turn_finished, written by app.py._chat when an ordinary owner<->bot chat turn completes).
"""

from __future__ import annotations

from .audit import AuditLog

_KINDS = {
    "approval_requested": lambda r: "approval_needed",
    "task_finished": lambda r: "task_done" if r.get("status") == "done" else "task_failed",
    "job_ran": lambda r: "job_done" if r.get("status") == "done" else None,
    "room_message_routed": lambda r: "message",
    "chat_turn_finished": lambda r: "turn_done",
}

_BOT_FIELD = {"approval_requested": "bot", "task_finished": "bot", "job_ran": "bot", "room_message_routed": "answered_by",
             "chat_turn_finished": "bot"}


def _title_body(event: str, kind: str, record: dict) -> tuple[str, str]:
    if event == "approval_requested":
        return "Approval needed", str(record.get("action") or record.get("why_asked") or "")[:200]
    if event == "task_finished":
        return (("Task finished" if kind == "task_done" else "Task failed"),
                str(record.get("title") or record.get("error") or "")[:200])
    if event == "job_ran":
        return "Scheduled job finished", str(record.get("job") or "")[:200]
    if event == "room_message_routed":
        return "New room message", f"Routed to {record.get('answered_by') or 'the chief'}"[:200]
    if event == "chat_turn_finished":
        return "Turn finished", ""      # never the reply text: an alert is a nudge, not a transcript
    return event, ""


def poll(audit: AuditLog, *, since: int, bot: str | None, allowed: dict) -> dict:
    """`allowed`: bot id -> set of kinds that bot's resolved notification prefs allow (the caller already
    resolved each bot's own prefs against the owner default). Returns {"alerts": [...], "next_since": n}."""
    alerts: list[dict] = []
    next_since = since
    for record in audit.records():
        seq = record.get("seq", 0)
        if seq <= since:
            continue
        next_since = max(next_since, seq)
        event = record.get("event")
        if event not in _KINDS:
            continue
        kind = _KINDS[event](record)
        if kind is None:
            continue
        record_bot = record.get(_BOT_FIELD[event]) if _BOT_FIELD[event] else None
        if record_bot is None or (bot is not None and record_bot != bot):
            continue
        if kind not in allowed.get(record_bot, ()):
            continue
        title, body = _title_body(event, kind, record)
        alerts.append({"id": f"a-{seq}", "event": kind, "bot": record_bot, "title": title, "body": body,
                       "at": record.get("ts"), "task_id": record.get("task_id"),
                       "approval_id": record.get("approval_id")})
    return {"alerts": alerts, "next_since": next_since}
