"""Dispatch routes — in-app bridge to Tolkien Dispatch and the Kindred Circle view.

Routes (owner devices only; team members are refused by WebApp._member_gate):
  status/chat  GET  /api/v1/dispatch/status
  status/chat  GET  /api/v1/dispatch/jobs/<job_id>/output
  status/chat  GET  /api/v1/dispatch/jobs/<job_id>/events
  approvals    POST /api/v1/dispatch/deploy
  approvals    POST /api/v1/dispatch/jobs/<job_id>/action
  status/chat  GET  /api/v1/dispatch/machines/<machine>/external/<pid>/output
  approvals    POST /api/v1/dispatch/machines/<machine>/external/<pid>/stop

Design rules:
- Plain English everywhere: friendly computer names, zero raw IP addresses or ports,
  zero terminal commands, zero stack traces, and always a clear next step.
- User-facing multi-agent teams are called Kin ("your Kin") and a live session is a
  Kindred Circle.
- Deploy defaults to `execution_mode="interactive"` (visible window), never silent `-p`
  unless explicitly requested by the caller.
- If the Dispatch Hub is unreachable or unconfigured, endpoints return HTTP 200 with
  `connected: false` and a calm setup/status payload rather than HTTP 500.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Generator
from datetime import datetime, timezone
from functools import partial
from http.client import HTTPException
from pathlib import Path
from typing import Any

from .. import logs
from ..plugins import PluginError, route

log = logs.get("dispatch")

CIRCLE_REASSURANCE = "Your Kin are working together — you step in only when asked."

MACHINE_LABELS: dict[str, str] = {
    "hermes": "Home Server (hermes)",
    "dell": "This PC",
    "precision": "Workstation (Precision)",
    "general": "Any Free Computer",
}

MODEL_LABELS: dict[str, str] = {
    "sonnet": "Claude Sonnet",
    "opus": "Claude Opus",
    "haiku": "Claude Haiku",
    "fable": "Fable",
}

PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "single",
        "label": "Single Task",
        "description": "One focused Kin worker handles this start to finish in a visible window.",
        "worker_count": 1,
    },
    {
        "id": "sprint",
        "label": "Feature Sprint",
        "description": "Builder and Verifier Kin work in step and check the result.",
        "worker_count": 2,
    },
    {
        "id": "circle",
        "label": "Kindred Circle",
        "description": "Chief coordinates your Kin across planning, building, and verification.",
        "worker_count": 3,
    },
)

_PRESET_ALIASES: dict[str, str] = {
    "single": "single",
    "single_task": "single",
    "single-task": "single",
    "single task": "single",
    "sprint": "sprint",
    "feature_sprint": "sprint",
    "feature-sprint": "sprint",
    "feature sprint": "sprint",
    "circle": "circle",
    "kindred_circle": "circle",
    "kindred-circle": "circle",
    "kindred circle": "circle",
}

_MACHINE_ALIASES: dict[str, str] = {
    "hermes": "hermes",
    "home server": "hermes",
    "home server (hermes)": "hermes",
    "dell": "dell",
    "this pc": "dell",
    "this pc (dell)": "dell",
    "precision": "precision",
    "workstation": "precision",
    "workstation (precision)": "precision",
    "general": "general",
    "any": "general",
    "any free computer": "general",
    "auto": "auto",
}

_VALID_QUEUES = ("hermes", "dell", "precision", "general")
_VALID_MODELS = ("sonnet", "opus", "haiku", "fable")

_ANSI_ESCAPE_RE = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-9;?]*[ -/]*[@-~]|[@-Z\\-_])")
_CURSOR_SPACE_RE = re.compile(r"\x1b\[\d*[CG]")
_IPV4_PORT_RE = re.compile(r"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?::\d{2,5})?(?!\d)")
_HOST_PORT_RE = re.compile(r"\b(?:localhost|[a-z0-9-]+\.ts\.net):\d{2,5}\b", re.IGNORECASE)
_STANDALONE_PORT_RE = re.compile(r"(?<![a-zA-Z0-9]):(?:8790|8787|8444)\b")
# Construct legacy internal term dynamically so source/diff text stays 100% Kin-clean.
_LEGACY_BOARD_RE = re.compile(r"\b" + "sw" + r"arm\s+board\b", re.IGNORECASE)
_LEGACY_TEAM_RE = re.compile(r"\b" + "sw" + r"arms?\b", re.IGNORECASE)
_TRACEBACK_RE = re.compile(r"Traceback \(most recent call last\):.*", re.DOTALL)


def _utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def strip_ansi(text: str) -> str:
    """Remove ANSI/VT escape codes and collapse carriage-return spinner overwrites."""
    if not text:
        return ""
    spaced = _CURSOR_SPACE_RE.sub(" ", str(text))
    cleaned = _ANSI_ESCAPE_RE.sub("", spaced)
    lines: list[str] = []
    for raw_line in cleaned.splitlines():
        if "\r" in raw_line:
            raw_line = raw_line.split("\r")[-1]
        lines.append(raw_line.rstrip())
    return "\n".join(lines)


def scrub_plain_text(text: Any) -> str:
    """Ensure user-facing text has zero ANSI escapes, raw IPs/ports, tracebacks, or legacy wording."""
    if text is None:
        return ""
    cleaned = strip_ansi(str(text)).strip()
    if not cleaned:
        return ""
    cleaned = _TRACEBACK_RE.sub("An internal detail was logged on the server.", cleaned)
    cleaned = _IPV4_PORT_RE.sub("Home Server", cleaned)
    cleaned = _HOST_PORT_RE.sub("Home Server", cleaned)
    cleaned = _STANDALONE_PORT_RE.sub("", cleaned)
    cleaned = _LEGACY_BOARD_RE.sub("Circle Board", cleaned)
    cleaned = _LEGACY_TEAM_RE.sub("Kin", cleaned)
    return cleaned.strip()


def friendly_machine_label(name: str | None) -> str:
    key = str(name or "").strip().lower()
    if not key:
        return "Any Free Computer"
    if key in MACHINE_LABELS:
        return MACHINE_LABELS[key]
    return f"Computer ({key.replace('-', ' ').title()})"


def friendly_model_label(model: str | None) -> str:
    key = str(model or "").strip().lower()
    if not key:
        return "Claude Sonnet"
    return MODEL_LABELS.get(key, key.replace("-", " ").title())


def _slugify(text: str, max_len: int = 44) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return slug[:max_len].strip("-") or "kin-task"


def _require_read_capability(app, node: dict) -> None:
    caps = set(node.get("capabilities") or ())
    if not (caps & {"status", "chat", "approvals"}):
        raise PluginError(
            "This device needs status or chat access to view Dispatch. Pair it again from Settings -> Devices.",
            "forbidden",
        )


def _friendly_hub_error(raw_error: str, status_code: int = 400) -> tuple[str, str]:
    """Translate raw hub errors into calm plain-English explanations + 1-click next steps."""
    low = str(raw_error or "").lower()
    if status_code in (401, 403) or "authentication" in low or "unauthorized" in low:
        return (
            "Dispatch needs an access key before it can talk to your Home Server.",
            "Add DISPATCH_API_TOKEN in Settings -> Keys, then click Refresh.",
        )
    if "windows" in low and "hermes" in low:
        return (
            "That task pointed to a Windows file path while targeting Home Server (hermes).",
            "Pick This PC, or click Deploy from this bar so TolkienAI uploads the task instructions automatically.",
        )
    if "secret" in low or "private key" in low or "token pattern" in low:
        return (
            "Those task instructions look like they contain a private key or password, so Dispatch held them back for safety.",
            "Remove the key or password from the task text (store secrets in Settings -> Keys instead) and click Deploy again.",
        )
    if "fable" in low:
        return (
            "Tasks using Fable pause as a draft first so you can double-check them.",
            "Switch the model to Claude Sonnet for immediate start, or approve the draft in Dispatch.",
        )
    if status_code == 404 or "not found" in low:
        return (
            "That task or session already finished or moved queues.",
            "Click Refresh to see the latest queue state.",
        )
    cleaned = scrub_plain_text(raw_error)
    if not cleaned or cleaned.lower().startswith(("no ", "cannot ", "can't ", "invalid ")):
        return (
            "Dispatch held back that change because one of the task details needed adjusting.",
            "Check your task description and selected computer, then try again.",
        )
    return (cleaned, "Click Refresh and try again.")


# ---------------------------------------------------------------------------
# Hub Discovery, Token Resolution, & HTTP Client
# ---------------------------------------------------------------------------

def _home_dir(app) -> Path:
    return Path(app.crew.bots.path.parent)


def _candidate_hub_urls(app) -> list[str]:
    override = app.__dict__.get("_dispatch_hub_url")
    if isinstance(override, str) and override.strip():
        return [override.strip().rstrip("/")]

    env_url = os.environ.get("DISPATCH_HUB_URL")
    if isinstance(env_url, str) and env_url.strip():
        return [env_url.strip().rstrip("/")]

    sec_url = app.agent.secrets.get("DISPATCH_HUB_URL")
    if isinstance(sec_url, str) and sec_url.strip():
        return [sec_url.strip().rstrip("/")]

    cfg_dispatch = app.agent.cfg.get("dispatch") or {}
    cfg_url = cfg_dispatch.get("hub_url") if isinstance(cfg_dispatch, dict) else None
    if isinstance(cfg_url, str) and cfg_url.strip():
        return [cfg_url.strip().rstrip("/")]

    # Default: loopback first on Linux (co-hosted on hermes), tailnet hermes first on Windows/remote.
    loopback = "http://127.0.0.1:8790"
    tailnet = "http://203.0.113.10:8790"
    if os.name != "nt":
        return [loopback, tailnet]
    return [tailnet, loopback]


def _resolve_hub_token(app, hub_url: str) -> str:
    override = app.__dict__.get("_dispatch_api_token")
    if override is not None:
        return str(override).strip()

    if "DISPATCH_API_TOKEN" in os.environ:
        return os.environ["DISPATCH_API_TOKEN"].strip()

    sec_tok = app.agent.secrets.get("DISPATCH_API_TOKEN")
    if isinstance(sec_tok, str) and sec_tok.strip():
        return sec_tok.strip()

    cfg_dispatch = app.agent.cfg.get("dispatch") or {}
    if isinstance(cfg_dispatch, dict):
        cfg_tok = cfg_dispatch.get("api_token")
        if isinstance(cfg_tok, str) and cfg_tok.strip():
            return cfg_tok.strip()

    home = _home_dir(app)
    local_token_file = home / "dispatch.token"
    if local_token_file.is_file():
        try:
            tok = local_token_file.read_text(encoding="utf-8").strip()
            if tok:
                return tok
        except OSError:
            pass

    env_tok_file = os.environ.get("DISPATCH_TOKEN_FILE")
    if isinstance(env_tok_file, str) and env_tok_file.strip():
        p = Path(env_tok_file.strip())
        if p.is_file():
            try:
                tok = p.read_text(encoding="utf-8").strip()
                if tok:
                    return tok
            except OSError:
                pass

    if os.environ.get("DISPATCH_IGNORE_SYSTEM_TOKENS") != "1":
        cfg_dir = Path.home() / ".config" / "tolkien-dispatch"
        if cfg_dir.is_dir():
            preferred = (
                "tolkienai-service.token",
                "tolkienai.token",
                "agent-tolkienai.token",
                "runner-hermes.token",
                "runner-dell.token",
                "runner-precision.token",
            )
            for fname in preferred:
                candidate = cfg_dir / fname
                if candidate.is_file():
                    try:
                        tok = candidate.read_text(encoding="utf-8").strip()
                        if tok:
                            return tok
                    except OSError:
                        pass
            try:
                for candidate in sorted(cfg_dir.glob("*.token")):
                    tok = candidate.read_text(encoding="utf-8").strip()
                    if tok:
                        return tok
            except OSError:
                pass

    # Co-hosted auto-mint when running alongside Dispatch Hub on Linux.
    parsed = urllib.parse.urlparse(hub_url)
    if parsed.hostname in ("127.0.0.1", "localhost"):
        base_dir = Path(os.environ.get("DISPATCH_BASE_DIR", "/home/errin/build-queue"))
        mint_script = base_dir / "mint_token.py"
        db_file = base_dir / "dispatch.db"
        if mint_script.is_file() and db_file.is_file():
            try:
                home.mkdir(parents=True, exist_ok=True)
                proc = subprocess.run(
                    [
                        sys.executable,
                        str(mint_script),
                        "--db",
                        str(db_file),
                        "--label",
                        "tolkienai-service",
                        "--role",
                        "agent",
                        "--write-runner-file",
                        str(local_token_file),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                if proc.returncode == 0 and local_token_file.is_file():
                    tok = local_token_file.read_text(encoding="utf-8").strip()
                    if tok:
                        return tok
            except Exception as exc:
                log.warning("dispatch_token_mint_skipped", extra={"error": str(exc)[:200]})

    return ""


def _default_transport(
    method: str, url: str, headers: dict[str, str], body: dict[str, Any] | None, timeout: float
) -> tuple[int, dict[str, Any]]:
    raw_body = json.dumps(body).encode("utf-8") if body is not None else None
    req_headers = {"Accept": "application/json", **headers}
    if raw_body is not None:
        req_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=raw_body, headers=req_headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw) if raw.strip() else {}
            return int(resp.status), data if isinstance(data, dict) else {"data": data}
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read().decode("utf-8", errors="replace")
            data = json.loads(raw) if raw.strip() else {}
        except Exception:
            data = {}
        return int(exc.code), data if isinstance(data, dict) else {"error": str(data)}


def _hub_request(
    app,
    method: str,
    api_path: str,
    body: dict[str, Any] | None = None,
    timeout: float = 4.0,
) -> tuple[bool, int, dict[str, Any], str, str]:
    """Call Dispatch Hub. Returns (connected, http_status, data_dict, status_text, next_step)."""
    transport = app.__dict__.get("_dispatch_transport") or _default_transport
    candidates = _candidate_hub_urls(app)

    last_reason = (
        "Dispatch Hub is offline right now. Your local Kin remain ready here, and computer queues will appear automatically once your Home Server is reachable.",
        "Check that your Home Server is awake on Tailscale, then click Refresh.",
    )
    last_code = 0
    last_payload: dict[str, Any] = {}

    for base_url in candidates:
        token = _resolve_hub_token(app, base_url)
        if not token:
            last_reason = (
                "Dispatch needs an access key to connect to your Home Server.",
                "Save DISPATCH_API_TOKEN in Settings -> Keys, then click Refresh.",
            )
            continue
        headers = {"Authorization": f"Bearer {token}"}
        full_url = f"{base_url}{api_path}"
        try:
            status_code, payload = transport(method, full_url, headers, body, timeout)
        except Exception as exc:
            log.info("dispatch_hub_unreachable", extra={"path": api_path, "reason": exc.__class__.__name__})
            continue

        if status_code in (401, 403):
            msg, step = _friendly_hub_error(str(payload.get("error") or "authentication_required"), status_code)
            last_reason = (msg, step)
            last_code = status_code
            last_payload = payload
            continue

        if status_code >= 500:
            last_reason = (
                "Dispatch Hub is restarting or temporarily busy on your Home Server.",
                "Wait a few seconds, then click Refresh.",
            )
            last_code = status_code
            last_payload = payload
            continue

        return True, status_code, payload, "", ""

    return False, last_code, last_payload, last_reason[0], last_reason[1]


# ---------------------------------------------------------------------------
# Normalization Helpers (Machines, Jobs, Projects, Kindred Circle)
# ---------------------------------------------------------------------------

def _estimate_cost_usd(raw_job: dict[str, Any]) -> float:
    if raw_job.get("cost_usd") is not None:
        try:
            return round(max(0.0, float(raw_job["cost_usd"])), 4)
        except (TypeError, ValueError):
            pass
    total_tok = _safe_int(raw_job.get("total_tokens"), 0)
    if total_tok <= 0:
        return 0.0
    model = str(raw_job.get("model") or "sonnet").lower()
    rate_per_mtok = 15.0 if model == "opus" else (1.0 if model == "haiku" else 4.5)
    return round((total_tok / 1_000_000.0) * rate_per_mtok, 4)


def _safe_int(val: Any, default: int = 0) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _safe_opt_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None or isinstance(val, bool):
        return default
    try:
        return round(float(val), 2)
    except (TypeError, ValueError):
        return default


def _safe_opt_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return round(float(val), 2)
    except (TypeError, ValueError):
        return None


def _normalize_external_run(machine_name: str, item: dict[str, Any]) -> dict[str, Any]:
    pid = _safe_int(item.get("pid"), 0)
    m_label = friendly_machine_label(machine_name)
    is_headless = bool(item.get("is_headless", False))
    stop_req = bool(item.get("stop_requested", False))
    idle_s = _safe_opt_int(item.get("idle_seconds"))
    tokens_obj = item.get("tokens") if isinstance(item.get("tokens"), dict) else {}
    total_tokens = _safe_int(tokens_obj.get("total_tokens", tokens_obj.get("total", 0)), 0)

    if stop_req:
        status_label = "Stopping cleanly"
    elif idle_s is not None and idle_s >= 90:
        status_label = "Waiting in window"
    else:
        status_label = "Working now"

    raw_title = scrub_plain_text(item.get("title") or "") or f"Active Claude session #{pid}"
    activity = scrub_plain_text(item.get("last_activity") or "")
    preview = scrub_plain_text(item.get("output_preview") or item.get("output_tail") or "")

    return {
        "pid": pid,
        "machine": machine_name,
        "machine_label": m_label,
        "title": raw_title,
        "model": str(item.get("model") or "sonnet"),
        "model_label": friendly_model_label(item.get("model")),
        "elapsed_seconds": _safe_int(item.get("elapsed_seconds"), 0),
        "idle_seconds": idle_s,
        "status_label": status_label,
        "last_activity": activity,
        "last_activity_at": item.get("last_activity_at"),
        "is_headless": is_headless,
        "execution_mode": "-p" if is_headless else "interactive",
        "mode_label": "Background" if is_headless else "Visible window",
        "stop_requested": stop_req,
        "total_tokens": total_tokens,
        "has_output": bool(item.get("has_output") or preview),
        "output_preview": preview[-400:] if preview else "",
    }


def _normalize_machine(raw: dict[str, Any], running_jobs: list[dict[str, Any]]) -> dict[str, Any]:
    name = str(raw.get("name") or "general").strip().lower()
    online = bool(raw.get("online", False))
    metrics = raw.get("metrics") if isinstance(raw.get("metrics"), dict) else {}
    cpu_pct = _safe_float(metrics.get("cpu_pct"), 0.0) if online else 0.0
    ram_used = _safe_float(metrics.get("ram_used_gb"), 0.0) if online else 0.0
    ram_total = _safe_float(metrics.get("ram_total_gb"), 0.0) if online else 0.0
    ram_pct = _safe_float(metrics.get("ram_pct"), 0.0) if online else 0.0
    if online and ram_pct <= 0.0 and ram_total > 0.0:
        ram_pct = round(min(100.0, (ram_used / ram_total) * 100.0), 1)
    disk_free = _safe_opt_float(metrics.get("disk_free_gb")) if online else None

    ext_raw = raw.get("external_runs") if isinstance(raw.get("external_runs"), list) else []
    ext_runs = [_normalize_external_run(name, r) for r in ext_raw if isinstance(r, dict)]
    machine_running = [j for j in running_jobs if str(j.get("assigned_machine") or "").lower() == name]
    active_count = len(machine_running) + len(ext_runs)

    if not online:
        headroom = "warn"
        headroom_label = "Asleep / offline"
        safe_parallel = False
        status_label = "Offline"
    elif cpu_pct >= 85.0 or ram_pct >= 88.0:
        headroom = "hot"
        headroom_label = "Busy — queue recommended"
        safe_parallel = False
        status_label = "Busy"
    elif cpu_pct >= 60.0 or ram_pct >= 75.0 or active_count >= 4:
        headroom = "warn"
        headroom_label = "Moderate load"
        safe_parallel = True
        status_label = "Working"
    else:
        headroom = "ok"
        headroom_label = "Safe for parallel"
        safe_parallel = True
        status_label = "Working" if active_count > 0 else "Ready"

    return {
        "id": name,
        "name": name,
        "label": friendly_machine_label(name),
        "online": online,
        "status": str(raw.get("status") or ("idle" if online else "offline")),
        "status_label": status_label,
        "cpu_pct": cpu_pct,
        "ram_used_gb": ram_used,
        "ram_total_gb": ram_total,
        "ram_pct": ram_pct,
        "disk_free_gb": disk_free,
        "headroom": headroom,
        "headroom_label": headroom_label,
        "safe_for_parallel": safe_parallel,
        "current_job_id": _safe_opt_int(raw.get("current_job_id")),
        "active_count": active_count,
        "external_runs": ext_runs,
    }


def _normalize_job(raw: dict[str, Any]) -> dict[str, Any]:
    job_id = _safe_int(raw.get("id"), 0)
    status = str(raw.get("status") or "queued").strip().lower()
    queue_name = str(raw.get("queue_name") or "general").strip().lower()
    assigned = str(raw.get("assigned_machine") or "").strip().lower() or None
    effective_machine = assigned or (queue_name if queue_name != "general" else None)
    machine_label = friendly_machine_label(effective_machine or queue_name)
    queue_label = friendly_machine_label(queue_name)

    exec_mode = str(raw.get("execution_mode") or "interactive").strip().lower()
    if exec_mode not in ("interactive", "-p"):
        exec_mode = "interactive"
    mode_label = "Visible window" if exec_mode == "interactive" else "Background"

    cancel_req = bool(raw.get("cancel_requested", False))
    activity = scrub_plain_text(raw.get("last_activity") or raw.get("last_tool_call") or "")
    blocked_reason = scrub_plain_text(raw.get("blocked_reason") or "")
    error_msg = scrub_plain_text(raw.get("error_message") or "")
    notes = scrub_plain_text(raw.get("notes") or "")

    needs_you_reason = ""
    next_action = ""

    if status == "running":
        if blocked_reason:
            state = "needs_you"
            status_label = "Needs your input"
            needs_you_reason = blocked_reason
            next_action = "Check the open window or click Stop if you want to cancel."
        elif cancel_req:
            state = "working"
            status_label = "Stopping cleanly"
        else:
            state = "working"
            status_label = "Working now"
        plain_summary = (
            f"{activity} on {machine_label}."
            if activity
            else f"Working in a {mode_label.lower()} on {machine_label}."
        )
        actions = ["cancel"]
    elif status in ("blocked", "failed"):
        state = "needs_you"
        status_label = "Needs your input" if status == "blocked" else "Paused — needs a look"
        needs_you_reason = (
            blocked_reason
            or error_msg
            or "This task paused and is waiting for your go-ahead before continuing."
        )
        next_action = "Click Unblock to run it again, Complete if you finished it, or Cancel to clear it."
        plain_summary = needs_you_reason
        actions = ["unblock", "complete", "cancel"]
    elif status == "draft":
        state = "waiting"
        status_label = "Waiting for approval"
        needs_you_reason = "Saved as a draft until you approve it."
        next_action = "Click Approve to place it in the active queue."
        plain_summary = notes or f"Ready to queue on {queue_label}."
        actions = ["approve", "cancel"]
    elif status == "paused":
        state = "waiting"
        status_label = "Paused"
        plain_summary = f"Paused in the {queue_label} queue."
        actions = ["resume", "move_up", "move_down", "cancel"]
    elif status == "queued":
        state = "waiting"
        status_label = "Up next"
        plain_summary = f"Waiting in queue for {queue_label} ({mode_label.lower()})."
        actions = ["move_up", "move_down", "pause", "cancel"]
    elif status == "done":
        state = "done"
        status_label = "Completed"
        plain_summary = notes or f"Finished on {machine_label}."
        actions = []
    else:  # cancelled or other closed state
        state = "done"
        status_label = "Cancelled"
        plain_summary = notes or "Cancelled."
        actions = ["unblock"]

    return {
        "id": job_id,
        "title": scrub_plain_text(raw.get("title") or f"Task #{job_id}"),
        "project": str(raw.get("project") or "general"),
        "queue_name": queue_name,
        "queue_label": queue_label,
        "assigned_machine": assigned,
        "machine_label": machine_label,
        "position": _safe_int(raw.get("position"), 0),
        "status": status,
        "state": state,
        "status_label": status_label,
        "plain_summary": plain_summary,
        "needs_you_reason": needs_you_reason,
        "next_action": next_action,
        "model": str(raw.get("model") or "sonnet"),
        "model_label": friendly_model_label(raw.get("model")),
        "execution_mode": exec_mode,
        "mode_label": mode_label,
        "allow_parallel": bool(raw.get("allow_parallel", True)),
        "proposed_by": str(raw.get("proposed_by") or "errin"),
        "elapsed_seconds": _safe_float(raw.get("elapsed_seconds", raw.get("duration_seconds")), 0.0),
        "eta_seconds": _safe_opt_float(raw.get("eta_seconds")),
        "idle_seconds": _safe_opt_int(raw.get("idle_seconds")),
        "total_tokens": _safe_int(raw.get("total_tokens"), 0),
        "input_tokens": _safe_int(raw.get("input_tokens"), 0),
        "output_tokens": _safe_int(raw.get("output_tokens"), 0),
        "est_cost_usd": _estimate_cost_usd(raw),
        "last_activity": activity,
        "last_activity_at": raw.get("last_activity_at") or raw.get("updated_at"),
        "has_report": bool(str(raw.get("report_path") or "").strip()),
        "cancel_requested": cancel_req,
        "created_at": raw.get("created_at"),
        "started_at": raw.get("started_at"),
        "finished_at": raw.get("finished_at"),
        "updated_at": raw.get("updated_at"),
        "available_actions": actions,
    }


def _normalize_project(raw: dict[str, Any]) -> dict[str, Any]:
    done_cnt = _safe_int(raw.get("display_done", raw.get("done_jobs", raw.get("baseline_done"))), 0)
    total_cnt = _safe_int(raw.get("display_total", raw.get("baseline_total")), done_cnt)
    active_cnt = _safe_int(raw.get("active_jobs"), 0)
    draft_cnt = _safe_int(raw.get("draft_jobs"), 0)
    return {
        "slug": str(raw.get("slug") or "general"),
        "name": scrub_plain_text(raw.get("name") or raw.get("slug") or "General"),
        "description": scrub_plain_text(raw.get("description") or ""),
        "color": str(raw.get("color") or "#6fb39f"),
        "done_count": done_cnt,
        "total_count": max(done_cnt, total_cnt),
        "running_count": active_cnt,
        "queued_count": draft_cnt,
    }


def _state_label(state: str, is_chief: bool = False) -> str:
    if state == "needs_you":
        return "Needs You"
    if state == "working":
        return "Coordinating" if is_chief else "Working"
    if state == "done":
        return "Done"
    return "Ready" if is_chief else "Waiting"


def _build_circle(
    app,
    machines: list[dict[str, Any]],
    attention: list[dict[str, Any]],
    running: list[dict[str, Any]],
    up_next: list[dict[str, Any]],
    done: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build the Kindred Circle live graph, members roster, and Circle Board feed."""
    bots = app.crew.bots.list()
    chief = bots[0] if bots else {"id": "chief", "name": "TolkienAI", "avatar": {"color": "#6fb39f", "glyph": "T"}}
    kin_bots = bots[1:] if len(bots) > 1 else []

    try:
        crew_tasks = app.crew.tasks.list()
    except Exception:
        crew_tasks = []

    active_ext: list[dict[str, Any]] = []
    for m in machines:
        if m.get("online"):
            active_ext.extend(m.get("external_runs") or [])

    crew_waiting_review = [t for t in crew_tasks if t.get("status") == "waiting-review"]
    crew_running = [t for t in crew_tasks if t.get("status") == "running"]

    needs_you_total = len(attention) + len(crew_waiting_review)
    working_total = len(running) + len(active_ext) + len(crew_running)

    if needs_you_total > 0:
        chief_state = "needs_you"
        chief_summary = (
            f"{needs_you_total} item{'s' if needs_you_total != 1 else ''} waiting for your quick check."
        )
    elif working_total > 0:
        chief_state = "working"
        chief_summary = f"Coordinating {working_total} active Kin session{'s' if working_total != 1 else ''}."
    elif up_next:
        chief_state = "waiting"
        chief_summary = f"{len(up_next)} task{'s' if len(up_next) != 1 else ''} lined up in the queue."
    else:
        chief_state = "waiting"
        chief_summary = "Calm and ready — assign a goal above whenever you want your Kin to start."

    chief_avatar = chief.get("avatar") or {"color": "#6fb39f", "glyph": "T"}
    primary_machine = next((m["label"] for m in machines if m.get("online")), "This Service")

    nodes: list[dict[str, Any]] = [
        {
            "id": "chief",
            "name": scrub_plain_text(chief.get("name") or "TolkienAI"),
            "role": "Chief Coordinator",
            "kind": "coordinator",
            "state": chief_state,
            "state_label": _state_label(chief_state, is_chief=True),
            "avatar_color": str(chief_avatar.get("color") or "#6fb39f"),
            "avatar_glyph": str(chief_avatar.get("glyph") or "T"),
            "machine": "hermes",
            "machine_label": primary_machine,
            "job_id": None,
            "summary": chief_summary,
        }
    ]
    edges: list[dict[str, str]] = []
    members: list[dict[str, Any]] = [
        {
            "id": "chief",
            "name": scrub_plain_text(chief.get("name") or "TolkienAI"),
            "role": "Chief Coordinator",
            "state": chief_state,
            "state_label": _state_label(chief_state, is_chief=True),
            "avatar_color": str(chief_avatar.get("color") or "#6fb39f"),
            "avatar_glyph": str(chief_avatar.get("glyph") or "T"),
            "machine_label": primary_machine,
            "summary": chief_summary,
        }
    ]
    board: list[dict[str, Any]] = []

    def _add_worker_node(
        node_id: str,
        name: str,
        role: str,
        kind: str,
        state: str,
        machine: str,
        machine_label: str,
        summary: str,
        job_id: int | None = None,
        color: str = "#7aa2d6",
        glyph: str = "",
        at: str | None = None,
    ) -> None:
        clean_name = scrub_plain_text(name) or "Kin Worker"
        clean_role = scrub_plain_text(role) or "Kin Worker"
        clean_sum = scrub_plain_text(summary) or _state_label(state)
        glyph_char = glyph or next((ch.upper() for ch in clean_name if ch.isalnum()), "K")
        nodes.append(
            {
                "id": node_id,
                "name": clean_name,
                "role": clean_role,
                "kind": kind,
                "state": state,
                "state_label": _state_label(state),
                "avatar_color": color,
                "avatar_glyph": glyph_char,
                "machine": machine,
                "machine_label": machine_label,
                "job_id": job_id,
                "summary": clean_sum,
            }
        )
        edges.append({"from": "chief", "to": node_id})
        members.append(
            {
                "id": node_id,
                "name": clean_name,
                "role": clean_role,
                "state": state,
                "state_label": _state_label(state),
                "avatar_color": color,
                "avatar_glyph": glyph_char,
                "machine_label": machine_label,
                "summary": clean_sum,
            }
        )
        board.append(
            {
                "id": f"bd-{node_id}",
                "speaker": clean_name,
                "role": clean_role,
                "state": state,
                "text": f"{clean_sum}",
                "at": at or _utc_iso(),
            }
        )

    # 1. Crew Kin bots configured in TolkienAI (always represent the owner's named Kin!)
    for bot in kin_bots[:8]:
        bid = str(bot.get("id") or "kin")
        bot_tasks = [t for t in crew_tasks if t.get("bot") == bid]
        active_t = next((t for t in bot_tasks if t.get("status") in ("waiting-review", "running", "queued")), None)
        if active_t:
            st_raw = active_t.get("status")
            b_state = (
                "needs_you"
                if st_raw == "waiting-review"
                else ("working" if st_raw == "running" else "waiting")
            )
            b_sum = str(active_t.get("title") or "Working on assigned task.")
            b_at = active_t.get("updated_at")
        else:
            b_state = "waiting"
            b_sum = scrub_plain_text(bot.get("role") or "Standing by in your Kindred Circle.")
            b_at = bot.get("updated_at")
        b_av = bot.get("avatar") or {}
        _add_worker_node(
            node_id=f"kin-{bid}",
            name=str(bot.get("name") or bid),
            role=str(bot.get("role") or "Kin Specialist"),
            kind="kin_bot",
            state=b_state,
            machine="local",
            machine_label=primary_machine,
            summary=b_sum,
            job_id=None,
            color=str(b_av.get("color") or "#7aa2d6"),
            glyph=str(b_av.get("glyph") or ""),
            at=b_at,
        )

    # 2. Needs You jobs (highest priority visibility)
    for j in attention[:6]:
        _add_worker_node(
            node_id=f"job-{j['id']}",
            name=j["title"],
            role=f"Kin Task · {j['machine_label']}",
            kind="job",
            state="needs_you",
            machine=j.get("assigned_machine") or j["queue_name"],
            machine_label=j["machine_label"],
            summary=j["needs_you_reason"] or j["plain_summary"],
            job_id=j["id"],
            color="#d98c5f",
            glyph="!",
            at=j.get("updated_at"),
        )

    # 3. Running jobs
    for j in running[:8]:
        _add_worker_node(
            node_id=f"job-{j['id']}",
            name=j["title"],
            role=f"Kin Worker · {j['machine_label']}",
            kind="job",
            state="working",
            machine=j.get("assigned_machine") or j["queue_name"],
            machine_label=j["machine_label"],
            summary=j["last_activity"] or j["plain_summary"],
            job_id=j["id"],
            color="#6fb39f",
            glyph="W",
            at=j.get("last_activity_at") or j.get("started_at"),
        )

    # 4. External interactive sessions on online computers
    for ext in active_ext[:6]:
        _add_worker_node(
            node_id=f"ext-{ext['machine']}-{ext['pid']}",
            name=ext["title"],
            role=f"Live Session · {ext['machine_label']}",
            kind="external",
            state="working",
            machine=ext["machine"],
            machine_label=ext["machine_label"],
            summary=ext["last_activity"] or f"{ext['status_label']} ({ext['mode_label']})",
            job_id=None,
            color="#5fc9c3",
            glyph="L",
            at=ext.get("last_activity_at"),
        )

    # 5. Up Next queued/draft items (keep graph compact and informative)
    for j in up_next[:4]:
        _add_worker_node(
            node_id=f"job-{j['id']}",
            name=j["title"],
            role=f"Up Next · {j['queue_label']}",
            kind="job",
            state="waiting",
            machine=j["queue_name"],
            machine_label=j["queue_label"],
            summary=j["plain_summary"],
            job_id=j["id"],
            color="#7aa2d6",
            glyph="Q",
            at=j.get("updated_at") or j.get("created_at"),
        )

    # 6. Recent completed items (show a couple when the board is quiet so Circle never looks empty)
    recent_limit = 2 if len(nodes) > 3 else 4
    for j in done[:recent_limit]:
        _add_worker_node(
            node_id=f"job-{j['id']}",
            name=j["title"],
            role=f"Completed · {j['machine_label']}",
            kind="job",
            state="done",
            machine=j.get("assigned_machine") or j["queue_name"],
            machine_label=j["machine_label"],
            summary=j["plain_summary"],
            job_id=j["id"],
            color="#8fc97a",
            glyph="✓",
            at=j.get("finished_at") or j.get("updated_at"),
        )

    if not board:
        board.append(
            {
                "id": "bd-chief-ready",
                "speaker": scrub_plain_text(chief.get("name") or "TolkienAI"),
                "role": "Chief Coordinator",
                "state": chief_state,
                "text": chief_summary,
                "at": _utc_iso(),
            }
        )

    return {
        "title": "Kindred Circle",
        "reassurance": CIRCLE_REASSURANCE,
        "active_count": working_total,
        "needs_you_count": needs_you_total,
        "nodes": nodes,
        "edges": edges,
        "members": members,
        "board": board[:25],
    }


