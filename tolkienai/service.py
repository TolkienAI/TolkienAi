"""The long-running service (systemd user unit `tolkienai.service`).

It keeps the agent alive and answers two read-only questions on
loopback only:
  GET /api/health  — cheap "is the process up" check
  GET /api/status  — brain readiness, policy, and the token counter totals
Neither carries chat text or secrets. A listening port is not proof a brain
works — /api/status reports each brain's readiness separately. The chat doors
(Telegram, web) plug in here in later slices, with their own authentication.
"""

from __future__ import annotations

import json
import os
import signal
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__, logs, paths
from .agent import Agent

log = logs.get("service")


class _Handler(BaseHTTPRequestHandler):
    server_version = "TolkienAI"
    agent: Agent
    started_at: float

    def log_message(self, *args) -> None:  # no access-log noise on stderr
        return

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, indent=2).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/health":
            self._send(200, {"ok": True, "name": "tolkienai", "version": __version__, "pid": os.getpid(),
                             "uptime_s": round(time.time() - self.started_at, 1)})
        elif path == "/api/status":
            try:
                snap = self.agent.ledger.snapshot()
                usage = {"file": str(self.agent.ledger.path), "all_time": snap["all_time"],
                         "since_reset": snap["since_reset"],
                         "sessions": {sid: s["total"] for sid, s in snap["sessions"].items()}}
                self._send(200, {
                    "ok": True, "version": __version__, "pid": os.getpid(),
                    "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(self.started_at)),
                    "brains": self.agent.status(),
                    "default_brain": self.agent.default_brain,
                    "policy": {"command_policy": self.agent.policy.name,
                               "command_execution_enabled": self.agent.policy.enabled,
                               "allowlist_version": self.agent.tools.allowlist.version,
                               "allowlisted_forms": len(self.agent.tools.allowlist.forms),
                               "allowlist_problem": self.agent.tools.allowlist.problem},
                    "tools": [spec.name for spec in self.agent.tools.specs()],
                    "approvals_pending": len(self.agent.tools.approvals.list()),
                    "audit_file": str(self.agent.tools.audit.path),
                    "doors": {k: v.get("enabled", False) for k, v in self.agent.cfg["doors"].items()},
                    "paired_nodes": len(self.agent.cfg["nodes"]["paired"]),
                    "usage": usage})
            except Exception as exc:  # report, do not crash the service
                log.error("status_failed", extra={"error": str(exc)[:300]})
                self._send(500, {"ok": False, "error": "status unavailable; see the log"})
        else:
            self._send(404, {"ok": False, "error": "not found"})


def _watch_builds(cfg: dict, stop: threading.Event) -> None:
    """The scheduled build watcher (Slice B). It looks, verifies, files the
    owner's approval request and lapses what has lapsed. It never merges and
    never relaunches a build: a merge restarts this very service, so it is
    carried out by the process that takes the owner's yes."""
    from .builder.driver import Builder
    interval = max(15.0, float((cfg.get("builder") or {}).get("watch_interval_s", 60)))
    while not stop.wait(interval):
        try:
            Builder(cfg).tick(execute_merges=False)
        except Exception as exc:  # the watcher must never take the service down
            log.error("build_watch_failed", extra={"error": f"{exc.__class__.__name__}: {str(exc)[:300]}"})


def serve() -> int:
    agent = Agent()
    logs.setup_logging(agent.secrets.redact)
    svc = agent.cfg["service"]
    started = time.time()
    handler = type("Handler", (_Handler,), {"agent": agent, "started_at": started})
    httpd = ThreadingHTTPServer((svc["bind"], int(svc["port"])), handler)
    httpd.daemon_threads = True

    snap = agent.ledger.snapshot()
    log.info("service_started", extra={
        "version": __version__, "pid": os.getpid(), "bind": svc["bind"], "port": svc["port"],
        "brains": {n: s["state"] for n, s in agent.status().items()},
        "command_policy": agent.policy.name,
        "secrets_loaded": agent.secrets.loaded, "secret_names": agent.secrets.names(),
        "usage_file": str(agent.ledger.path),
        "all_time_total_tokens": snap["all_time"]["total"]["total_tokens"],
        "all_time_turns": snap["all_time"]["total"]["turns"],
        "sessions": len(snap["sessions"])})

    stop = threading.Event()

    def _stop(signum, _frame) -> None:
        log.info("service_stopping", extra={"signal": signal.Signals(signum).name})
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True)
    thread.start()
    threading.Thread(target=_watch_builds, args=(agent.cfg, stop), daemon=True, name="build-watcher").start()
    heartbeat = float(svc.get("heartbeat_s", 900))
    while not stop.wait(heartbeat):
        log.info("heartbeat", extra={"uptime_s": round(time.time() - started, 1)})
    httpd.shutdown()
    httpd.server_close()
    log.info("service_stopped", extra={"uptime_s": round(time.time() - started, 1)})
    return 0
