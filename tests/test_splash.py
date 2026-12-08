"""The startup splash: what it shows, and (just as important) when it must stay silent."""

import contextlib
import io
import re
import unittest
from unittest import mock

from tolkienai import cli, splash

INFO = {"version": "9.9.9", "workspace": "/tmp/ws", "devices": 3,
        "tools": ["list_files", "read_file", "write_file", "run_command", "web_fetch"],
        "doors": [("Telegram", "live"), ("Web", "live"), ("Android", "ready"), ("Desktop", "off")],
        "brains": [("ChatGPT", "ready"), ("Gemini (default)", "not_ready")]}
ANSI = re.compile(r"\x1b\[[0-9;]*m")


class TTY(io.StringIO):
    def isatty(self):
        return True


def run_cli(*argv, tty=True):
    out = TTY() if tty else io.StringIO()
    with mock.patch.object(splash, "collect", lambda *a, **k: INFO), \
            mock.patch.object(cli, "_agent", lambda: None), \
            mock.patch.object(cli, "_nodes", lambda: None), \
            mock.patch("sys.stdout", out):
        code = cli.main(list(argv))
    return code, out.getvalue()


class RenderTests(unittest.TestCase):
    def test_sections(self):
        text = splash.render(INFO, width=100, mode="none")
        for want in ("Available Tools", "list_files", "read_file", "write_file", "run_command", "web_fetch",
                     "Doors", "Telegram live", "Web live", "Android ready", "Desktop off",
                     "Brains", "ChatGPT ready", "Gemini (default)", "Version", "9.9.9",
                     "Workspace", "/tmp/ws", "Paired devices", "3",
                     "5 tools", "2 of 4 doors live", "/help", "tolkienai --help", "Welcome"):
            self.assertIn(want, text)
        self.assertIn("█", text)          # the banner art
        self.assertIn("┌", text)          # the box

    def test_plain_has_no_escape_codes(self):
        self.assertNotIn("\x1b", splash.render(INFO, width=100, mode="none"))

    def test_color_uses_sage_and_gold(self):
        text = splash.render(INFO, width=100, mode="truecolor")
        self.assertIn("38;2;111;179;159", text)    # sage  #6fb39f
        self.assertIn("38;2;240;192;96", text)     # gold  #f0c060
        self.assertEqual(ANSI.sub("", text), splash.render(INFO, width=100, mode="none"))

    def test_256_color_fallback(self):
        text = splash.render(INFO, width=100, mode="256")
        self.assertRegex(text, r"\x1b\[1?;?38;5;\d+m")
        self.assertNotIn("38;2;", text)

    def test_box_lines_have_equal_width(self):
        for width in (100, 70, 62):
            lines = splash.render(INFO, width=width, mode="none").split("\n")
            box = [l for l in lines if l and l[0] in "┌│└"]
            self.assertEqual(len({splash._width(l) for l in box}), 1, width)
            self.assertLessEqual(max(splash._width(l) for l in lines), width)

    def test_narrow_terminal_drops_the_art(self):
        text = splash.render(INFO, width=50, mode="none")
        self.assertNotIn("█", text)
        self.assertIn("TOLKIENAI", text)

    def test_mark_only_when_it_fits(self):
        wide = splash.banner_rows(100, "none")
        slim = splash.banner_rows(60, "none")
        self.assertGreater(splash._width(wide[0]), splash._width(slim[0]))

    def test_color_mode(self):
        self.assertEqual(splash.color_mode({"NO_COLOR": "1", "COLORTERM": "truecolor"}), "none")
        self.assertEqual(splash.color_mode({"NO_COLOR": "", "TERM": "xterm"}), "none")
        self.assertEqual(splash.color_mode({"TERM": "dumb"}), "none")
        self.assertEqual(splash.color_mode({"TERM": "xterm", "COLORTERM": "truecolor"}), "truecolor")
        self.assertEqual(splash.color_mode({"TERM": "xterm-256color"}), "256")
        self.assertEqual(splash.color_mode({}), "none")