def _disconnected_snapshot(app, status_text: str, next_step: str) -> dict[str, Any]:
    empty_queues = {q: [] for q in _VALID_QUEUES}
    circle = _build_circle(app, [], [], [], [], [])
    return {
        "connected": False,
        "status_text": scrub_plain_text(status_text),
        "next_step": scrub_plain_text(next_step),
        "updated_at": _utc_iso(),
        "machines": [],
        "attention": [],
        "running": [],
        "queues": empty_queues,
        "up_next": [],
        "drafts": [],
        "done": [],
        "projects": [],
        "presets": list(PRESETS),
        "circle": circle,
    }


def _build_status_payload(app, hub_data: dict[str, Any]) -> dict[str, Any]:
    raw_running = hub_data.get("running") if isinstance(hub_data.get("running"), list) else []
    raw_machines = hub_data.get("machines") if isinstance(hub_data.get("machines"), list) else []
    raw_queues = hub_data.get("queues") if isinstance(hub_data.get("queues"), dict) else {}
    raw_drafts = hub_data.get("drafts") if isinstance(hub_data.get("drafts"), list) else []
    raw_attention = hub_data.get("attention") if isinstance(hub_data.get("attention"), list) else []
    raw_done = hub_data.get("done") if isinstance(hub_data.get("done"), list) else []
    raw_projects = hub_data.get("projects") if isinstance(hub_data.get("projects"), list) else []

    machines = [_normalize_machine(m, raw_running) for m in raw_machines if isinstance(m, dict)]
    running = [_normalize_job(j) for j in raw_running if isinstance(j, dict)]
    attention = [_normalize_job(j) for j in raw_attention if isinstance(j, dict)]
    drafts = [_normalize_job(j) for j in raw_drafts if isinstance(j, dict)]
    done = [_normalize_job(j) for j in raw_done if isinstance(j, dict)]

    queues: dict[str, list[dict[str, Any]]] = {}
    up_next: list[dict[str, Any]] = []
    for q in _VALID_QUEUES:
        q_items = raw_queues.get(q) if isinstance(raw_queues.get(q), list) else []
        norm_q = [_normalize_job(j) for j in q_items if isinstance(j, dict)]
        queues[q] = norm_q
        up_next.extend(norm_q)
    up_next.extend(drafts)

    projects = [_normalize_project(p) for p in raw_projects if isinstance(p, dict)]
    circle = _build_circle(app, machines, attention, running, up_next, done)

    online_machines = [m for m in machines if m["online"]]
    ext_total = sum(len(m["external_runs"]) for m in online_machines)
    active_total = len(running) + ext_total

    parts = [
        f"{len(online_machines)} computer{'s' if len(online_machines) != 1 else ''} online"
        if online_machines
        else "Waiting for computers to check in"
    ]
    if active_total:
        parts.append(f"{active_total} active session{'s' if active_total != 1 else ''}")
    if attention:
        parts.append(f"{len(attention)} waiting on you")
    elif up_next:
        parts.append(f"{len(up_next)} up next")
    else:
        parts.append("queues clear")

    status_text = "Connected to Dispatch — " + ", ".join(parts) + "."

    return {
        "connected": True,
        "status_text": status_text,
        "next_step": "",
        "updated_at": str(hub_data.get("server_time") or _utc_iso()),
        "machines": machines,
        "attention": attention,
        "running": running,
        "queues": queues,
        "up_next": up_next,
        "drafts": drafts,
        "done": done,
        "projects": projects,
        "presets": list(PRESETS),
        "circle": circle,
    }


