"""Dispatch in-app bridge tests: status, Kindred Circle graph, one-click deploy,
job actions, external session output/stop, graceful offline fallback, Vault token
resolution, and strict plain-English / zero-IP / Kin-terminology invariants.
"""

from __future__ import annotations

import json
import os
import re
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

from tests.test_slice3 import Rig, TAILNET_PEER
from tolkienai import paths, vault as vault_mod

BANNED_WORD = "sw" + "arm"
IPV4_RE = re.compile(r"(?<!\d)(?:\d{1,3}\.){3}\d{1,3}(?::\d{2,5})?(?!\d)")
PORT_RE = re.compile(r":(?:8790|8787|8444)\b")


class FakeDispatchHub:
    """In-process HTTP stand-in for Tolkien Dispatch Hub on a free loopback port."""

    def __init__(self, expected_token: str = "dispatch-test-secret-token") -> None:
        self.expected_token = expected_token
        self.requests: list[dict[str, Any]] = []
        self.uploads: list[dict[str, Any]] = []
        self.next_job_id = 101
        self.stop_requests: set[tuple[str, int]] = set()
        self.force_draft_on_create = False

        self.machines: list[dict[str, Any]] = [
            {
                "name": "hermes",
                "online": True,
                "status": "busy",
                "current_job_id": 42,
                "metrics": {
                    "cpu_pct": 22.4,
                    "ram_used_gb": 10.5,
                    "ram_total_gb": 31.3,
                    "ram_pct": 33.5,
                    "disk_free_gb": 148.2,
                },
                "external_runs": [
                    {
                        "pid": 18420,
                        "title": f"Audit {BANNED_WORD} board on 203.0.113.10:8790",
                        "model": "sonnet",
                        "workdir": "/home/errin/tolkienai",
                        "elapsed_seconds": 185,
                        "idle_seconds": 4,
                        "last_activity": "Running pytest on 127.0.0.1:8787",
                        "last_activity_at": "2026-11-25T21:04:56Z",
                        "is_headless": False,
                        "stop_requested": False,
                        "tokens": {"total_tokens": 18450},
                        "has_output": True,
                        "output_preview": "\x1b[32m6 passed\x1b[0m on 203.0.113.10:8790",
                    }
                ],
            },
            {
                "name": "dell",
                "online": True,
                "status": "busy",
                "current_job_id": None,
                "metrics": {
                    "cpu_pct": 91.2,
                    "ram_used_gb": 29.0,
                    "ram_total_gb": 32.0,
                    "ram_pct": 90.6,
                    "disk_free_gb": 84.0,
                },
                "external_runs": [],
            },
            {
                "name": "precision",
                "online": False,
                "status": "offline",
                "current_job_id": None,
                "metrics": {},
                "external_runs": [],
            },
        ]

        self.jobs: dict[int, dict[str, Any]] = {
            42: {
                "id": 42,
                "title": f"Polish {BANNED_WORD} timeline card",
                "project": "tolkienai",
                "queue_name": "hermes",
                "assigned_machine": "hermes",
                "position": 0,
                "status": "running",
                "execution_mode": "interactive",
                "model": "sonnet",
                "allow_parallel": True,
                "proposed_by": "errin",
                "elapsed_seconds": 140.0,
                "eta_seconds": 300.0,
                "idle_seconds": 3,
                "input_tokens": 18000,
                "output_tokens": 6500,
                "total_tokens": 24500,
                "cost_usd": 0.1425,
                "last_activity": "Checking UI layout against 203.0.113.10:8790",
                "last_activity_at": "2026-11-25T21:04:55Z",
                "report_path": "",
                "cancel_requested": False,
                "created_at": "2026-11-25T21:02:30Z",
                "started_at": "2026-11-25T21:02:32Z",
                "finished_at": None,
                "updated_at": "2026-11-25T21:04:55Z",
            },
            43: {
                "id": 43,
                "title": "Confirm release notes wording",
                "project": "tolkienai",
                "queue_name": "hermes",
                "assigned_machine": "hermes",
                "position": 0,
                "status": "blocked",
                "execution_mode": "interactive",
                "model": "sonnet",
                "allow_parallel": True,
                "proposed_by": "errin",
                "blocked_reason": f"Waiting for owner sign-off on {BANNED_WORD} copy at 203.0.113.10:8790",
                "total_tokens": 8200,
                "created_at": "2026-11-25T20:50:00Z",
                "updated_at": "2026-11-25T21:03:00Z",
            },
            44: {
                "id": 44,
                "title": "Update Android icons",
                "project": "tolkienai",
                "queue_name": "hermes",
                "position": 1,
                "status": "queued",
                "execution_mode": "interactive",
                "model": "sonnet",
                "allow_parallel": True,
                "proposed_by": "errin",
                "total_tokens": 0,
                "created_at": "2026-11-25T21:00:00Z",
                "updated_at": "2026-11-25T21:00:00Z",
            },
            45: {
                "id": 45,
                "title": "Verify backup export",
                "project": "tolkienai",
                "queue_name": "hermes",
                "position": 2,
                "status": "queued",
                "execution_mode": "interactive",
                "model": "sonnet",
                "allow_parallel": True,
                "proposed_by": "errin",
                "total_tokens": 0,
                "created_at": "2026-11-25T21:01:00Z",
                "updated_at": "2026-11-25T21:01:00Z",
            },
            46: {
                "id": 46,
                "title": "Draft onboarding copy",
                "project": "tolkienai",
                "queue_name": "general",
                "position": 0,
                "status": "draft",
                "execution_mode": "interactive",
                "model": "sonnet",
                "allow_parallel": True,
                "proposed_by": "muse",
                "notes": "Ready when you want to start.",
                "total_tokens": 0,
                "created_at": "2026-11-25T20:40:00Z",
                "updated_at": "2026-11-25T20:40:00Z",
            },
            40: {
                "id": 40,
                "title": "Fix webhook secret redaction",
                "project": "tolkienai",
                "queue_name": "hermes",
                "assigned_machine": "hermes",
                "position": 0,
                "status": "done",
                "execution_mode": "interactive",
                "model": "sonnet",
                "allow_parallel": True,
                "proposed_by": "errin",
                "duration_seconds": 95.0,
                "total_tokens": 31000,
                "report_path": "/home/errin/build-queue/reports/tolkienai/job-40.md",
                "created_at": "2026-11-25T19:00:00Z",
                "finished_at": "2026-11-25T19:02:00Z",
                "updated_at": "2026-11-25T19:02:00Z",
            },
        }

        hub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def _send(self, code: int, payload: dict[str, Any]) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _auth_ok(self) -> bool:
                hdr = self.headers.get("Authorization") or ""
                if hdr != f"Bearer {hub.expected_token}":
                    self._send(401, {"error": "authentication_required"})
                    return False
                return True

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path
                hub.requests.append({"method": "GET", "path": path})
                if path == "/health":
                    self._send(200, {"ok": True})
                    return
                if not self._auth_ok():
                    return
                if path == "/api/status":
                    running = [j for j in hub.jobs.values() if j["status"] == "running"]
                    attention = [j for j in hub.jobs.values() if j["status"] in ("blocked", "failed")]
                    drafts = [j for j in hub.jobs.values() if j["status"] == "draft"]
                    done = [j for j in hub.jobs.values() if j["status"] == "done"]
                    queues = {q: [] for q in ("hermes", "dell", "precision", "general")}
                    for j in sorted(hub.jobs.values(), key=lambda x: (x.get("position", 0), x["id"])):
                        if j["status"] in ("queued", "paused"):
                            queues.setdefault(j["queue_name"], []).append(j)
                    self._send(
                        200,
                        {
                            "server_time": "2026-11-25T21:05:00Z",
                            "machines": hub.machines,
                            "running": running,
                            "queues": queues,
                            "drafts": drafts,
                            "attention": attention,
                            "done": done,
                            "projects": [
                                {
                                    "slug": "tolkienai",
                                    "name": "TolkienAI",
                                    "description": f"Core service + {BANNED_WORD} desktop",
                                    "color": "#6fb39f",
                                    "display_done": 12,
                                    "display_total": 15,
                                    "active_jobs": len(running),
                                    "draft_jobs": len(drafts),
                                }
                            ],
                        },
                    )
                    return

                m_log = re.fullmatch(r"/api/jobs/(\d+)/log", path)
                if m_log:
                    jid = int(m_log.group(1))
                    if jid not in hub.jobs:
                        self._send(404, {"error": "Job not found"})
                        return
                    self._send(
                        200,
                        {
                            "path": f"/home/errin/build-queue/runs/job-{jid}/typescript.log",
                            "exists": True,
                            "lines": [
                                "\x1b[1;36mStarting build step...\x1b[0m",
                                f"Connected to 203.0.113.10:8790 for {BANNED_WORD} sync",
                                "All 14 checks passed.",
                            ],
                        },
                    )
                    return

                m_rep = re.fullmatch(r"/api/jobs/(\d+)/report", path)
                if m_rep:
                    jid = int(m_rep.group(1))
                    if jid not in hub.jobs:
                        self._send(404, {"error": "Job not found"})
                        return
                    has_rep = jid == 40
                    self._send(
                        200,
                        {
                            "path": hub.jobs[jid].get("report_path") or "",
                            "exists": has_rep,
                            "content": "Completed webhook fix on 127.0.0.1:8787 cleanly." if has_rep else "",
                            "truncated": False,
                        },
                    )
                    return

                m_ext = re.fullmatch(r"/api/machines/([a-z0-9_-]+)/external/(\d+)/output", path)
                if m_ext:
                    machine, pid = m_ext.group(1), int(m_ext.group(2))
                    if (machine, pid) == ("hermes", 18420):
                        self._send(
                            200,
                            {
                                "machine": "hermes",
                                "pid": 18420,
                                "title": f"Live {BANNED_WORD} helper",
                                "last_activity": "Running unit tests",
                                "elapsed_seconds": 185,
                                "idle_seconds": 4,
                                "stop_requested": ("hermes", 18420) in hub.stop_requests,
                                "tokens": {"total_tokens": 18450},
                                "output": "\x1b[32mPASS\x1b[0m suite green on 203.0.113.10:8790\nDone.",
                            },
                        )
                    else:
                        self._send(404, {"error": "External run not found"})
                    return

                self._send(404, {"error": "Not found"})

            def do_POST(self) -> None:
                path = urllib.parse.urlparse(self.path).path
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                hub.requests.append({"method": "POST", "path": path, "body": body})
                if not self._auth_ok():
                    return

                if path == "/api/prompts/upload":
                    content = str(body.get("content") or "")
                    if "sk-live-secret1234567890abcdef" in content:
                        self._send(400, {"error": "Prompt content contains a recognized API key or token pattern"})
                        return
                    rel = f"prompts/{body.get('project') or 'general'}/{body.get('filename') or 'task.md'}"
                    full = f"/home/errin/build-queue/{rel}"
                    hub.uploads.append({"filename": body.get("filename"), "content": content, "path": full})
                    self._send(201, {"ok": True, "prompt_path": full, "rel_path": rel})
                    return

                if path == "/api/jobs":
                    jid = hub.next_job_id
                    hub.next_job_id += 1
                    status = "draft" if hub.force_draft_on_create else str(body.get("status") or "queued")
                    if body.get("proposed_by") != "errin":
                        status = "draft"
                    job = {
                        "id": jid,
                        "title": body["title"],
                        "project": body.get("project") or "tolkienai",
                        "queue_name": body.get("queue_name") or "general",
                        "assigned_machine": None,
                        "position": len(hub.jobs),
                        "status": status,
                        "prompt_path": body.get("prompt_path") or "",
                        "execution_mode": body.get("execution_mode") or "interactive",
                        "model": body.get("model") or "sonnet",
                        "allow_parallel": bool(body.get("allow_parallel", True)),
                        "proposed_by": body.get("proposed_by") or "errin",
                        "notes": body.get("notes") or "",
                        "total_tokens": 0,
                        "created_at": "2026-11-25T21:05:01Z",
                        "updated_at": "2026-11-25T21:05:01Z",
                    }
                    hub.jobs[jid] = job
                    self._send(201, {"job": job})
                    return

                m_reorder = re.fullmatch(r"/api/queues/([a-z0-9_-]+)/reorder", path)
                if m_reorder:
                    q_name = m_reorder.group(1)
                    ordered = [int(x) for x in (body.get("ordered_ids") or [])]
                    for pos, jid in enumerate(ordered):
                        if jid in hub.jobs:
                            hub.jobs[jid]["position"] = pos
                    q_jobs = sorted(
                        [
                            j
                            for j in hub.jobs.values()
                            if j["queue_name"] == q_name and j["status"] in ("queued", "paused")
                        ],
                        key=lambda x: x["position"],
                    )
                    self._send(200, {"ok": True, "queue_name": q_name, "jobs": q_jobs})
                    return

                m_act = re.fullmatch(
                    r"/api/jobs/(\d+)/(approve|pause|cancel|complete|unblock|move)", path
                )
                if m_act:
                    jid, act = int(m_act.group(1)), m_act.group(2)
                    if jid not in hub.jobs:
                        self._send(404, {"error": "Job not found"})
                        return
                    job = hub.jobs[jid]
                    if act == "approve":
                        job["status"] = "queued"
                    elif act == "pause":
                        job["status"] = "paused" if job["status"] == "queued" else "queued"
                    elif act == "cancel":
                        if job["status"] == "running":
                            job["cancel_requested"] = True
                        else:
                            job["status"] = "cancelled"
                    elif act == "complete":
                        job["status"] = "done"
                    elif act == "unblock":
                        job["status"] = "queued"
                        job["blocked_reason"] = ""
                    elif act == "move":
                        if body.get("queue_name"):
                            job["queue_name"] = body["queue_name"]
                        if body.get("direction") == "up":
                            job["position"] = max(0, job.get("position", 1) - 1)
                        elif body.get("direction") == "down":
                            job["position"] = job.get("position", 0) + 1
                    self._send(200, {"job": job})
                    return

                m_stop = re.fullmatch(r"/api/machines/([a-z0-9_-]+)/external/(\d+)/stop", path)
                if m_stop:
                    machine, pid = m_stop.group(1), int(m_stop.group(2))
                    if (machine, pid) == ("hermes", 18420):
                        hub.stop_requests.add((machine, pid))
                        self._send(
                            200,
                            {"ok": True, "machine": machine, "pid": pid, "status": "stopping"},
                        )
                    else:
                        self._send(404, {"error": "Active external PID not found"})
                    return

                self._send(404, {"error": "Unknown POST endpoint"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _assert_clean_copy(test: unittest.TestCase, payload: Any, context: str = "") -> None:
    """Recursively verify zero banned terminology and zero raw IPs/ports in any returned string."""
    serialized = json.dumps(payload, ensure_ascii=False)
    test.assertNotIn(BANNED_WORD, serialized.lower(), f"Banned term leaked in {context}: {serialized}")
    test.assertIsNone(IPV4_RE.search(serialized), f"Raw IP leaked in {context}: {serialized}")
    test.assertIsNone(PORT_RE.search(serialized), f"Raw port leaked in {context}: {serialized}")
    test.assertNotIn("Traceback (most recent call last)", serialized, context)


class DispatchApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.hub = FakeDispatchHub()
        self.addCleanup(self.hub.close)
        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "DISPATCH_HUB_URL": self.hub.url,
                "DISPATCH_API_TOKEN": self.hub.expected_token,
                "DISPATCH_IGNORE_SYSTEM_TOKENS": "1",
            },
            clear=False,
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

        self.rig = Rig([])
        self.owner = self.rig.pair("Dell Desktop", platform="windows")
        # Add a named Kin bot on the crew to verify Kindred Circle merges crew + Dispatch state.
        self.rig.call(
            "POST",
            "/api/v1/bots",
            {"name": "Lin", "role": "Service Builder", "tools": []},
        )

    def test_status_snapshot_normalizes_machines_queues_and_kindred_circle(self) -> None:
        resp = self.rig.call("GET", "/api/v1/dispatch/status")
        self.assertEqual(resp.status, 200)
        data = resp.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["connected"])
        _assert_clean_copy(self, data, "GET /api/v1/dispatch/status")

        # Machines: friendly labels + headroom pills (ok / hot / warn) + external runs
        machines = {m["name"]: m for m in data["machines"]}
        self.assertEqual(machines["hermes"]["label"], "Home Server (hermes)")
        self.assertEqual(machines["hermes"]["headroom"], "ok")
        self.assertEqual(machines["hermes"]["headroom_label"], "Safe for parallel")
        self.assertTrue(machines["hermes"]["safe_for_parallel"])
        self.assertEqual(len(machines["hermes"]["external_runs"]), 1)
        ext = machines["hermes"]["external_runs"][0]
        self.assertEqual(ext["mode_label"], "Visible window")
        self.assertIn("6 passed", ext["output_preview"])
        self.assertNotIn("\x1b", ext["output_preview"])

        self.assertEqual(machines["dell"]["label"], "This PC")
        self.assertEqual(machines["dell"]["headroom"], "hot")
        self.assertFalse(machines["dell"]["safe_for_parallel"])

        self.assertEqual(machines["precision"]["label"], "Workstation (Precision)")
        self.assertFalse(machines["precision"]["online"])

        # Verify warn headroom pill when load is moderate (60-84% CPU)
        self.hub.machines[0]["metrics"]["cpu_pct"] = 68.0
        warn_machines = {
            m["name"]: m for m in self.rig.call("GET", "/api/v1/dispatch/status").json()["machines"]
        }
        self.assertEqual(warn_machines["hermes"]["headroom"], "warn")
        self.assertEqual(warn_machines["hermes"]["headroom_label"], "Moderate load")
        self.hub.machines[0]["metrics"]["cpu_pct"] = 22.4

        # Needs You, Running, Queues, Done, Projects
        self.assertEqual(len(data["attention"]), 1)
        self.assertEqual(data["attention"][0]["id"], 43)
        self.assertEqual(data["attention"][0]["state"], "needs_you")
        self.assertTrue(data["attention"][0]["next_action"])

        self.assertEqual(len(data["running"]), 1)
        self.assertEqual(data["running"][0]["id"], 42)
        self.assertEqual(data["running"][0]["mode_label"], "Visible window")
        self.assertAlmostEqual(data["running"][0]["est_cost_usd"], 0.1425, places=4)

        self.assertEqual([j["id"] for j in data["queues"]["hermes"]], [44, 45])
        self.assertEqual(len(data["drafts"]), 1)
        self.assertEqual(len(data["done"]), 1)
        self.assertEqual(data["projects"][0]["done_count"], 12)

        # Kindred Circle live graph
        circle = data["circle"]
        self.assertEqual(circle["title"], "Kindred Circle")
        self.assertEqual(
            circle["reassurance"],
            "Your Kin are working together — you step in only when asked.",
        )
        node_ids = {n["id"] for n in circle["nodes"]}
        self.assertIn("chief", node_ids)
        self.assertIn("kin-lin", node_ids)
        self.assertIn("job-42", node_ids)
        self.assertIn("job-43", node_ids)
        self.assertIn("ext-hermes-18420", node_ids)
        for node in circle["nodes"]:
            self.assertIn(node["state"], {"working", "waiting", "needs_you", "done"})
            self.assertTrue(node["avatar_color"].startswith("#"))
            self.assertTrue(node["avatar_glyph"])
        edge_pairs = {(e["from"], e["to"]) for e in circle["edges"]}
        self.assertIn(("chief", "job-42"), edge_pairs)
        self.assertIn(("chief", "kin-lin"), edge_pairs)
        self.assertTrue(len(circle["members"]) >= 4)
        self.assertTrue(len(circle["board"]) >= 3)

    def test_job_output_strips_ansi_scrubs_ips_and_includes_report(self) -> None:
        out_running = self.rig.call("GET", "/api/v1/dispatch/jobs/42/output").json()
        self.assertTrue(out_running["ok"])
        self.assertTrue(out_running["has_output"])
        self.assertNotIn("\x1b", out_running["output"])
        self.assertIn("Starting build step...", out_running["lines"][0])
        self.assertFalse(out_running["has_report"])
        _assert_clean_copy(self, out_running, "job 42 output")

        out_done = self.rig.call("GET", "/api/v1/dispatch/jobs/40/output").json()
        self.assertTrue(out_done["has_report"])
        self.assertIn("Completed webhook fix", out_done["report"])
        _assert_clean_copy(self, out_done, "job 40 output+report")

    def test_one_click_deploy_defaults_to_interactive_uploads_prompt_and_approves(self) -> None:
        # Even if hub initially parks as draft, approve_now=True promotes it automatically.
        self.hub.force_draft_on_create = True
        resp = self.rig.call(
            "POST",
            "/api/v1/dispatch/deploy",
            {
                "title": "Add Dispatch shortcut",
                "goal": "Wire Ctrl+Shift+D to open the Dispatch tab cleanly.",
                "project": "tolkienai",
                "target_machine": "auto",
            },
        )
        self.assertEqual(resp.status, 200)
        data = resp.json()
        self.assertTrue(data["ok"])
        self.assertTrue(data["deployed"])
        self.assertEqual(data["execution_mode"], "interactive")
        self.assertEqual(data["mode_label"], "Visible window")
        # Auto-picker picks hermes (headroom="ok") rather than dell (headroom="hot") or offline precision.
        self.assertEqual(data["target_machine"], "hermes")
        self.assertEqual(data["job"]["status"], "queued")
        self.assertEqual(data["job"]["execution_mode"], "interactive")
        self.assertEqual(data["job"]["proposed_by"], "errin")
        self.assertEqual(len(self.hub.uploads), 1)
        self.assertTrue(all(s["done"] for s in data["steps"]))
        _assert_clean_copy(self, data, "deploy single")

    def test_deploy_presets_and_explicit_background_mode_and_secret_guard(self) -> None:
        sprint = self.rig.call(
            "POST",
            "/api/v1/dispatch/deploy",
            {
                "goal": "Build and verify dark theme contrast.",
                "preset": "Feature Sprint",
                "target_machine": "dell",
                "approve_now": False,
            },
        ).json()
        self.assertEqual(sprint["preset"], "sprint")
        self.assertEqual(len(sprint["jobs"]), 2)
        self.assertEqual(sprint["jobs"][0]["execution_mode"], "interactive")
        self.assertEqual(sprint["jobs"][0]["status"], "draft")
        _assert_clean_copy(self, sprint, "deploy sprint")

        bg = self.rig.call(
            "POST",
            "/api/v1/dispatch/deploy",
            {
                "goal": "Run quick lint pass.",
                "execution_mode": "-p",
                "target_machine": "hermes",
            },
        ).json()
        self.assertEqual(bg["execution_mode"], "-p")
        self.assertEqual(bg["mode_label"], "Background")

        # Secret content in goal is refused with plain-English explanation + next step.
        refused = self.rig.call(
            "POST",
            "/api/v1/dispatch/deploy",
            {"goal": "Use key sk-live-secret1234567890abcdef to deploy"},
        )
        self.assertEqual(refused.status, 400)
        err_body = refused.json()
        self.assertIn("Settings -> Keys", err_body["error"])
        _assert_clean_copy(self, err_body, "deploy secret refusal")

    def test_circle_preset_chains_kin_and_shares_a_handoff_file(self) -> None:
        resp = self.rig.call(
            "POST",
            "/api/v1/dispatch/deploy",
            {"goal": "Add a settings toggle.", "preset": "circle", "target_machine": "dell"},
        )
        self.assertEqual(resp.status, 200)
        data = resp.json()
        self.assertTrue(data["deployed"])
        self.assertEqual(len(data["jobs"]), 3)
        _assert_clean_copy(self, data, "deploy circle")

        job_posts = [r["body"] for r in self.hub.requests if r["method"] == "POST" and r["path"] == "/api/jobs"]
        self.assertEqual(len(job_posts), 3)
        planner_id, builder_id, verifier_id = (j["id"] for j in data["jobs"])

        # Not independent parallel work: each Kin waits on the one before it, by default.
        self.assertNotIn("depends_on_job_id", job_posts[0])
        self.assertFalse(job_posts[0]["allow_parallel"])
        self.assertEqual(job_posts[1]["depends_on_job_id"], planner_id)
        self.assertFalse(job_posts[1]["allow_parallel"])
        self.assertEqual(job_posts[2]["depends_on_job_id"], builder_id)
        self.assertFalse(job_posts[2]["allow_parallel"])

        # All three share one handoff filename so Builder/Verifier can read the Planner's plan.
        handoff_names = {
            m.group(0)
            for up in self.hub.uploads
            for m in [re.search(r"circle-handoff-[0-9a-f]+\.md", up["content"])]
            if m
        }
        self.assertEqual(len(handoff_names), 1)
        handoff_name = next(iter(handoff_names))
        self.assertIn(handoff_name, self.hub.uploads[0]["content"])  # Planner: write
        self.assertIn(handoff_name, self.hub.uploads[1]["content"])  # Builder: read + write
        self.assertIn(handoff_name, self.hub.uploads[2]["content"])  # Verifier: read

        # An explicit caller override is still respected.
        self.hub.requests.clear()
        self.hub.uploads.clear()
        self.rig.call(
            "POST",
            "/api/v1/dispatch/deploy",
            {"goal": "Add another toggle.", "preset": "circle", "allow_parallel": True},
        )
        job_posts2 = [r["body"] for r in self.hub.requests if r["method"] == "POST" and r["path"] == "/api/jobs"]
        self.assertTrue(all(jp["allow_parallel"] for jp in job_posts2))

    def test_deploy_falls_back_to_known_project_when_given_project_is_unrecognized(self) -> None:
        resp = self.rig.call(
            "POST",
            "/api/v1/dispatch/deploy",
            {"goal": "Run a quick check.", "project": "wristlab"},
        )
        self.assertEqual(resp.status, 200)
        data = resp.json()
        self.assertTrue(data["deployed"])
        job_posts = [r["body"] for r in self.hub.requests if r["method"] == "POST" and r["path"] == "/api/jobs"]
        self.assertEqual(job_posts[0]["project"], "tolkienai")
        self.assertTrue(any(s["step"] == "project" for s in data["steps"]))

        # A recognized project (returned by the hub's own /api/status) passes through untouched.
        self.hub.requests.clear()
        self.rig.call(
            "POST",
            "/api/v1/dispatch/deploy",
            {"goal": "Run a quick check.", "project": "tolkienai"},
        )
        job_posts2 = [r["body"] for r in self.hub.requests if r["method"] == "POST" and r["path"] == "/api/jobs"]
        self.assertEqual(job_posts2[0]["project"], "tolkienai")

    def test_unified_job_actions_cover_approve_pause_move_reorder_unblock_complete_cancel(self) -> None:
        # Approve draft 46
        ap = self.rig.call("POST", "/api/v1/dispatch/jobs/46/action", {"action": "approve"}).json()
        self.assertEqual(ap["job"]["status"], "queued")

        # Pause & resume job 44
        pa = self.rig.call("POST", "/api/v1/dispatch/jobs/44/action", {"action": "pause"}).json()
        self.assertEqual(pa["job"]["status"], "paused")
        re_job = self.rig.call("POST", "/api/v1/dispatch/jobs/44/action", {"action": "resume"}).json()
        self.assertEqual(re_job["job"]["status"], "queued")

        # Move down / move queue
        mv = self.rig.call("POST", "/api/v1/dispatch/jobs/44/action", {"action": "move_down"}).json()
        self.assertGreaterEqual(mv["job"]["position"], 1)

        # Reorder queue
        ro = self.rig.call(
            "POST",
            "/api/v1/dispatch/jobs/45/action",
            {"action": "reorder", "queue_name": "hermes", "ordered_ids": [45, 44]},
        ).json()
        self.assertEqual([j["id"] for j in ro["jobs"]], [45, 44])

        # Unblock blocked job 43, then complete it
        ub = self.rig.call("POST", "/api/v1/dispatch/jobs/43/action", {"action": "unblock"}).json()
        self.assertEqual(ub["job"]["status"], "queued")
        comp = self.rig.call("POST", "/api/v1/dispatch/jobs/43/action", {"action": "complete"}).json()
        self.assertEqual(comp["job"]["status"], "done")

        # Stop running job 42
        st = self.rig.call("POST", "/api/v1/dispatch/jobs/42/action", {"action": "stop"}).json()
        self.assertTrue(st["job"]["cancel_requested"])
        _assert_clean_copy(self, st, "job action stop")

    def test_external_session_output_and_stop_and_missing_pid_graceful(self) -> None:
        out = self.rig.call("GET", "/api/v1/dispatch/machines/hermes/external/18420/output")
        self.assertEqual(out.status, 200)
        out_json = out.json()
        self.assertTrue(out_json["has_output"])
        self.assertIn("PASS suite green", out_json["output"])
        self.assertNotIn("\x1b", out_json["output"])
        _assert_clean_copy(self, out_json, "external output")

        stopped = self.rig.call("POST", "/api/v1/dispatch/machines/hermes/external/18420/stop", {})
        self.assertEqual(stopped.status, 200)
        stop_json = stopped.json()
        self.assertTrue(stop_json["stop_requested"])
        self.assertEqual(stop_json["status"], "stopping")
        _assert_clean_copy(self, stop_json, "external stop")

        # Already-exited PID returns calm 200 status rather than crashing UI
        gone = self.rig.call("POST", "/api/v1/dispatch/machines/hermes/external/99999/stop", {})
        self.assertEqual(gone.status, 200)
        self.assertEqual(gone.json()["status"], "finished")

    def test_disconnected_or_unconfigured_hub_returns_200_with_friendly_fallback(self) -> None:
        with mock.patch.dict(
            os.environ,
            {
                "DISPATCH_HUB_URL": "http://127.0.0.1:1",
                "DISPATCH_API_TOKEN": "some-token",
                "DISPATCH_IGNORE_SYSTEM_TOKENS": "1",
            },
        ):
            offline = self.rig.call("GET", "/api/v1/dispatch/status")
            self.assertEqual(offline.status, 200)
            body = offline.json()
            self.assertTrue(body["ok"])
            self.assertFalse(body["connected"])
            self.assertTrue(body["status_text"])
            self.assertTrue(body["next_step"])
            # Local Kindred Circle still includes Chief + crew Kin bot Lin!
            self.assertIn("kin-lin", {n["id"] for n in body["circle"]["nodes"]})
            _assert_clean_copy(self, body, "offline status")

            deploy_off = self.rig.call(
                "POST", "/api/v1/dispatch/deploy", {"goal": "Try while offline"}
            )
            self.assertEqual(deploy_off.status, 200)
            self.assertFalse(deploy_off.json()["connected"])
            _assert_clean_copy(self, deploy_off.json(), "offline deploy")

        with mock.patch.dict(
            os.environ,
            {"DISPATCH_HUB_URL": self.hub.url, "DISPATCH_API_TOKEN": "", "DISPATCH_IGNORE_SYSTEM_TOKENS": "1"},
        ):
            unconfigured = self.rig.call("GET", "/api/v1/dispatch/status")
            self.assertEqual(unconfigured.status, 200)
            ubody = unconfigured.json()
            self.assertFalse(ubody["connected"])
            self.assertIn("Settings -> Keys", ubody["next_step"])
            _assert_clean_copy(self, ubody, "unconfigured status")

    def test_vault_unlocked_token_and_capability_gates(self) -> None:
        # Remove env token and verify unlocked Vault DISPATCH_API_TOKEN authenticates cleanly!
        old_kdf = dict(vault_mod.KDF)
        vault_mod.KDF.update(n=2**10)
        self.addCleanup(lambda: vault_mod.KDF.update(old_kdf))

        v = self.rig.agent.secrets.vault
        v.create("correct-horse-battery")
        v.set_key("DISPATCH_API_TOKEN", self.hub.expected_token)
        self.addCleanup(v.lock)

        env_without_tok = {k: val for k, val in os.environ.items() if k != "DISPATCH_API_TOKEN"}
        env_without_tok["DISPATCH_HUB_URL"] = self.hub.url
        env_without_tok["DISPATCH_IGNORE_SYSTEM_TOKENS"] = "1"
        with mock.patch.dict(os.environ, env_without_tok, clear=True):
            res = self.rig.call("GET", "/api/v1/dispatch/status").json()
            self.assertTrue(res["connected"])

        # Unauthenticated device -> 401; chat-only device can GET status, refused on POST deploy (needs approvals)
        self.assertEqual(
            self.rig.call("GET", "/api/v1/dispatch/status", token=None, peer=TAILNET_PEER, host="203.0.113.10:8787").status,
            401,
        )
        viewer = self.rig.pair("Viewer Tablet", capabilities=["chat"], use=False)
        self.assertEqual(
            self.rig.call("GET", "/api/v1/dispatch/status", token=viewer["token"]).status,
            200,
        )
        self.assertEqual(
            self.rig.call("POST", "/api/v1/dispatch/deploy", {"goal": "Build x"}, token=viewer["token"]).status,
            403,
        )

    def test_dispatch_source_code_contains_zero_banned_words(self) -> None:
        src = (paths.REPO_ROOT / "tolkienai" / "web" / "dispatch_routes.py").read_text(encoding="utf-8")
        self.assertNotIn(BANNED_WORD, src.lower())


if __name__ == "__main__":
    unittest.main()
