"""The approval queue: "ask first" for anything that is not pre-approved.

One queue, any door. A pending request is a record on disk naming the EXACT
action. The owner decides through whichever surface is at hand — the CLI
(`tolkienai approvals / approve <id> / deny <id>`), the web page, or the ✅/❌
buttons on Telegram; they all call `decide()` on this same queue.

Rules (fail closed):
* No decision before the deadline = no. The deadline is at most 10 minutes.
* One yes is for one action, once. An approval is consumed by the tool call
  that is waiting for it and can never run anything twice or anything else.
* If the turn that asked is gone (crash, restart, Ctrl-C), the request is
  abandoned: approving it later runs nothing.
* Every request and every decision is written to the audit log first.

Slice B adds one kind of request with no waiting turn behind it: a build
merge. It is filed `detached` — it outlives the process that asked, and the
merge is carried out by whoever calls `consume()` after the owner's yes. The
deadline, the one-yes-one-action rule and the audit trail are the same.
"""

from __future__ import annotations

import os
import secrets as _random
import time
from pathlib import Path
from typing import Callable

from . import hostos, paths
from .audit import AuditLog
from .storage import locked, read_json, write_json

MAX_TIMEOUT_S = 600
PENDING, APPROVED, DENIED, EXPIRED = "pending", "approved", "denied", "expired"
ABANDONED, RUNNING, DONE = "abandoned", "running", "done"
_KEEP_DECIDED = 500


class ApprovalError(Exception):
    pass


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(epoch))


def _process_start(pid: int) -> str | None:
    """A process's start tick — tells a live requester from a recycled pid."""
    return hostos.process_start(pid)


