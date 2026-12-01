"""The long-running service (Linux: systemd user unit `tolkienai.service`; Windows: the per-user
Scheduled Task `TolkienAI`, see winservice.py).

It keeps the agent alive, runs the build watcher, and owns the one listening
socket. Every request is handed to `tolkienai.web.app.WebApp`, which holds the
routes and their rules (who may call what). What is served:

  GET /api/health        cheap "is the process up" check — no secrets in it
  GET /api/status        brain readiness, policy, the token counter totals
  /  and  /api/v1/...    the web face (Slice 3) and the client API: paired
                         devices only, on this machine and the tailnet only

It also runs the Telegram door (Slice 1), which listens on nothing: it
long-polls Telegram from inside this process (tolkienai/telegram).

When the owner has switched daily backups on, it also makes one a day
(tolkienai/dailybackup.py).

It also runs the crew loop (Crew slice): each free bot's next queued task is
started here, one task at a time per bot.

A listening port is not proof a brain works — /api/status reports each brain's
readiness separately.
"""

from __future__ import annotations

import os
import signal
import threading
import time
import urllib.parse
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__, dailybackup, hostos, logs, paths
from .agent import Agent
from .telegram import start_telegram
from .web.app import MAX_BODY_BYTES, Request, WebApp

log = logs.get("service")


class _Handler(BaseHTTPRequestHandler):
    server_version = "TolkienAI"
    sys_version = ""                     # do not advertise the Python version
    timeout = 30                         # a caller that stops sending is dropped
    app: WebApp

    def log_message(self, *args) -> None:  # no access-log noise on stderr
        return

    def _serve(self) -> None:
        started = time.monotonic()
        parsed = urllib.parse.urlsplit(self.path)
        query = {k: v[-1] for k, v in urllib.parse.parse_qs(parsed.query, keep_blank_values=True).items()}
        headers = {k.lower(): v for k, v in self.headers.items()}
        body = b""
        try:
            length = int(headers.get("content-length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY_BYTES:
            body = b"x" * (MAX_BODY_BYTES + 1)       # the app refuses it as too large; the real body is not read
            self.close_connection = True
        elif length:
            body = self.rfile.read(length)
        response = self.app.handle(Request(method=self.command, path=parsed.path, query=query, headers=headers,
                                           body=body, peer=self.client_address[0]))
        try:
            self.send_response(response.status)
            self.send_header("Content-Type", response.content_type)
            if response.stream is None:
                self.send_header("Content-Length", str(len(response.body)))
            else:
                self.close_connection = True
                self.send_header("Connection", "close")
            for name, value in response.headers.items():
                self.send_header(name, value)
            self.end_headers()
            if response.stream is None:
                self.wfile.write(response.body)
            else:
                with closing(response.stream()) as chunks:
                    for chunk in chunks:
                        self.wfile.write(chunk)
                        self.wfile.flush()
        except OSError:                              # the caller went away; nothing to tell it
            return
        if parsed.path != "/api/health":             # what happened — never what was said
            log.info("http", extra={"method": self.command, "path": parsed.path[:120], "status": response.status,
                                    "ms": int((time.monotonic() - started) * 1000)})

    do_GET = do_POST = do_DELETE = do_PATCH = do_PUT = _serve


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


def _start_daily_backup(agent: Agent, stop: threading.Event) -> threading.Thread | None:
    """The daily backup loop, only when the owner has switched it on (daily_backup.enabled; read at start)."""
    if not dailybackup.settings(agent.cfg)["enabled"]:
        log.info("daily_backup_off")
        return None
    scheduler = dailybackup.Scheduler(agent.cfg, agent.tools.audit.write)
    thread = threading.Thread(target=scheduler.serve, args=(stop,), daemon=True, name="daily-backup")
    thread.start()
    log.info("daily_backup_on", extra={"folder": str(scheduler.folder), "hour": scheduler.settings["hour"],
                                       "keep": scheduler.settings["keep"]})
    return thread


def make_server(agent: Agent, started: float | None = None) -> ThreadingHTTPServer:
    """The listening socket, bound where the config says (loopback or tailnet only)."""
    svc = agent.cfg["service"]
    app = WebApp(agent, started_at=started if started is not None else time.time())
    handler = type("Handler", (_Handler,), {"app": app})
    httpd = ThreadingHTTPServer((svc["bind"], int(svc["port"])), handler)
    httpd.daemon_threads = True
    return httpd


def serve() -> int:
    paths.ensure_home()
    agent = Agent()
    logs.setup_logging(agent.secrets.redact)
    svc = agent.cfg["service"]
    started = time.time()
    httpd = make_server(agent, started)

    stop = threading.Event()
    telegram = start_telegram(agent, stop)       # long-polling out to Telegram; nothing listens for it

    snap = agent.ledger.snapshot()
    log.info("service_started", extra={
        "version": __version__, "pid": os.getpid(), "bind": svc["bind"], "port": svc["port"],
        "brains": {n: s["state"] for n, s in agent.status().items()},
        "command_policy": agent.policy.name, "telegram": telegram,
        "secrets_loaded": agent.secrets.loaded, "secret_names": agent.secrets.names(),
        "usage_file": str(agent.ledger.path),
        "all_time_total_tokens": snap["all_time"]["total"]["total_tokens"],
        "all_time_turns": snap["all_time"]["total"]["turns"],
        "sessions": len(snap["sessions"])})

    def _stop(signum, _frame) -> None:
        log.info("service_stopping", extra={"signal": signal.Signals(signum).name})
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    if hasattr(signal, "SIGBREAK"):         # Windows: Ctrl+Break / the console closing
        signal.signal(signal.SIGBREAK, _stop)
    thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True)
    thread.start()
    if hostos.IS_WINDOWS:
        log.info("builder_off", extra={"why": "the builder is not available on Windows yet (Phase 1)"})
    else:
        threading.Thread(target=_watch_builds, args=(agent.cfg, stop), daemon=True, name="build-watcher").start()
    # The crew loop: starts each free bot's next task and delivers the chief's reports.
    crew = httpd.RequestHandlerClass.app.crew
    crew_stop = threading.Event()
    threading.Thread(target=crew.serve, args=(crew_stop,), daemon=True, name="crew").start()
    # Plugins with a background loop (scheduled jobs, the Discord door): each checks on every pass
    # whether the owner has it switched on, so switching one on or off needs no restart.
    loops = httpd.RequestHandlerClass.app.plugins.start_loops(stop)
    log.info("plugin_loops_started", extra={"plugins": loops})
    _start_daily_backup(agent, stop)
    heartbeat = float(svc.get("heartbeat_s", 900))
    while not stop.wait(heartbeat):
        log.info("heartbeat", extra={"uptime_s": round(time.time() - started, 1)})
    crew_stop.set()
    httpd.shutdown()
    httpd.server_close()
    log.info("service_stopped", extra={"uptime_s": round(time.time() - started, 1)})
    return 0
