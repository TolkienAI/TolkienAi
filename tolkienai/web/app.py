"""Every HTTP route of the service. Dreamed by Tolkien · Coded by Muse.

`WebApp.handle(request)` is a plain function of a request: no sockets, so the
tests drive it directly. service.py owns the socket.

Who may call what:

  GET  /api/health                 anyone who can connect (no secrets in it)
  POST /api/v1/pair                anyone who can connect — swaps the owner's
                                   one-time code for a token; wrong codes are counted
  GET  / · /app.js · /app.css      the dashboard page itself (it holds no data)
  everything else                  a paired device's token (Authorization: Bearer …)
                                   and the capability the route needs:
    chat        POST /api/v1/chat · GET /api/v1/chat/history
    approvals   GET /api/v1/approvals · POST /api/v1/approvals/<id>/approve|deny
                POST /api/v1/usage/reset
    status      GET /api/status · /api/v1/usage · /api/v1/audit · /api/v1/nodes
                GET /api/v1/builds · /api/v1/builds/<id>
    (any)       GET /api/v1/me · DELETE /api/v1/pair (unpair this device)

The shapes are written down in docs/API-CONTRACT.md.

One exception, kept from before the web face existed: `GET /api/status`
without a token is answered for a program on this very machine (loopback, not
through a proxy) — that is what `tolkienai status` uses.

The rules a door must not bend are not here: a chat turn goes through
`Agent.turn`, so the allowlist, the approval queue, the sandbox, the token
counter and the audit log are the same ones the terminal uses. This file can
ask for a decision to be recorded; it cannot run anything.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from .. import __version__, logs, paths
from ..approvals import ApprovalError
from ..brains import BrainError
from ..nodes import NodeError, NodeStore
from ..safety import BrainBlocked
from ..sessions import SessionError
from ..storage import StorageError
from . import net
from .merges import MergeRunner

log = logs.get("web")

MAX_BODY_BYTES = 262_144
MAX_TEXT_CHARS = 32_000
MAX_TURNS_IN_FLIGHT = 4
MERGE_KIND = "build_merge"
STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/index.html": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/app.css": ("app.css", "text/css; charset=utf-8")}
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                                "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
}
_APPROVAL_PATH = re.compile(r"^/api/v1/approvals/(a-[0-9a-f]{4,32})/(approve|deny)$")
_BUILD_PATH = re.compile(r"^/api/v1/builds/(build-\d{8}-[a-z0-9][a-z0-9.\-]{0,40})$")
_BUILD_SUMMARY = ("id", "slice", "status", "status_detail", "failing_check", "merge", "merge_error", "model",
                  "created_at", "started_at", "finished_at", "diff_stat", "approval_id", "approval_expires_at",
                  "limit_reset", "quarantined", "usage_source", "time_limit_s", "time_limit_by", "merge_commit",
                  "resumed_from", "resumed_by")
_BUILD_DETAIL = _BUILD_SUMMARY + ("base_commit", "report_path", "report_exists", "terminal_reason", "is_error",
                                  "duration_ms", "num_turns", "checks", "warnings", "files_changed", "diff_counts",
                                  "diff_sha256", "jail_refusals", "err_tail", "resume_command", "secret_mentions",
                                  "service_after_merge", "rolled_back_to", "keep_until", "signin_pass_lapses_at")


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, str] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)      # names lower-cased
    body: bytes = b""
    peer: str = "127.0.0.1"


@dataclass
class Response:
    status: int
    body: bytes
    content_type: str = "application/json"
    headers: dict[str, str] = field(default_factory=dict)

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, **extra: Any):
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra


def _json(status: int, payload: dict) -> Response:
    return Response(status, json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8"),
                    headers={"Cache-Control": "no-store"})


def _flag(text: str | None) -> bool:
    return str(text or "").strip().lower() in ("1", "true", "yes", "on")


def _int(text: str | None, default: int, low: int, high: int) -> int:
    try:
        return max(low, min(high, int(str(text))))
    except (TypeError, ValueError):
        return default


class WebDoor:
    """The door object a web / app chat turn hands to the agent.

    It cannot pop up a question in the middle of a turn, so the abliterated
    warning works in two steps: the first try is refused and the warning text
    goes back to the device; the device shows it, the owner taps, and the turn
    is sent again with `confirm_warning: true`. No tap, no answer."""

    def __init__(self, name: str, confirmed: bool = False):
        self.name = name
        self.confirmed = confirmed
        self.warning: str | None = None
        self.reminder: dict | None = None

    def confirm(self, text: str) -> bool:
        self.warning = text
        return self.confirmed

    def remind(self, text: str, switch_options: list[str]) -> str | None:
        self.reminder = {"text": text, "switch_options": list(switch_options)}
        return None                                  # the owner switches with the next message, by choice


class WebApp:
    def __init__(self, agent, nodes: NodeStore | None = None, started_at: float | None = None,
                 allowed_hosts: list[str] | None = None, jobs=None, merge_runner: MergeRunner | None = None):
        self.agent = agent
        self.nodes = nodes or NodeStore(audit=agent.tools.audit)
        self._jobs = jobs                            # the builder's job store; opened on first use
        self.merge_runner = merge_runner or MergeRunner()
        self.started_at = started_at if started_at is not None else time.time()
        svc = agent.cfg.get("service") or {}
        self.allowed_hosts = list(allowed_hosts if allowed_hosts is not None else svc.get("allowed_hosts") or [])
        self._turns = threading.Lock()
        self._in_flight: set[str] = set()            # session ids with a turn running

    # -- entry point -------------------------------------------------------
    def handle(self, req: Request) -> Response:
        try:
            response = self._route(req)
        except ApiError as exc:
            response = _json(exc.status, {"ok": False, "error": exc.message, "code": exc.code, **exc.extra})
        except Exception as exc:                     # report, never crash the service, never leak a traceback
            log.error("http_failed", extra={"path": req.path, "error": f"{exc.__class__.__name__}: {str(exc)[:300]}"})
            response = _json(500, {"ok": False, "error": "The service hit an internal error; see its log.",
                                   "code": "internal_error"})
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    def _route(self, req: Request) -> Response:
        if not net.peer_allowed(req.peer):
            log.warning("http_refused_peer", extra={"peer": req.peer, "path": req.path[:80]})
            raise ApiError(403, "forbidden", "This service answers only on its own machine and its tailnet.")
        if not net.host_allowed(req.headers.get("host", ""), self.allowed_hosts):
            raise ApiError(403, "forbidden", "Unknown host name. Use the machine's tailnet name or address.")
        if len(req.body) > MAX_BODY_BYTES:
            raise ApiError(413, "bad_request", "The request is too large.")
        method, path = req.method.upper(), req.path

        if path == "/api/health" and method == "GET":
            return _json(200, {"ok": True, "name": "tolkienai", "version": __version__, "pid": os.getpid(),
                               "uptime_s": round(time.time() - self.started_at, 1)})
        if path in STATIC and method == "GET":
            return self._static(path)
        if path == "/api/v1/pair" and method == "POST":
            return self._pair(req)

        if path == "/api/status" and method == "GET":
            if not self._token(req) and net.is_loopback(req.peer) and not net.came_through_a_proxy(req.headers):
                return _json(200, self.status_payload())         # a program on this machine (tolkienai status)
            self._node(req, "status")
            return _json(200, self.status_payload())
        if path == "/api/v1/pair" and method == "DELETE":
            node = self._node(req, None)
            self.nodes.revoke(node["id"], by=f"node:{node['id']}")
            return _json(200, {"ok": True})
        if path == "/api/v1/me" and method == "GET":
            return _json(200, {"ok": True, "node": self._node(req, None)})
        if path == "/api/v1/chat" and method == "POST":
            return self._chat(req, self._node(req, "chat"))
        if path == "/api/v1/chat/history" and method == "GET":
            return self._history(req, self._node(req, "chat"))
        if path == "/api/v1/approvals" and method == "GET":
            self._node(req, "approvals")
            return _json(200, {"ok": True, "approvals": [self._approval_view(r) for r in
                                                        self._queue().list(include_closed=_flag(
                                                            req.query.get("include_closed")))][-200:]})
        match = _APPROVAL_PATH.match(path)
        if match and method == "POST":
            return self._decide(req, self._node(req, "approvals"), match.group(1), match.group(2) == "approve")
        if path == "/api/v1/usage" and method == "GET":
            self._node(req, "status")
            return _json(200, self.usage_payload())
        if path == "/api/v1/usage/reset" and method == "POST":
            return self._usage_reset(req, self._node(req, "approvals"))
        if path == "/api/v1/audit" and method == "GET":
            self._node(req, "status")
            return self._audit(req)
        if path == "/api/v1/nodes" and method == "GET":
            self._node(req, "status")
            return _json(200, {"ok": True, "nodes": self.nodes.list()})
        if path == "/api/v1/builds" and method == "GET":
            self._node(req, "status")
            jobs = self._job_store().all()[-_int(req.query.get("limit"), 20, 1, 100):]
            return _json(200, {"ok": True, "builds": [self._build_view(job, _BUILD_SUMMARY) for job in jobs]})
        match = _BUILD_PATH.match(path)
        if match and method == "GET":
            self._node(req, "status")
            return self._build(match.group(1))
        if path.startswith("/api/") and any(path == known or _APPROVAL_PATH.match(path) or _BUILD_PATH.match(path)
                                            for known in (
                "/api/health", "/api/status", "/api/v1/pair", "/api/v1/me", "/api/v1/chat", "/api/v1/chat/history",
                "/api/v1/approvals", "/api/v1/usage", "/api/v1/usage/reset", "/api/v1/audit", "/api/v1/nodes",
                "/api/v1/builds")):
            raise ApiError(405, "bad_request", f"{method} is not supported on {path}.")
        raise ApiError(404, "not_found", "No such page or endpoint.")

    # -- helpers -----------------------------------------------------------
    @staticmethod
    def _token(req: Request) -> str:
        scheme, _, value = req.headers.get("authorization", "").partition(" ")
        return value.strip() if scheme.lower() == "bearer" else ""

    def _node(self, req: Request, capability: str | None) -> dict:
        """The paired device making this request, or 401 / 403."""
        node = self.nodes.authenticate(self._token(req))
        if node is None:
            raise ApiError(401, "unauthorized", "This device is not paired (missing or unknown token). "
                           "Pair it with a code from the server:  tolkienai pair --name NAME")
        if capability and capability not in (node.get("capabilities") or []):
            raise ApiError(403, "forbidden", f"This device was not given the {capability!r} capability.")
        return node

    @staticmethod
    def _body(req: Request) -> dict:
        if not req.body.strip():
            return {}
        try:
            data = json.loads(req.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "bad_request", "The request body is not valid JSON.") from None
        if not isinstance(data, dict):
            raise ApiError(400, "bad_request", "The request body must be a JSON object.")
        return data

    def _queue(self):
        return self.agent.tools.approvals

    @staticmethod
    def _static(path: str) -> Response:
        name, content_type = STATIC[path]
        try:
            body = (paths.WEB_STATIC_DIR / name).read_bytes()
        except OSError:
            raise ApiError(404, "not_found", "The dashboard page is missing from this install.") from None
        return Response(200, body, content_type, {"Cache-Control": "no-cache"})

    @staticmethod
    def door_for(node: dict) -> str:
        """The browser is the web door; the phone and desktop apps are the app door."""
        return "web" if node.get("platform") == "web" else "app"

    # -- pairing -----------------------------------------------------------
    def _pair(self, req: Request) -> Response:
        body = self._body(req)
        try:
            node, token = self.nodes.pair(body.get("code", ""), body.get("device_name", ""),
                                          str(body.get("platform") or ""), peer=req.peer)
        except NodeError as exc:
            status = {"unauthorized": 401, "rate_limited": 429, "conflict": 409}.get(exc.code, 400)
            raise ApiError(status, exc.code, str(exc)) from None
        log.info("node_paired", extra={"node": node["id"], "platform": node["platform"]})
        return _json(200, {"ok": True, "node_id": node["id"], "token": token, "name": node["name"],
                           "capabilities": node["capabilities"]})

    # -- status and usage ----------------------------------------------------
    def status_payload(self) -> dict:
        agent = self.agent
        snap = agent.ledger.snapshot()
        usage = {"file": str(agent.ledger.path), "all_time": snap["all_time"], "since_reset": snap["since_reset"],
                 "sessions": {sid: s["total"] for sid, s in snap["sessions"].items()}}
        return {
            "ok": True, "version": __version__, "pid": os.getpid(),
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(self.started_at)),
            "brains": agent.status(),
            "default_brain": agent.default_brain,
            "policy": {"command_policy": agent.policy.name,
                       "command_execution_enabled": agent.policy.enabled,
                       "allowlist_version": agent.tools.allowlist.version,
                       "allowlisted_forms": len(agent.tools.allowlist.forms),
                       "allowlist_problem": agent.tools.allowlist.problem},
            "tools": [spec.name for spec in agent.tools.specs()],
            "approvals_pending": len(self._queue().list()),
            "audit_file": str(agent.tools.audit.path),
            "doors": {k: v.get("enabled", False) for k, v in agent.cfg["doors"].items()},
            "paired_nodes": self.nodes.count(),
            "usage": usage}

    def usage_payload(self) -> dict:
        snap = self.agent.ledger.snapshot()
        out = {"ok": True, "file": str(self.agent.ledger.path), "all_time": snap["all_time"],
               "since_reset": snap["since_reset"],
               "sessions": {sid: {"total": s["total"], "brains": s["brains"], "updated_at": s.get("updated_at"),
                                  "last_turn": (s["turns"][-1] if s.get("turns") else None)}
                            for sid, s in snap["sessions"].items()},
               "brains": {name: {"label": b.label, "kind": b.kind, "metered": bool(
                   (b.pricing or {}).get("input_per_mtok_usd") or (b.pricing or {}).get("output_per_mtok_usd"))}
                   for name, b in self.agent.brains.items()}}
        try:                                         # builder usage is its own file, never mixed in
            from ..builder.jobs import BuilderUsage
            builder = BuilderUsage().snapshot()
            out["builder"] = {"total": builder["total"], "runs": builder["runs"][-10:]}
        except Exception:
            out["builder"] = None
        return out

    def _usage_reset(self, req: Request, node: dict) -> Response:
        if self._body(req).get("confirm") != "RESET":
            raise ApiError(400, "bad_request", 'The counter is only reset on purpose: send {"confirm": "RESET"}.')
        previous = self.agent.ledger.reset()
        self.agent.tools.audit.write("usage_reset", decided_by=f"node:{node['id']}",
                                     previous_total_tokens=previous["total"]["total_tokens"])
        log.info("usage_reset", extra={"node": node["id"],
                                       "previous_total_tokens": previous["total"]["total_tokens"]})
        return _json(200, {"ok": True, "before_reset": previous["total"], **{
            k: v for k, v in self.usage_payload().items() if k in ("all_time", "since_reset")}})

    # -- chat --------------------------------------------------------------
    def _chat(self, req: Request, node: dict) -> Response:
        body = self._body(req)
        text = body.get("text")
        session_id = str(body.get("session_id") or "")
        brain = body.get("brain") or None
        if not isinstance(text, str) or not text.strip():
            raise ApiError(400, "bad_request", "Nothing to send: `text` is empty.")
        if len(text) > MAX_TEXT_CHARS:
            raise ApiError(400, "bad_request", f"That message is longer than {MAX_TEXT_CHARS:,} characters.")
        if brain is not None and brain not in self.agent.brains:
            raise ApiError(400, "bad_request", f"Unknown brain {brain!r}. Available: "
                           + (", ".join(self.agent.brains) or "none"))
        door = WebDoor(self.door_for(node), confirmed=body.get("confirm_warning") is True)
        with self._turns:
            if session_id in self._in_flight:
                raise ApiError(409, "conflict", "A turn is already running in this conversation; wait for its answer.")
            if len(self._in_flight) >= MAX_TURNS_IN_FLIGHT:
                raise ApiError(429, "rate_limited", "Too many turns are running at once; try again in a moment.")
            self._in_flight.add(session_id)
        try:
            result = self.agent.turn(session_id=session_id, text=text, brain=brain, door=door, door_name=door.name)
        except SessionError as exc:
            raise ApiError(400, "bad_request", str(exc)) from None
        except BrainBlocked as exc:
            extra = {"needs_confirmation": True, "warning": door.warning} if door.warning and not door.confirmed \
                else {}
            raise ApiError(503, "brain_blocked", str(exc), **extra) from None
        except BrainError as exc:
            extra = {"owner_action": exc.owner_action} if getattr(exc, "owner_action", None) else {}
            raise ApiError(502, "brain_error", str(exc)[:600] or "The brain failed.", **extra) from None
        except StorageError as exc:
            raise ApiError(500, "internal_error", str(exc)[:300]) from None
        finally:
            with self._turns:
                self._in_flight.discard(session_id)
        payload = {"ok": True, "turn_id": result.turn_id, "session_id": session_id, "brain": result.brain,
                   "model": result.model, "text": result.text, "status": result.status, "note": result.note,
                   "tools_used": result.tools_used, "counter": result.counter}
        if result.switched_to:
            payload["switched_to"] = result.switched_to
        if door.reminder:
            payload["reminder"] = door.reminder
        return _json(200, payload)

    def _history(self, req: Request, node: dict) -> Response:
        session_id = req.query.get("session_id", "")
        limit = _int(req.query.get("limit"), 50, 1, 200)
        try:
            session = self.agent.sessions.load(session_id, door=self.door_for(node), domain="private")
        except SessionError as exc:
            raise ApiError(400, "bad_request", str(exc)) from None
        messages = [{k: m[k] for k in ("role", "text", "at", "turn_id", "brain", "status", "tools") if k in m}
                    for m in session["messages"][-limit:]]
        return _json(200, {"ok": True, "session_id": session_id, "messages": messages})

    # -- approvals -----------------------------------------------------------
    @staticmethod
    def _approval_view(req: dict) -> dict:
        view = {k: v for k, v in req.items() if k not in ("requester", "meta", "detached")}
        job_id = (req.get("meta") or {}).get("job_id")
        if job_id:
            view["job_id"] = job_id
        return view

    def _decide(self, req: Request, node: dict, approval_id: str, approve: bool) -> Response:
        note = str(self._body(req).get("note") or "")[:300]
        queue = self._queue()
        try:
            current = queue.get(approval_id)
        except ApprovalError as exc:
            raise ApiError(404, "not_found", str(exc)) from None
        merging = approve and current.get("kind") == MERGE_KIND
        job_id = str((current.get("meta") or {}).get("job_id") or "")
        if merging:
            # A merge restarts this very service, so the service cannot carry it out (see
            # merges.py). If it cannot be handed to its own unit, the yes is not recorded.
            problem = self.merge_runner.problem() if _BUILD_PATH.match(f"/api/v1/builds/{job_id}") \
                else "this request names no build"
            if problem:
                raise ApiError(409, "conflict", f"This merge cannot be started from here ({problem}). Approve it "
                               f"in a terminal on the server:  tolkienai builds approve {job_id or '<id>'}   "
                               "Nothing was recorded; you can still deny it from here.")
        try:
            decided = queue.decide(approval_id, approve, by=f"node:{node['id']}", note=note)
        except ApprovalError as exc:
            raise ApiError(409, "conflict", str(exc)) from None
        log.info("approval_decided_http", extra={"approval_id": approval_id, "node": node["id"],
                                                 "decision": decided["status"]})
        payload = {"ok": True, "approval": self._approval_view(decided)}
        if merging:
            how = f"tolkienai builds approve {job_id}"
            try:
                unit = self.merge_runner.start(job_id, note=f"approved from {node['name']} ({node['id']})")
                payload["merge"] = {"started": True, "unit": unit, "job_id": job_id,
                                    "note": "The merge is running in its own unit. It commits, restarts the service "
                                            "and rolls back if the service does not come back healthy; expect a "
                                            f"short disconnect. Follow it at /api/v1/builds/{job_id}."}
                self.agent.tools.audit.write("build_merge_handed_over", approval_id=approval_id, job_id=job_id,
                                             unit=unit, decided_by=f"node:{node['id']}")
            except Exception as exc:
                # The yes stands in the queue but nothing is carrying it out. Say so, plainly.
                payload["merge"] = {"started": False, "job_id": job_id, "error": str(exc)[:300],
                                    "note": "Your yes is recorded but the merge did NOT start. Nothing was merged. "
                                            f"To carry it out, run on the server:  {how}"}
                self.agent.tools.audit.write("build_merge_handover_failed", approval_id=approval_id, job_id=job_id,
                                             error=str(exc)[:300], decided_by=f"node:{node['id']}")
        return _json(200, payload)

    # -- builds (read-only: a build is commissioned and merged from the terminal) ---
    def _job_store(self):
        if self._jobs is None:
            from ..builder.jobs import JobStore
            self._jobs = JobStore()
        return self._jobs

    @staticmethod
    def _build_view(job: dict, keys: tuple[str, ...]) -> dict:
        view = {key: job.get(key) for key in keys if job.get(key) is not None or key in ("status", "merge")}
        tests = job.get("tests") or {}
        if tests:
            view["tests"] = {"passed": tests.get("passed", 0), "ran": tests.get("ran", 0),
                             "failed": tests.get("failed", 0),
                             "slice0_passed": (tests.get("slice0") or {}).get("passed", 0)}
        usage = job.get("model_usage") or {}
        if usage:
            view["usage"] = {k: usage.get(k, 0) for k in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                                          "cache_creation_input_tokens")}
        return view

    def _build(self, job_id: str) -> Response:
        from ..builder.jobs import JobError
        try:
            job = self._job_store().load(job_id)
        except JobError as exc:
            raise ApiError(404, "not_found", str(exc)) from None
        return _json(200, {"ok": True, "build": self._build_view(job, _BUILD_DETAIL)})

    # -- audit ---------------------------------------------------------------
    def _audit(self, req: Request) -> Response:
        audit = self.agent.tools.audit
        limit = _int(req.query.get("limit"), 100, 1, 500)
        before = _int(req.query.get("before"), 0, 0, 10 ** 12)
        records = audit.records()
        total = len(records)
        if before:
            records = [r for r in records if int(r.get("seq") or 0) < before]
        shown = [{k: v for k, v in r.items() if k not in ("prev", "hash", "v")} for r in records[-limit:]]
        payload = {"ok": True, "file": str(audit.path), "total": total, "records": shown}
        if _flag(req.query.get("verify")):
            ok, detail = audit.verify()
            payload["chain"] = {"ok": ok, "detail": detail}
        return _json(200, payload)