class ApprovalQueue:
    def __init__(self, path: Path | None = None, audit: AuditLog | None = None,
                 clock: Callable[[], float] = time.time):
        self.path = Path(path) if path else paths.approvals_file()
        self.audit = audit or AuditLog()
        self._clock = clock

    # -- storage ---------------------------------------------------------
    def _load(self) -> dict:
        data = read_json(self.path, None)
        if data is None:
            data = {"version": 1, "note": "TolkienAI approval queue. Decide with: tolkienai approve|deny <id>",
                    "requests": []}
        return data

    def _save(self, data: dict) -> None:
        closed = [r for r in data["requests"] if r["status"] not in (PENDING, APPROVED, RUNNING)]
        if len(closed) > _KEEP_DECIDED:  # the audit log keeps the full history
            drop = {r["id"] for r in closed[:-_KEEP_DECIDED]}
            data["requests"] = [r for r in data["requests"] if r["id"] not in drop]
        write_json(self.path, data)

    def _requester_alive(self, req: dict) -> bool:
        who = req.get("requester") or {}
        return _process_start(int(who.get("pid", -1))) == who.get("start")

    def _sweep(self, data: dict) -> bool:
        """Lapse what has lapsed. Called under the lock on every read."""
        changed = False
        now = self._clock()
        for req in data["requests"]:
            if req["status"] == PENDING and now >= req["expires_epoch"]:
                self._close(req, EXPIRED, by="timeout", note="no decision before the deadline = no")
                changed = True
            elif (req["status"] in (PENDING, APPROVED) and not req.get("detached")
                  and not self._requester_alive(req)):
                self._close(req, ABANDONED, by="system",
                            note="the turn that asked is no longer waiting; nothing ran")
                changed = True
        return changed

    def _close(self, req: dict, status: str, *, by: str, note: str = "") -> None:
        event = {EXPIRED: "approval_expired", ABANDONED: "approval_abandoned"}.get(status, "approval_decided")
        self.audit.write(event, approval_id=req["id"], decision=status, decided_by=by, note=note or None,
                         kind=req["kind"], action=req.get("audit_action", req["action"]),
                         session=req.get("session"), turn_id=req.get("turn_id"), call_id=req.get("call_id"))
        req.update(status=status, decided_at=_iso(self._clock()), decided_by=by, decision_note=note)

    @staticmethod
    def _find(data: dict, request_id: str) -> dict:
        for req in data["requests"]:
            if req["id"] == request_id:
                return req
        raise ApprovalError(f"No approval request with id {request_id!r}.")

    # -- the asking side (the tool gate) ---------------------------------
    def request(self, *, kind: str, action: str, why: str, agent_reason: str = "", effects: str = "",
                timeout_s: float = MAX_TIMEOUT_S, session: str = "", turn_id: str = "", call_id: str = "",
                door: str = "", brain: str = "", detached: bool = False, meta: dict | None = None,
                audit_action: str | None = None) -> dict:
        """`audit_action`, if given, is what the audit log shows instead of `action` (e.g. a redacted
        form) — the record itself (`req["action"]`, what the owner sees to decide) is always the full text."""
        timeout_s = max(1.0, min(float(timeout_s), MAX_TIMEOUT_S))
        now = self._clock()
        audit_text = action if audit_action is None else audit_action
        req = {
            "id": "a-" + _random.token_hex(4),
            "status": PENDING,
            "kind": kind,
            "action": action,                # the exact thing that would happen, nothing else
            "audit_action": audit_text,      # what the audit log writes for this request, at every stage
            "why_asked": why,                # the gate's reason
            "agent_reason": agent_reason,    # what the brain said it wants it for — unverified
            "effects": effects,              # how it would run
            "created_at": _iso(now), "created_epoch": now,
            "expires_at": _iso(now + timeout_s), "expires_epoch": now + timeout_s,
            "session": session, "turn_id": turn_id, "call_id": call_id, "door": door, "brain": brain,
            "requester": {"pid": os.getpid(), "start": _process_start(os.getpid())},
            "decided_at": None, "decided_by": None, "decision_note": "",
        }
        if detached:
            req["detached"] = True
        if meta:
            req["meta"] = dict(meta)
        with locked(self.path):
            data = self._load()
            self.audit.write("approval_requested", approval_id=req["id"], kind=kind, action=audit_text,
                             why_asked=why, agent_reason=agent_reason or None, effects=effects or None,
                             expires_at=req["expires_at"], timeout_s=timeout_s, session=session,
                             turn_id=turn_id, call_id=call_id, door=door, brain=brain,
                             bot=(meta or {}).get("bot"), task_id=(meta or {}).get("task_id"))
            data["requests"].append(req)
            self._save(data)
        return req

    def wait(self, request_id: str, *, poll_s: float = 0.25,
             sleep: Callable[[float], None] = time.sleep) -> dict:
        """Block until decided or lapsed. Returns the request; status 'running'
        means approved AND now consumed by this caller — run the action once."""
        while True:
            with locked(self.path):
                data = self._load()
                changed = self._sweep(data)
                req = self._find(data, request_id)
                if req["status"] == APPROVED:
                    if (req.get("requester") or {}).get("pid") != os.getpid():
                        raise ApprovalError("This approval belongs to a different turn.")
                    self.audit.write("approval_consumed", approval_id=req["id"], kind=req["kind"],
                                     action=req.get("audit_action", req["action"]), session=req.get("session"),
                                     turn_id=req.get("turn_id"), call_id=req.get("call_id"))
                    req["status"] = RUNNING
                    changed = True
                if changed:
                    self._save(data)
                if req["status"] != PENDING:
                    return dict(req)
            sleep(poll_s)

    def consume(self, request_id: str) -> dict:
        """Take an approved, detached request to carry it out — exactly once.
        Raises ApprovalError unless it is approved and not yet consumed."""
        with locked(self.path):
            data = self._load()
            changed = self._sweep(data)
            try:
                req = self._find(data, request_id)
                if not req.get("detached"):
                    raise ApprovalError("Only the turn that asked can use this approval.")
                if req["status"] != APPROVED:
                    raise ApprovalError(f"Request {request_id} is {req['status']}, not approved — nothing will run.")
                self.audit.write("approval_consumed", approval_id=req["id"], kind=req["kind"],
                                 action=req.get("audit_action", req["action"]), session=req.get("session"))
                req["status"] = RUNNING
                changed = True
                return dict(req)
            finally:
                if changed:
                    self._save(data)

    def finish(self, request_id: str, outcome: str) -> None:
        with locked(self.path):
            data = self._load()
            req = self._find(data, request_id)
            if req["status"] == RUNNING:
                req.update(status=DONE, outcome=outcome, finished_at=_iso(self._clock()))
                self._save(data)

    def abandon(self, request_id: str, note: str) -> None:
        with locked(self.path):
            data = self._load()
            req = self._find(data, request_id)
            if req["status"] in (PENDING, APPROVED):
                self._close(req, ABANDONED, by="system", note=note)
                self._save(data)

    # -- the deciding side (CLI, web page, Telegram buttons) ---------------
    def decide(self, request_id: str, approve: bool, *, by: str, note: str = "") -> dict:
        with locked(self.path):
            data = self._load()
            changed = self._sweep(data)
            try:
                req = self._find(data, request_id)
                if req["status"] != PENDING:
                    raise ApprovalError(
                        f"Request {request_id} is already {req['status']} — nothing changed"
                        + (" and nothing will run." if req["status"] in (EXPIRED, ABANDONED, DENIED) else "."))
                self._close(req, APPROVED if approve else DENIED, by=by, note=note)
                changed = True
                return dict(req)
            finally:
                if changed:
                    self._save(data)

    def list(self, *, include_closed: bool = False) -> list[dict]:
        with locked(self.path):
            data = self._load()
            if self._sweep(data):
                self._save(data)
        reqs = data["requests"]
        return [dict(r) for r in reqs if include_closed or r["status"] == PENDING]

    def get(self, request_id: str) -> dict:
        with locked(self.path):
            return dict(self._find(self._load(), request_id))


def describe(req: dict, now: float | None = None) -> str:
    """The plain-words card every surface shows for a request."""
    left = int(req["expires_epoch"] - (now if now is not None else time.time()))
    lines = [f"id {req['id']} · {req['status'].upper()}"
             + (f" · {left // 60}:{left % 60:02d} left, then it counts as NO" if req["status"] == PENDING and left > 0 else ""),
             f"  action : {'run this command line →  ' if req['kind'] == 'command' else ''}{req['action']}",
             f"  why it needs you : {req['why_asked']}"]
    if req.get("effects"):
        lines.append(f"  how it would run : {req['effects']}")
    if req.get("agent_reason"):
        lines.append(f"  agent's stated reason (unverified) : {req['agent_reason']}")
    lines.append(f"  asked : {req['created_at']} · session {req.get('session') or '-'} · door {req.get('door') or '-'}")
    meta = req.get("meta") or {}
    if meta.get("bot"):
        lines.append(f"  asked by bot : {meta['bot']} · task {meta.get('task_id') or '-'}")
    if req["status"] != PENDING and req.get("decided_at"):
        lines.append(f"  closed : {req['status']} by {req.get('decided_by')} at {req['decided_at']}"
                     + (f" — {req['decision_note']}" if req.get("decision_note") else ""))
    return "\n".join(lines)