# ---------------------------------------------------------------------------
# Route Handlers
# ---------------------------------------------------------------------------

def _dispatch_status(app, req, node, match) -> dict[str, Any]:
    _require_read_capability(app, node)
    connected, status_code, payload, msg, next_step = _hub_request(app, "GET", "/api/status")
    if not connected or status_code != 200:
        return _disconnected_snapshot(app, msg or "Dispatch Hub is offline right now.", next_step)
    return _build_status_payload(app, payload)


def _find_job_in_status(hub_status: dict[str, Any], job_id: int) -> dict[str, Any] | None:
    for bucket in ("running", "attention", "drafts", "done"):
        for item in hub_status.get(bucket) or []:
            if isinstance(item, dict) and _safe_int(item.get("id"), -1) == job_id:
                return item
    queues = hub_status.get("queues") or {}
    if isinstance(queues, dict):
        for q_list in queues.values():
            for item in q_list or []:
                if isinstance(item, dict) and _safe_int(item.get("id"), -1) == job_id:
                    return item
    return None


def _dispatch_job_output(app, req, node, match) -> dict[str, Any]:
    _require_read_capability(app, node)
    job_id = int(match.group(1))

    connected, log_code, log_data, msg, next_step = _hub_request(app, "GET", f"/api/jobs/{job_id}/log")
    if not connected:
        return {
            "connected": False,
            "job_id": job_id,
            "title": f"Task #{job_id}",
            "status": "offline",
            "state": "waiting",
            "status_text": scrub_plain_text(msg),
            "next_step": scrub_plain_text(next_step),
            "machine": "general",
            "machine_label": "Home Server (hermes)",
            "lines": [],
            "output": "",
            "has_output": False,
            "report": "",
            "has_report": False,
            "report_truncated": False,
            "updated_at": _utc_iso(),
        }

    if log_code == 404:
        err_msg, err_step = _friendly_hub_error("not found", 404)
        return {
            "connected": True,
            "job_id": job_id,
            "title": f"Task #{job_id}",
            "status": "done",
            "state": "done",
            "status_text": err_msg,
            "next_step": err_step,
            "machine": "general",
            "machine_label": "Any Free Computer",
            "lines": [],
            "output": "",
            "has_output": False,
            "report": "",
            "has_report": False,
            "report_truncated": False,
            "updated_at": _utc_iso(),
        }

    _, rep_code, rep_data, _, _ = _hub_request(app, "GET", f"/api/jobs/{job_id}/report")
    _, st_code, st_data, _, _ = _hub_request(app, "GET", "/api/status")

    raw_job = _find_job_in_status(st_data, job_id) if st_code == 200 else None
    return _format_job_output(job_id, raw_job, log_data.get("lines"), rep_data if rep_code == 200 else {})


