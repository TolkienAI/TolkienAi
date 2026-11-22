"""Bare `tolkienai` is splash + a short list; `--help` is paged only for people at a terminal."""

import io
import os
import unittest
from unittest import mock

from tolkienai import cli
from tests.test_splash import TTY, run_cli


class BareTests(unittest.TestCase):
    def test_bare_has_splash_short_list_and_pointer_not_usage(self):
        code, out = run_cli()
        self.assertEqual(code, 0)
        self.assertIn("Available Tools", out)
        for name in cli.SHORT_LIST:
            self.assertIn(f"  {name}", out)
        self.assertIn("show the token counter", out)       # a real help= string, reused
        self.assertIn("Full list: tolkienai --help", out)
        self.assertNotIn("usage: tolkienai", out)
        self.assertNotIn("positional arguments", out)
        self.assertNotIn("unpair", out)

    def test_quiet_bare_is_just_the_short_list(self):
        code, out = run_cli("--quiet")
        self.assertNotIn("Available Tools", out)
        self.assertIn("Full list: tolkienai --help", out)
        self.assertLess(len(out.splitlines()), 15)


class HelpTests(unittest.TestCase):
    def _help(self, tty):
        out = TTY() if tty else io.StringIO()
        with mock.patch("sys.stdout", out), self.assertRaises(SystemExit):
            cli.main(["--help"])
        return out.getvalue()

    def test_piped_help_lists_every_subcommand_and_never_pages(self):
        with mock.patch("subprocess.run") as run, mock.patch.object(cli, "builtin_pager") as bp:
            text = self._help(tty=False)
        run.assert_not_called()
        bp.assert_not_called()
        for name in ("test-chat", "approvals", "approve", "deny", "audit", "allowlist", "brains", "usage",
                     "usage-reset", "login", "status", "serve", "pair", "nodes", "unpair", "telegram",
                     "backup", "connect", "mcp-stdio"):
            self.assertIn(name, text)
        self.assertIn("usage: tolkienai", text)

    def test_tty_short_help_prints_directly(self):
        with mock.patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 500))), \
                mock.patch("subprocess.run") as run:
            self._help(tty=True)
        run.assert_not_called()

    def test_tty_tall_help_uses_pager_env(self):
        with mock.patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 10))), \
                mock.patch.dict("os.environ", {"PAGER": "mypager -x"}), \
                mock.patch("subprocess.run") as run:
            self._help(tty=True)
        self.assertEqual(run.call_args[0][0], ["mypager", "-x"])

    def test_tty_tall_help_falls_back_to_less_then_builtin(self):
        env = {k: v for k, v in os.environ.items() if k != "PAGER"}
        with mock.patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 10))), \
                mock.patch.dict("os.environ", env, clear=True), \
                mock.patch("shutil.which", return_value="/usr/bin/less"), \
                mock.patch("subprocess.run") as run:
            self._help(tty=True)
        self.assertEqual(run.call_args[0][0], ["less", "-F", "-X"])
        with mock.patch("shutil.get_terminal_size", return_value=os.terminal_size((80, 10))), \
                mock.patch.dict("os.environ", env, clear=True), \
                mock.patch("shutil.which", return_value=None), \
                mock.patch.object(cli, "builtin_pager") as bp:
            self._help(tty=True)
        bp.assert_called_once()


class BuiltinPagerTests(unittest.TestCase):
    def test_chunking(self):
        pages = cli.chunk_pages([str(i) for i in range(10)], 4)
        self.assertEqual([len(p) for p in pages], [4, 4, 2])
        self.assertEqual(cli.chunk_pages([], 4), [])
        self.assertEqual(len(cli.chunk_pages(["a", "b"], 0)), 2)

    def test_enter_advances_and_q_quits(self):
        text = "\n".join(str(i) for i in range(10))
        out = io.StringIO()
        cli.builtin_pager(text, 5, out=out, inp=io.StringIO("\n\n\n"))   # pages of 4
        for i in range(10):
            self.assertIn(str(i), out.getvalue())
        out = io.StringIO()
        cli.builtin_pager(text, 5, out=out, inp=io.StringIO("q\n"))
        self.assertIn("3", out.getvalue())
        self.assertNotIn("4\n", out.getvalue())


if __name__ == "__main__":
    unittest.main()