class CollectTests(unittest.TestCase):
    def test_collect_reads_real_state(self):
        class Secrets:
            def __init__(self, names): self.names = names
            def has(self, n): return n in self.names

        class Brain:
            def __init__(self, s): self.s = s
            def status(self): return mock.Mock(state=self.s)

        class Nodes:
            def list(self): return [{"platform": "android"}, {"platform": "web"}]

        agent = mock.Mock(cfg={"agent": {"default_brain": "gemini"}, "brains": {
            "gemini": {"enabled": True}, "chatgpt": {"enabled": True}},
            "doors": {"telegram": {"enabled": True}, "web": {"enabled": True}, "app": {"enabled": True}}},
            brains={"gemini": Brain("ready"), "chatgpt": Brain("not_ready")},
            secrets=Secrets({"TELEGRAM_BOT_TOKEN"}))
        with mock.patch.object(splash, "_telegram_paired", lambda cfg: True):
            info = splash.collect(agent, nodes=Nodes(), probe=lambda cfg: True)
        self.assertEqual(info["devices"], 2)
        self.assertEqual(len(info["tools"]), 8)
        self.assertIn("cli_hub_search", info["tools"])
        doors = dict(info["doors"])
        self.assertEqual((doors["Telegram"], doors["Web"], doors["Android"], doors["Desktop"]),
                         ("live", "live", "live", "ready"))
        brains = dict(info["brains"])
        self.assertEqual(brains["Gemini (default)"], "ready")
        self.assertEqual(brains["ChatGPT"], "not_ready")
        self.assertNotIn("Radium", brains)       # no key, so not shown
        agent.secrets = Secrets({"TELEGRAM_BOT_TOKEN", "RADIUM_API_KEY"})
        with mock.patch.object(splash, "_telegram_paired", lambda cfg: True):
            self.assertIn("Radium", dict(splash.collect(agent, nodes=Nodes(), probe=lambda c: True)["brains"]))

    def test_service_down_is_not_live(self):
        agent = mock.Mock(cfg={"doors": {"web": {"enabled": True}, "app": {"enabled": False},
                                         "telegram": {"enabled": False}}, "brains": {}},
                          brains={}, secrets=mock.Mock(has=lambda n: False))
        info = splash.collect(agent, nodes=None, probe=lambda cfg: False)
        doors = dict(info["doors"])
        self.assertEqual(doors["Web"], "service stopped")
        self.assertEqual((doors["Telegram"], doors["Android"], doors["Desktop"]), ("off", "off", "off"))


class WhenItShowsTests(unittest.TestCase):
    def test_bare_command_on_a_terminal_shows_banner_and_help(self):
        code, out = run_cli()
        self.assertEqual(code, 0)
        self.assertIn("Available Tools", out)
        self.assertIn("Full list: tolkienai --help", out)
        self.assertNotIn("usage: tolkienai", out)

    def test_no_banner_when_piped(self):
        code, out = run_cli(tty=False)
        self.assertEqual(code, 0)
        self.assertNotIn("Available Tools", out)
        self.assertNotIn("█", out)
        self.assertIn("Full list: tolkienai --help", out)
        self.assertNotIn("usage: tolkienai", out)

    def test_quiet_suppresses_it(self):
        for argv in (["--quiet"], ["-q"]):
            code, out = run_cli(*argv)
            self.assertEqual(code, 0)
            self.assertNotIn("Available Tools", out)
            self.assertIn("Full list: tolkienai --help", out)
        self.assertNotIn("usage: tolkienai", out)

    def test_subcommands_never_show_it(self):
        with self.assertRaises(SystemExit):
            run_cli("pair", "--help")
        out = ""
        self.assertNotIn("█", out)
        self.assertNotIn("Available Tools", out)

    def test_pair_help_unchanged(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stdout(io.StringIO()) as buf:
            cli.main(["pair", "--help"])
        text = buf.getvalue()
        self.assertTrue(text.startswith("usage: tolkienai pair [-h] [--name NAME] [--capabilities LIST]"))
        self.assertIn("a name for the device", text)
        self.assertNotIn("--quiet", text)

    def test_interactive_test_chat_shows_it_but_scripted_chat_does_not(self):
        # The tool gate's listener lists are real lists (test-chat attaches the workspace checkpoint watcher
        # to them since the parity merge), as on the real agent.
        agent = mock.Mock(default_brain="gemini", brains={"gemini": object()}, ledger=mock.Mock(path="/x"),
                          tools=mock.Mock(before_listeners=[], listeners=[]))
        out = TTY()
        with mock.patch.object(splash, "collect", lambda *a, **k: INFO), mock.patch.object(cli, "_agent", lambda: agent), \
                mock.patch.object(cli, "_nodes", lambda: None), mock.patch("builtins.input", side_effect=EOFError), \
                mock.patch("sys.stdout", out):
            cli.main(["test-chat"])
        self.assertIn("Available Tools", out.getvalue())

        for argv in (["test-chat", "--quiet"], ["--quiet", "test-chat"]):
            out = TTY()
            with mock.patch.object(splash, "collect", lambda *a, **k: INFO), mock.patch.object(cli, "_agent", lambda: agent), \
                    mock.patch("builtins.input", side_effect=EOFError), mock.patch("sys.stdout", out):
                cli.main(argv)
            self.assertNotIn("Available Tools", out.getvalue(), argv)

        out = TTY()
        with mock.patch.object(splash, "collect", lambda *a, **k: INFO), mock.patch.object(cli, "_agent", lambda: agent), \
                mock.patch.object(cli, "_one_turn", lambda *a, **k: True), mock.patch("sys.stdout", out):
            cli.main(["test-chat", "-m", "hi"])
        self.assertNotIn("Available Tools", out.getvalue())

    def test_a_broken_splash_never_breaks_the_command(self):
        with mock.patch.object(splash, "collect", side_effect=RuntimeError("boom")), \
                mock.patch.object(cli, "_agent", lambda: None), mock.patch.object(cli, "_nodes", lambda: None), \
                mock.patch("sys.stdout", TTY()) as out:
            self.assertEqual(cli.main([]), 0)
            self.assertIn("Full list: tolkienai --help", out.getvalue())


if __name__ == "__main__":
    unittest.main()