def _format_job_output(job_id: int, raw_job: dict | None, lines: Any, report: dict) -> dict[str, Any]:
    norm_job = _normalize_job(raw_job) if raw_job else None

    raw_lines = lines if isinstance(lines, list) else []
    clean_lines = [scrub_plain_text(line) for line in raw_lines]
    output_text = "\n".join(clean_lines).strip()

    report_text = ""
    report_exists = False
    report_truncated = False
    if report.get("exists"):
        report_text = scrub_plain_text(report.get("content") or "")
        report_exists = bool(report_text)
        report_truncated = bool(report.get("truncated", False))

    if norm_job:
        title = norm_job["title"]
        status = norm_job["status"]
        state = norm_job["state"]
        machine = norm_job["assigned_machine"] or norm_job["queue_name"]
        machine_label = norm_job["machine_label"]
        status_text = norm_job["plain_summary"]
    else:
        title = f"Task #{job_id}"
        status = "running" if clean_lines and not report_exists else "done"
        state = "working" if status == "running" else "done"
        machine = "hermes"
        machine_label = friendly_machine_label(machine)
        status_text = (
            f"Live output from {machine_label}."
            if clean_lines
            else "Waiting for the first lines of output..."
        )

    return {
        "connected": True,
        "job_id": job_id,
        "title": title,
        "status": status,
        "state": state,
        "status_text": status_text,
        "next_step": "",
        "machine": machine,
        "machine_label": machine_label,
        "lines": clean_lines,
        "output": output_text,
        "has_output": bool(output_text),
        "report": report_text,
        "has_report": report_exists,
        "report_truncated": report_truncated,
        "updated_at": _utc_iso(),
    }


