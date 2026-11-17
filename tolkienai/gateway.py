"""Connection modes — the Gateways picker's service half (Hermes-parity Phase 3, item 19).

How a client (the desktop app, the phone app, a terminal on another machine) reaches a TolkienAI backend:

  local    the backend on this same machine (http://127.0.0.1:8787). Works offline. The default.
  remote   a TolkienAI backend on another machine, by address. Today that address is the server's
           tailnet address or its `tailscale serve` name — the service only ever listens on loopback
           or the tailnet. LAN-direct and TolkienAI's own relay come with the direct-connect slice;
           they are listed here as planned so the client's picker matches that spec.
  ssh      the client opens an SSH tunnel to the server (key-based only: no passwords, no keyboard
           login, known hosts only) and talks to the backend through it at a local port. With
           --start, the backend is started on the server over the same SSH first.

There is no cloud mode and there never is one in this build: no company's server sits between the
owner and their TolkienAI.

`tolkienai connect …` is the terminal's side of it, and keeps the client's saved connections in
<home>/connections.json (addresses only — never a token).
"""

from __future__ import annotations

import json
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from . import __version__
from .storage import locked, read_json, write_json

DEFAULT_PORT = 8787
SSH_OPTIONS = ("-o", "BatchMode=yes", "-o", "PasswordAuthentication=no", "-o", "KbdInteractiveAuthentication=no",
               "-o", "PreferredAuthentications=publickey", "-o", "StrictHostKeyChecking=yes",
               "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=30")
SERVICE_UNIT = "tolkienai.service"


class GatewayError(Exception):
    pass


def describe(cfg: dict, *, host_name: str | None = None) -> dict:
    """What GET /api/v1/gateway answers: the modes and what a client needs for each."""
    svc = cfg.get("service") or {}
    bind, port = str(svc.get("bind", "127.0.0.1")), int(svc.get("port", DEFAULT_PORT))
    hosts = list(svc.get("allowed_hosts") or [])
    name = host_name or socket.gethostname()
    return {
        "server": {"name": name, "version": __version__, "bind": bind, "port": port},
        "default": "local",
        "modes": [
            {"id": "local", "label": "Local gateway", "available": True,
             "url": f"http://127.0.0.1:{port}", "works_offline": True,
             "about": "The backend on this same machine. The default."},
            {"id": "remote", "label": "Remote gateway", "available": True,
             "addresses": ([f"http://{bind}:{port}"] if bind not in ("127.0.0.1", "::1") else [])
                          + [f"https://{h}" for h in hosts],
             "about": "Another machine's TolkienAI, by address: its tailnet address or its tailscale serve name "
                      "(the service listens only on loopback or the tailnet). Pair once with a code from that "
                      "machine: tolkienai pair --name NAME."},
            {"id": "ssh", "label": "Connect via SSH", "available": True,
             "tunnel": f"ssh -N -L <local-port>:127.0.0.1:{port} <user>@{name}",
             "ssh_options": list(SSH_OPTIONS), "start_backend": f"systemctl --user start {SERVICE_UNIT}",
             "about": "Key-based SSH only (no passwords; known hosts only). The client tunnels a local port to "
                      "the backend; with start, the backend is started over the same SSH first. Nothing is "
                      "opened to the network."},
            {"id": "lan", "label": "LAN-direct", "available": False, "planned": "direct-connect slice",
             "about": "Find and use this server on the home WiFi with no tunnel — not built yet."},
            {"id": "relay", "label": "TolkienAI relay", "available": False, "planned": "direct-connect slice",
             "about": "Reach this server from outside through TolkienAI's own end-to-end-encrypted relay — not "
                      "built yet."},
        ],
        "cloud": None,
    }


def check_health(base_url: str, opener: Callable = urllib.request.urlopen, timeout: float = 8.0) -> dict:
    """GET <base>/api/health — the one call that needs no token."""
    url = base_url.rstrip("/") + "/api/health"
    try:
        with opener(urllib.request.Request(url, headers={"Accept": "application/json"}), timeout=timeout) as answer:
            data = json.loads(answer.read(100_000))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise GatewayError(f"No TolkienAI answered at {base_url}: {getattr(exc, 'reason', exc)}") from None
    if data.get("name") != "tolkienai":
        raise GatewayError(f"Something answered at {base_url}, but it is not TolkienAI.")
    return data


def ssh_tunnel_command(target: str, *, local_port: int, remote_port: int = DEFAULT_PORT) -> list[str]:
    if not target or target.startswith("-") or any(c in target for c in " \t\n'\";|&$`"):
        raise GatewayError("The SSH target is user@host (or a Host name from your ~/.ssh/config).")
    return ["ssh", "-N", *SSH_OPTIONS, "-L", f"127.0.0.1:{local_port}:127.0.0.1:{remote_port}", target]


def ssh_start_command(target: str) -> list[str]:
    ssh_tunnel_command(target, local_port=1)              # same target check
    return ["ssh", *SSH_OPTIONS, target, f"systemctl --user start {SERVICE_UNIT}"]


class Connections:
    """A client's saved connections: name -> {mode, url | ssh target, ports}. Never a token."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def list(self) -> dict:
        return read_json(self.path, None) or {}

    def save(self, name: str, entry: dict) -> dict:
        entry = {k: v for k, v in entry.items() if k in ("mode", "url", "ssh", "local_port", "remote_port")}
        with locked(self.path):
            data = self.list()
            data[name] = {**entry, "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
            write_json(self.path, data)
        return data[name]


def open_tunnel(target: str, *, local_port: int, remote_port: int = DEFAULT_PORT, start: bool = False,
                run=subprocess.run, popen=subprocess.Popen, health=check_health, wait_s: float = 15.0,
                sleep=time.sleep):
    """Start the backend over SSH (if asked), open the tunnel, and wait until TolkienAI answers through it.
    Returns (the ssh process, health). Raises GatewayError with what went wrong."""
    if start:
        done = run(ssh_start_command(target), capture_output=True, timeout=60)
        if done.returncode != 0:
            raise GatewayError("Starting the backend over SSH failed: "
                               + (done.stderr or b"").decode("utf-8", "replace").strip()[:300])
    proc = popen(ssh_tunnel_command(target, local_port=local_port, remote_port=remote_port),
                 stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    deadline = time.monotonic() + wait_s
    last = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            err = (proc.stderr.read() if proc.stderr else b"").decode("utf-8", "replace").strip()
            hint = " (key-based login only: add your key with ssh-copy-id, and ssh to the host once to accept " \
                   "its fingerprint)" if "denied" in err.lower() or "verification" in err.lower() else ""
            raise GatewayError(f"SSH stopped: {err[:300] or 'no reason given'}{hint}")
        try:
            return proc, health(f"http://127.0.0.1:{local_port}")
        except GatewayError as exc:
            last = exc
            sleep(0.5)
    proc.terminate()
    raise GatewayError(f"The tunnel opened but TolkienAI did not answer through it: {last}")
