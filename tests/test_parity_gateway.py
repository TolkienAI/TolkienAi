"""Hermes-parity Phase 3, item 19: connection modes (local, remote, SSH) — GET /api/v1/gateway and
`tolkienai connect`. No real network or SSH: stand-ins play the backend and the ssh program.

Run:  python3 -m unittest tests.test_parity_gateway -v
"""

import argparse
import contextlib
import io
import json
import unittest

from tests.test_bot_settings import SettingsRig
from tolkienai import cli, gateway, paths


class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def tolkienai_at(*urls):
    def opener(request, timeout):
        if any(request.full_url.startswith(u) for u in urls):
            return Answer(json.dumps({"ok": True, "name": "tolkienai", "version": "0.5.0"}).encode())
        raise OSError("connection refused")
    return opener


class FakeProc:
    def __init__(self, dies_with=None):
        self.dies_with, self.terminated = dies_with, False
        self.stderr = io.BytesIO(dies_with or b"")

    def poll(self):
        return 255 if self.dies_with else None

    def terminate(self):
        self.terminated = True

    def wait(self):
        return 0


class GatewayTests(unittest.TestCase):
    def test_the_modes_local_remote_ssh_and_the_planned_ones_no_cloud(self):
        rig = SettingsRig()
        got = rig.ok("GET", "/api/v1/gateway")
        self.assertEqual([m["id"] for m in got["modes"]], ["local", "remote", "ssh", "lan", "relay"])
        modes = {m["id"]: m for m in got["modes"]}
        self.assertEqual((got["default"], modes["local"]["url"], modes["local"]["works_offline"]),
                         ("local", "http://127.0.0.1:8787", True))
        self.assertEqual(modes["remote"]["addresses"], [])                    # loopback-bound: tailscale serve
        self.assertIn("StrictHostKeyChecking=yes", modes["ssh"]["ssh_options"])
        self.assertEqual((modes["lan"]["available"], modes["relay"]["planned"]), (False, "direct-connect slice"))
        self.assertIsNone(got["cloud"])
        rig.pair("Chat only", capabilities=["chat"])
        self.assertEqual(rig.err("GET", "/api/v1/gateway"), (403, "forbidden"))

    def test_a_tailnet_bind_is_listed_as_a_remote_address(self):
        cfg = {"service": {"bind": "100.98.1.2", "port": 8787, "allowed_hosts": ["inspiron.tail1.ts.net"]}}
        remote = next(m for m in gateway.describe(cfg, host_name="inspiron")["modes"] if m["id"] == "remote")
        self.assertEqual(remote["addresses"], ["http://100.98.1.2:8787", "https://inspiron.tail1.ts.net"])

    def test_ssh_is_key_only_and_the_target_is_checked(self):
        cmd = gateway.ssh_tunnel_command("errin@inspiron", local_port=18787)
        self.assertEqual(cmd[:2], ["ssh", "-N"])
        for opt in ("BatchMode=yes", "PasswordAuthentication=no", "KbdInteractiveAuthentication=no",
                    "PreferredAuthentications=publickey", "StrictHostKeyChecking=yes"):
            self.assertIn(opt, cmd)
        self.assertEqual(cmd[-3:], ["-L", "127.0.0.1:18787:127.0.0.1:8787", "errin@inspiron"])
        for bad in ("-oProxyCommand=evil", "a b", "host;rm", ""):
            with self.assertRaises(gateway.GatewayError):
                gateway.ssh_tunnel_command(bad, local_port=1)
        self.assertEqual(gateway.ssh_start_command("errin@inspiron")[-1], "systemctl --user start tolkienai.service")

    def test_open_tunnel_waits_for_tolkienai_and_explains_a_refused_login(self):
        started, ran = [], []
        proc, health = gateway.open_tunnel(
            "errin@inspiron", local_port=18787, start=True,
            run=lambda cmd, **kw: ran.append(cmd) or argparse.Namespace(returncode=0, stderr=b""),
            popen=lambda cmd, **kw: started.append(cmd) or FakeProc(),
            health=lambda url: gateway.check_health(url, tolkienai_at("http://127.0.0.1:18787")), sleep=lambda s: None)
        self.assertEqual(health["name"], "tolkienai")
        self.assertIn("systemctl --user start tolkienai.service", ran[0])
        with self.assertRaises(gateway.GatewayError) as caught:
            gateway.open_tunnel("errin@inspiron", local_port=18787,
                                popen=lambda cmd, **kw: FakeProc(b"Permission denied (publickey)."),
                                health=lambda url: {}, sleep=lambda s: None)
        self.assertIn("key-based login only", str(caught.exception))

    def test_health_check_refuses_something_that_is_not_tolkienai(self):
        def other(request, timeout):
            return Answer(b'{"name": "something-else"}')
        with self.assertRaises(gateway.GatewayError) as caught:
            gateway.check_health("http://x", other)
        self.assertIn("not TolkienAI", str(caught.exception))


class ConnectCliTests(unittest.TestCase):
    def run_cli(self, *argv, **kw):
        args = argparse.Namespace(mode=argv[0], target=argv[1] if len(argv) > 1 else None, name=kw.pop("name", None),
                                  local_port=18787, remote_port=8787, start=False)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.cmd_connect(args, **kw)
        return code, out.getvalue()

    def test_local_remote_and_saved_connections_hold_no_token(self):
        opener = tolkienai_at("http://127.0.0.1:8787", "https://inspiron.tail1.ts.net")
        self.assertEqual(self.run_cli("local", opener=opener, name="here")[0], 0)
        code, out = self.run_cli("remote", "https://inspiron.tail1.ts.net", opener=opener, name="home")
        self.assertEqual(code, 0)
        self.assertIn("answers at https://inspiron.tail1.ts.net", out)
        code, out = self.run_cli("remote", "https://nobody.example", opener=opener)
        self.assertEqual(code, 1)
        self.assertIn("No TolkienAI answered", out)
        saved = json.loads((paths.home_dir() / "connections.json").read_text())
        self.assertEqual((saved["home"]["mode"], saved["here"]["url"]), ("remote", "http://127.0.0.1:8787"))
        self.assertNotIn("token", json.dumps(saved).lower())
        self.assertIn("- home: remote", self.run_cli("list")[1])

    def test_ssh_through_the_cli(self):
        code, out = self.run_cli("ssh", "errin@inspiron", name="via-ssh",
                                 tunnel=lambda target, **kw: (FakeProc(), {"version": "0.5.0"}))
        self.assertEqual(code, 0)
        self.assertIn("answers at http://127.0.0.1:18787", out)
        self.assertEqual(self.run_cli("ssh")[0], 2)


if __name__ == "__main__":
    unittest.main()