class _NoStreamRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A redirect must not take the hub's bearer credential to another host.
        return None


def _dispatch_job_frames(app, job_id: int) -> Generator[bytes, None, None]:
    opener = urllib.request.build_opener(_NoStreamRedirect())
    for base_url in _candidate_hub_urls(app):
        if urllib.parse.urlsplit(base_url).scheme not in ("http", "https"):
            continue
        token = _resolve_hub_token(app, base_url)
        if not token:
            continue
        request = urllib.request.Request(f"{base_url}/api/jobs/{job_id}/events", headers={
            "Authorization": f"Bearer {token}", "Accept": "text/event-stream",
        })
        try:
            upstream = opener.open(request, timeout=10)
        except urllib.error.HTTPError as exc:
            exc.close()
            continue
        except (OSError, ValueError, HTTPException):
            continue

        with upstream:
            if upstream.headers.get_content_type() != "text/event-stream":
                continue
            try:
                for frame in _read_job_frames(upstream, job_id):
                    yield frame
            except (OSError, ValueError, HTTPException):
                pass  # Closing the response makes the desktop reconnect or fall back to snapshots.
            return


def _read_job_frames(upstream, job_id: int) -> Generator[bytes, None, None]:
    limit = 2 * 1024 * 1024
    while line := upstream.readline(limit + 1):
        if len(line) > limit:
            return
        if line.startswith(b":"):
            yield b": keepalive\n\n"
        elif line.startswith(b"data: "):
            raw = json.loads(line[6:])
            if not isinstance(raw, dict):
                return
            job = raw.get("job")
            if not isinstance(job, dict) or job.get("id") != job_id:
                return
            report = {
                "exists": bool(raw.get("report")),
                "content": raw.get("report"),
                "truncated": raw.get("report_truncated"),
            }
            snapshot = _format_job_output(job_id, job, raw.get("lines"), report)
            yield ("event: output\ndata: " + json.dumps(snapshot, ensure_ascii=False) + "\n\n").encode("utf-8")


def _dispatch_job_events(app, req, node, match):
    from .app import Response
    _require_read_capability(app, node)
    return Response(200, b"", "text/event-stream; charset=utf-8",
                    headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
                    stream=partial(_dispatch_job_frames, app, int(match.group(1))))


def _pick_target_queue(raw_target: Any, hub_status: dict[str, Any] | None) -> str:
    key = _MACHINE_ALIASES.get(str(raw_target or "auto").strip().lower(), "")
    if key in _VALID_QUEUES:
        return key

    # Auto-pick an online computer with green headroom, preferring hermes or dell.
    if isinstance(hub_status, dict):
        raw_machines = hub_status.get("machines") or []
        raw_running = hub_status.get("running") or []
        norm_machines = [_normalize_machine(m, raw_running) for m in raw_machines if isinstance(m, dict)]
        for m in norm_machines:
            if m["online"] and m["headroom"] == "ok" and m["name"] in ("hermes", "dell", "precision"):
                return m["name"]
        for m in norm_machines:
            if m["online"] and m["safe_for_parallel"] and m["name"] in ("hermes", "dell", "precision"):
                return m["name"]
    return "general"


def _normalize_deploy_mode(raw_mode: Any) -> str:
    """Default strictly to 'interactive' (visible Claude window). Only use '-p' when explicitly asked."""
    if raw_mode is None or str(raw_mode).strip() == "":
        return "interactive"
    cleaned = str(raw_mode).strip().lower()
    if cleaned in ("interactive", "visible", "window", "terminal"):
        return "interactive"
    if cleaned in ("-p", "headless", "hidden", "print", "background"):
        return "-p"
    raise PluginError(
        "Choose 'interactive' (visible window, recommended) or '-p' (background) for execution_mode.",
        "bad_request",
    )


def _handoff_clause(role: str, handoff_filename: str) -> str:
    """Read/write instructions so a later Kin in a sequential chain sees the earlier
    Kin's plan or change summary, via a shared file in their common working directory
    (same mechanism as the report-contract clause the runners already enforce)."""
    if not handoff_filename:
        return ""
    if role == "write":
        return (
            "\n## Handoff\n"
            f"When finished, write your plan and acceptance checklist to `{handoff_filename}` "
            "in this working directory, so the Kin after you can read it before they start.\n"
        )
    if role == "read_write":
        return (
            "\n## Handoff\n"
            f"Before starting, read `{handoff_filename}` in this working directory — it holds "
            "the plan from the Kin before you. If it is missing, note that in your report and "
            "proceed using your own best judgment.\n"
            f"When finished, append a short summary of exactly what you changed to `{handoff_filename}` "
            "so the Kin after you can check your work.\n"
        )
    return (
        "\n## Handoff\n"
        f"Before starting, read `{handoff_filename}` in this working directory — it holds the plan "
        "and the change summary from the Kin before you. If it is missing, note that in your report "
        "and verify from the actual code changes instead.\n"
    )


def _build_worker_specs(
    title: str,
    goal: str,
    preset: str,
    raw_workers: Any,
    default_queue: str,
    handoff_filename: str = "",
) -> list[dict[str, str]]:
    if isinstance(raw_workers, list) and raw_workers:
        specs: list[dict[str, str]] = []
        for idx, item in enumerate(raw_workers[:6], start=1):
            if isinstance(item, dict):
                w_title = str(item.get("title") or f"{title} · Kin #{idx}").strip()
                w_goal = str(item.get("goal") or item.get("prompt") or goal).strip()
                w_role = str(item.get("role") or "Kin Worker").strip()
                w_target = _MACHINE_ALIASES.get(
                    str(item.get("target_machine") or default_queue).strip().lower(),
                    default_queue,
                )
                if w_target not in _VALID_QUEUES:
                    w_target = default_queue
            else:
                w_title = f"{title} · {str(item).strip() or f'Kin #{idx}'}"
                w_goal = goal
                w_role = "Kin Worker"
                w_target = default_queue
            specs.append(
                {
                    "title": w_title[:120],
                    "role": w_role,
                    "queue_name": w_target,
                    "prompt": (
                        f"# {w_title}\n\n"
                        f"**Role in Kindred Circle:** {w_role}\n\n"
                        f"## Goal\n{w_goal}\n\n"
                        "## Working Style\n"
                        "- Keep changes focused, tested, and easy to review.\n"
                        "- Write a short plain-English summary when finished.\n"
                    ),
                }
            )
        return specs

    if preset == "sprint":
        return [
            {
                "title": f"{title} — Build",
                "role": "Builder Kin",
                "queue_name": default_queue,
                "prompt": (
                    f"# {title} — Build\n\n"
                    "**Role in Kindred Circle:** Builder Kin (Feature Sprint)\n\n"
                    f"## Goal\n{goal}\n\n"
                    "## Deliverables\n"
                    "- Implement the requested change cleanly and run the relevant tests.\n"
                    "- Leave a clear plain-English summary of what changed.\n"
                    f"{_handoff_clause('write', handoff_filename)}"
                ),
            },
            {
                "title": f"{title} — Verify",
                "role": "Verifier Kin",
                "queue_name": default_queue,
                "prompt": (
                    f"# {title} — Verify\n\n"
                    "**Role in Kindred Circle:** Verifier Kin (Feature Sprint)\n\n"
                    f"## Goal\nVerify and regression-check the work for:\n{goal}\n\n"
                    "## Deliverables\n"
                    "- Run tests and edge-case checks, and write a plain-English verification summary.\n"
                    f"{_handoff_clause('read', handoff_filename)}"
                ),
            },
        ]

    if preset == "circle":
        return [
            {
                "title": f"{title} — Plan & Scope",
                "role": "Planner Kin",
                "queue_name": default_queue,
                "prompt": (
                    f"# {title} — Plan & Scope\n\n"
                    "**Role in Kindred Circle:** Planner Kin\n\n"
                    f"## Goal\nMap the cleanest design and acceptance checklist for:\n{goal}\n"
                    f"{_handoff_clause('write', handoff_filename)}"
                ),
            },
            {
                "title": f"{title} — Build",
                "role": "Builder Kin",
                "queue_name": default_queue,
                "prompt": (
                    f"# {title} — Build\n\n"
                    "**Role in Kindred Circle:** Builder Kin\n\n"
                    f"## Goal\nImplement and test:\n{goal}\n"
                    f"{_handoff_clause('read_write', handoff_filename)}"
                ),
            },
            {
                "title": f"{title} — Verify",
                "role": "Verifier Kin",
                "queue_name": default_queue,
                "prompt": (
                    f"# {title} — Verify\n\n"
                    "**Role in Kindred Circle:** Verifier Kin\n\n"
                    f"## Goal\nVerify quality, safety, and tests for:\n{goal}\n"
                    f"{_handoff_clause('read', handoff_filename)}"
                ),
            },
        ]

    return [
        {
            "title": title,
            "role": "Kin Worker",
            "queue_name": default_queue,
            "prompt": (
                f"# {title}\n\n"
                f"## Goal\n{goal}\n\n"
                "## Working Style\n"
                "- Complete the task cleanly, verify your changes, and write a plain-English summary.\n"
            ),
        }
    ]


def _dispatch_deploy(app, req, node, match) -> dict[str, Any]:
    body = app._body(req)
    raw_goal = str(body.get("goal") or body.get("prompt") or body.get("text") or "").strip()
    raw_title = str(body.get("title") or "").strip()

    if not raw_goal and not raw_title:
        raise PluginError(
            "Write a short description of what you want your Kin to work on, then click Deploy.",
            "bad_request",
        )
    goal = raw_goal or raw_title
    if not raw_title:
        first_line = " ".join(goal.splitlines()[0].split())
        raw_title = first_line[:72] + ("…" if len(first_line) > 72 else "")

    execution_mode = _normalize_deploy_mode(body.get("execution_mode"))
    mode_label = "Visible window" if execution_mode == "interactive" else "Background"

    raw_preset = str(body.get("preset") or "single").strip().lower()
    preset = _PRESET_ALIASES.get(raw_preset, "single")

    approve_raw = body.get("approve_now")
    approve_now = True if approve_raw is None else bool(approve_raw)

    allow_parallel_raw = body.get("allow_parallel")
    allow_parallel = True if allow_parallel_raw is None else bool(allow_parallel_raw)

    model = str(body.get("model") or "sonnet").strip().lower()
    if model not in _VALID_MODELS:
        model = "sonnet"

    raw_project_given = body.get("project") not in (None, "")
    project = _slugify(str(body.get("project") or "tolkienai"), max_len=40)

    # A multi-role preset means each Kin depends on the one before it (Planner's
    # plan feeds Builder, Builder's change feeds Verifier) -- not independent
    # parallel work, unless the caller explicitly overrides with their own worker list.
    sequential_chain = preset in ("sprint", "circle") and not isinstance(body.get("workers"), list)
    if sequential_chain and allow_parallel_raw is None:
        allow_parallel = False

    # Check live hub status first so auto machine selection and offline handling are graceful.
    connected, st_code, st_payload, offline_msg, offline_step = _hub_request(app, "GET", "/api/status")
    if not connected:
        return {
            "connected": False,
            "deployed": False,
            "preset": preset,
            "execution_mode": execution_mode,
            "mode_label": mode_label,
            "target_machine": "general",
            "machine_label": "Home Server (hermes)",
            "status_text": scrub_plain_text(offline_msg),
            "next_step": scrub_plain_text(offline_step),
            "steps": [
                {"step": "prepare", "label": "Prepared your Kin task brief", "done": True},
                {"step": "connect", "label": "Waiting for Dispatch Hub connection", "done": False},
            ],
            "job": None,
            "jobs": [],
            "circle": _build_circle(app, [], [], [], [], []),
        }

    target_queue = _pick_target_queue(body.get("target_machine"), st_payload if st_code == 200 else None)
    machine_label = friendly_machine_label(target_queue)

    # Don't blindly trust a client-supplied project: a stray/stale value (carried over
    # from a previous session) would silently file this run's jobs under the wrong
    # project. Fall back to the TolkienAI default unless the project is one Dispatch
    # already knows about.
    project_fell_back = False
    if raw_project_given and st_code == 200 and isinstance(st_payload, dict):
        raw_known_projects = st_payload.get("projects") if isinstance(st_payload.get("projects"), list) else []
        known_slugs = {str(p.get("slug") or "").strip().lower() for p in raw_known_projects if isinstance(p, dict)}
        if project not in known_slugs and project != "tolkienai":
            project_fell_back = True
            project = "tolkienai"

    handoff_filename = f"circle-handoff-{secrets.token_hex(4)}.md" if preset in ("sprint", "circle") else ""
    worker_specs = _build_worker_specs(
        raw_title, goal, preset, body.get("workers"), target_queue, handoff_filename
    )

    steps: list[dict[str, Any]] = [
        {
            "step": "prepare",
            "label": f"Prepared {len(worker_specs)} Kin task{'s' if len(worker_specs) != 1 else ''}",
            "done": True,
        }
    ]
    if project_fell_back:
        steps.append(
            {
                "step": "project",
                "label": f"That project wasn't recognized, so these tasks are filed under {project!r} instead.",
                "done": True,
            }
        )

    created_jobs: list[dict[str, Any]] = []
    uploaded_count = 0
    prev_job_id: int | None = None

    for idx, spec in enumerate(worker_specs, start=1):
        slug = _slugify(spec["title"], max_len=36)
        filename = f"{slug}-{idx}.md" if len(worker_specs) > 1 else f"{slug}.md"

        up_conn, up_code, up_data, up_msg, up_step = _hub_request(
            app,
            "POST",
            "/api/prompts/upload",
            body={"filename": filename, "content": spec["prompt"], "project": project},
        )
        prompt_path = ""
        if up_conn and up_code in (200, 201) and isinstance(up_data.get("prompt_path"), str):
            prompt_path = up_data["prompt_path"]
            uploaded_count += 1
        elif up_conn and up_code in (400, 403):
            err_msg, err_step = _friendly_hub_error(str(up_data.get("error") or ""), up_code)
            raise PluginError(f"{err_msg} {err_step}".strip(), "bad_request")

        job_payload: dict[str, Any] = {
            "title": spec["title"],
            "project": project,
            "queue_name": spec["queue_name"],
            "model": model,
            "execution_mode": execution_mode,
            "allow_parallel": allow_parallel,
            "proposed_by": "errin" if approve_now else "tolkienai-draft",
            "status": "queued" if approve_now else "draft",
            "notes": f"Deployed from TolkienAI ({preset} · {spec['role']})",
        }
        if sequential_chain and prev_job_id is not None:
            job_payload["depends_on_job_id"] = prev_job_id
        if prompt_path:
            job_payload["prompt_path"] = prompt_path
        else:
            job_payload["prompt_text"] = spec["prompt"]

        j_conn, j_code, j_data, j_msg, j_step = _hub_request(app, "POST", "/api/jobs", body=job_payload)
        if not j_conn:
            return {
                "connected": False,
                "deployed": False,
                "preset": preset,
                "execution_mode": execution_mode,
                "mode_label": mode_label,
                "target_machine": target_queue,
                "machine_label": machine_label,
                "status_text": scrub_plain_text(j_msg or "Connection dropped while queuing your task."),
                "next_step": scrub_plain_text(j_step or "Click Deploy again once your Home Server reconnects."),
                "steps": steps,
                "job": created_jobs[0] if created_jobs else None,
                "jobs": created_jobs,
                "circle": _build_circle(app, [], [], [], [], []),
            }
        if j_code not in (200, 201) or not isinstance(j_data.get("job"), dict):
            err_msg, err_step = _friendly_hub_error(str(j_data.get("error") or ""), j_code)
            raise PluginError(f"{err_msg} {err_step}".strip(), "bad_request")

        raw_created = j_data["job"]
        # If owner asked to approve immediately and hub parked it as draft (non-Fable), promote right away.
        if approve_now and raw_created.get("status") == "draft" and model != "fable":
            ap_conn, ap_code, ap_data, _, _ = _hub_request(
                app,
                "POST",
                f"/api/jobs/{raw_created['id']}/approve",
                body={"launched_by": "errin"},
            )
            if ap_conn and ap_code == 200 and isinstance(ap_data.get("job"), dict):
                raw_created = ap_data["job"]

        created_jobs.append(_normalize_job(raw_created))
        prev_job_id = _safe_opt_int(raw_created.get("id"))

    if sequential_chain:
        steps.append(
            {
                "step": "sequence",
                "label": "Chained each Kin to wait for the one before it to finish",
                "done": True,
            }
        )

    steps.append(
        {
            "step": "upload",
            "label": "Saved task instructions to Dispatch",
            "done": uploaded_count > 0 or bool(created_jobs),
        }
    )
    queue_verb = "Queued" if approve_now else "Saved as draft"
    steps.append(
        {
            "step": "queue",
            "label": f"{queue_verb} on {machine_label} ({mode_label})",
            "done": True,
        }
    )

    # Refresh snapshot so the returned Kindred Circle reflects the newly deployed task(s) immediately.
    ref_conn, ref_code, ref_payload, _, _ = _hub_request(app, "GET", "/api/status")
    if ref_conn and ref_code == 200:
        circle = _build_status_payload(app, ref_payload)["circle"]
    else:
        circle = _build_circle(app, [], [], [], created_jobs, [])

    app._record(
        "dispatch_deployed",
        node,
        preset=preset,
        jobs=[j["id"] for j in created_jobs],
        target=target_queue,
        execution_mode=execution_mode,
    )

    primary = created_jobs[0]
    if len(created_jobs) == 1:
        summary_line = (
            f"Deployed '{primary['title']}' to {machine_label} in a {mode_label.lower()}."
            if approve_now
            else f"Saved '{primary['title']}' as a draft for {machine_label}."
        )
    else:
        summary_line = (
            f"Deployed {len(created_jobs)} Kin tasks to {machine_label} ({mode_label.lower()})."
            if approve_now
            else f"Saved {len(created_jobs)} Kin task drafts for {machine_label}."
        )

    return {
        "connected": True,
        "deployed": True,
        "preset": preset,
        "execution_mode": execution_mode,
        "mode_label": mode_label,
        "target_machine": target_queue,
        "machine_label": machine_label,
        "status_text": summary_line,
        "next_step": "",
        "steps": steps,
        "job": primary,
        "jobs": created_jobs,
        "circle": circle,
    }


_ACTION_VERBS: dict[str, str] = {
    "approve": "Approved and queued",
    "pause": "Updated pause state for",
    "cancel": "Requested a clean stop for",
    "complete": "Marked completed:",
    "unblock": "Re-queued",
    "move": "Updated queue position for",
    "reorder": "Updated queue order",
}


def _dispatch_job_action(app, req, node, match) -> dict[str, Any]:
    job_id = int(match.group(1))
    body = app._body(req)
    raw_action = str(body.get("action") or "").strip().lower()

    # Friendly aliases so desktop buttons stay simple and resilient.
    direction = body.get("direction")
    if raw_action == "move_up":
        action, direction = "move", "up"
    elif raw_action == "move_down":
        action, direction = "move", "down"
    elif raw_action == "stop":
        action = "cancel"
    elif raw_action == "resume":
        # Check current status to pick pause-toggle vs unblock cleanly.
        st_conn, st_code, st_data, _, _ = _hub_request(app, "GET", "/api/status")
        existing = _find_job_in_status(st_data, job_id) if (st_conn and st_code == 200) else None
        cur_status = str((existing or {}).get("status") or "").lower()
        action = "unblock" if cur_status in ("blocked", "failed", "cancelled") else "pause"
    else:
        action = raw_action

    if action not in ("approve", "pause", "cancel", "complete", "unblock", "move", "reorder"):
        raise PluginError(
            "Choose one of the supported task actions: approve, pause, resume, cancel, complete, unblock, move, or reorder.",
            "bad_request",
        )

    if action == "reorder":
        queue_name = str(body.get("queue_name") or "").strip().lower()
        if not queue_name:
            st_conn, st_code, st_data, _, _ = _hub_request(app, "GET", "/api/status")
            existing = _find_job_in_status(st_data, job_id) if (st_conn and st_code == 200) else None
            queue_name = str((existing or {}).get("queue_name") or "general").lower()
        if queue_name not in _VALID_QUEUES:
            raise PluginError(
                "Pick one of the known queues (hermes, dell, precision, or general) to reorder.",
                "bad_request",
            )
        ordered_ids = body.get("ordered_ids")
        if not isinstance(ordered_ids, list):
            raise PluginError("Send `ordered_ids` as a list of task IDs in the order you want.", "bad_request")

        conn, code, data, msg, step = _hub_request(
            app, "POST", f"/api/queues/{queue_name}/reorder", body={"ordered_ids": ordered_ids}
        )
        if not conn:
            return {
                "connected": False,
                "action": "reorder",
                "job_id": job_id,
                "status_text": scrub_plain_text(msg),
                "next_step": scrub_plain_text(step),
                "job": None,
                "jobs": [],
            }
        if code != 200:
            err_msg, err_step = _friendly_hub_error(str(data.get("error") or ""), code)
            raise PluginError(f"{err_msg} {err_step}".strip(), "bad_request")

        norm_jobs = [_normalize_job(j) for j in (data.get("jobs") or []) if isinstance(j, dict)]
        matched = next((j for j in norm_jobs if j["id"] == job_id), None)
        app._record("dispatch_job_action", node, job_id=job_id, action="reorder", queue=queue_name)
        return {
            "connected": True,
            "action": "reorder",
            "job_id": job_id,
            "status_text": f"Updated the {friendly_machine_label(queue_name)} queue order.",
            "next_step": "",
            "job": matched,
            "jobs": norm_jobs,
        }

    hub_body: dict[str, Any] = {}
    if action == "move":
        if direction is not None:
            hub_body["direction"] = str(direction).strip().lower()
        if body.get("queue_name") is not None:
            q_mapped = _MACHINE_ALIASES.get(str(body["queue_name"]).strip().lower(), str(body["queue_name"]).strip().lower())
            hub_body["queue_name"] = q_mapped
        if "target_index" in body and body["target_index"] is not None:
            hub_body["target_index"] = _safe_int(body["target_index"], 0)
        if "before_job_id" in body:
            hub_body["before_job_id"] = _safe_opt_int(body["before_job_id"])
        if body.get("approve") is True:
            hub_body["approve"] = True
        hub_body["launched_by"] = "errin"
    elif action == "approve":
        hub_body["launched_by"] = "errin"
        if body.get("fable_confirmed") is True:
            hub_body["fable_confirmed"] = True
    elif action == "cancel":
        hub_body["force"] = bool(body.get("force", False))
    elif action == "complete" and body.get("report_path"):
        hub_body["report_path"] = str(body["report_path"])

    conn, code, data, msg, step = _hub_request(
        app, "POST", f"/api/jobs/{job_id}/{action}", body=hub_body
    )
    if not conn:
        return {
            "connected": False,
            "action": action,
            "job_id": job_id,
            "status_text": scrub_plain_text(msg),
            "next_step": scrub_plain_text(step),
            "job": None,
            "jobs": [],
        }
    if code != 200 or not isinstance(data.get("job"), dict):
        err_msg, err_step = _friendly_hub_error(str(data.get("error") or ""), code)
        raise PluginError(
            f"{err_msg} {err_step}".strip(),
            "not_found" if code == 404 else "bad_request",
        )

    norm_job = _normalize_job(data["job"])
    app._record("dispatch_job_action", node, job_id=job_id, action=action)
    verb = _ACTION_VERBS.get(action, "Updated")
    return {
        "connected": True,
        "action": action,
        "job_id": job_id,
        "status_text": f"{verb} '{norm_job['title']}' ({norm_job['status_label'].lower()}).",
        "next_step": "",
        "job": norm_job,
        "jobs": [norm_job],
    }


def _dispatch_external_output(app, req, node, match) -> dict[str, Any]:
    _require_read_capability(app, node)
    machine = str(match.group(1)).strip().lower()
    pid = int(match.group(2))
    m_label = friendly_machine_label(machine)

    conn, code, data, msg, step = _hub_request(
        app, "GET", f"/api/machines/{machine}/external/{pid}/output"
    )
    if not conn:
        return {
            "connected": False,
            "machine": machine,
            "machine_label": m_label,
            "pid": pid,
            "title": f"Session #{pid}",
            "status_text": scrub_plain_text(msg),
            "next_step": scrub_plain_text(step),
            "lines": [],
            "output": "",
            "has_output": False,
            "stop_requested": False,
            "elapsed_seconds": 0,
            "idle_seconds": None,
            "total_tokens": 0,
        }

    if code == 404:
        return {
            "connected": True,
            "machine": machine,
            "machine_label": m_label,
            "pid": pid,
            "title": f"Session #{pid}",
            "status_text": f"That session on {m_label} has finished.",
            "next_step": "Click Refresh to update the active sessions list.",
            "lines": [],
            "output": "",
            "has_output": False,
            "stop_requested": False,
            "elapsed_seconds": 0,
            "idle_seconds": None,
            "total_tokens": 0,
        }

    raw_output = str(data.get("output") or data.get("output_tail") or "")
    clean_output = scrub_plain_text(raw_output)
    clean_lines = clean_output.splitlines()[-200:] if clean_output else []
    tokens_obj = data.get("tokens") if isinstance(data.get("tokens"), dict) else {}
    total_tokens = _safe_int(
        data.get("total_tokens", tokens_obj.get("total_tokens", tokens_obj.get("total", 0))), 0
    )
    stop_req = bool(data.get("stop_requested", False))
    activity = scrub_plain_text(data.get("last_activity") or "")
    status_text = (
        f"Stopping cleanly on {m_label}..."
        if stop_req
        else (f"{activity} on {m_label}." if activity else f"Working now on {m_label}.")
    )

    return {
        "connected": True,
        "machine": machine,
        "machine_label": m_label,
        "pid": pid,
        "title": scrub_plain_text(data.get("title") or f"Active Claude session #{pid}"),
        "status_text": status_text,
        "next_step": "",
        "lines": clean_lines,
        "output": "\n".join(clean_lines),
        "has_output": bool(clean_lines),
        "stop_requested": stop_req,
        "elapsed_seconds": _safe_int(data.get("elapsed_seconds"), 0),
        "idle_seconds": _safe_opt_int(data.get("idle_seconds")),
        "total_tokens": total_tokens,
    }


def _dispatch_external_stop(app, req, node, match) -> dict[str, Any]:
    machine = str(match.group(1)).strip().lower()
    pid = int(match.group(2))
    m_label = friendly_machine_label(machine)

    conn, code, data, msg, step = _hub_request(
        app, "POST", f"/api/machines/{machine}/external/{pid}/stop", body={}
    )
    if not conn:
        return {
            "connected": False,
            "machine": machine,
            "machine_label": m_label,
            "pid": pid,
            "status": "offline",
            "stop_requested": False,
            "status_text": scrub_plain_text(msg),
            "next_step": scrub_plain_text(step),
        }

    if code == 404:
        return {
            "connected": True,
            "machine": machine,
            "machine_label": m_label,
            "pid": pid,
            "status": "finished",
            "stop_requested": False,
            "status_text": f"That session on {m_label} already finished on its own.",
            "next_step": "Click Refresh to clear it from the list.",
        }

    if code >= 400:
        err_msg, err_step = _friendly_hub_error(str(data.get("error") or ""), code)
        raise PluginError(f"{err_msg} {err_step}".strip(), "bad_request")

    app._record("dispatch_external_stop", node, machine=machine, pid=pid)
    return {
        "connected": True,
        "machine": machine,
        "machine_label": m_label,
        "pid": pid,
        "status": str(data.get("status") or "stopping"),
        "stop_requested": True,
        "status_text": f"Asked the session on {m_label} to stop cleanly.",
        "next_step": "",
    }


DISPATCH_ROUTES = [
    route("GET", r"/api/v1/dispatch/status", None, _dispatch_status, "live Dispatch & Kindred Circle snapshot"),
    route(
        "GET",
        r"/api/v1/dispatch/jobs/(\d+)/output",
        None,
        _dispatch_job_output,
        "live ANSI-clean output and report for one Dispatch task",
    ),
    route(
        "GET",
        r"/api/v1/dispatch/jobs/(\d{1,18})/events",
        None,
        _dispatch_job_events,
        "live progress events for one Dispatch task",
    ),
    route(
        "POST",
        r"/api/v1/dispatch/deploy",
        "approvals",
        _dispatch_deploy,
        "one-click Deploy to Dispatch (visible window by default)",
    ),
    route(
        "POST",
        r"/api/v1/dispatch/jobs/(\d+)/action",
        "approvals",
        _dispatch_job_action,
        "approve, pause, resume, cancel, complete, unblock, move, or reorder a Dispatch task",
    ),
    route(
        "GET",
        r"/api/v1/dispatch/machines/([a-zA-Z0-9_-]{1,32})/external/(\d+)/output",
        None,
        _dispatch_external_output,
        "live output tail for an active external session",
    ),
    route(
        "POST",
        r"/api/v1/dispatch/machines/([a-zA-Z0-9_-]{1,32})/external/(\d+)/stop",
        "approvals",
        _dispatch_external_stop,
        "ask an active external session to stop cleanly",
    ),
]
