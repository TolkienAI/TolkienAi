"""QR pairing (CLI half): URL building, ASCII/PNG rendering, and what `pair` prints."""
import contextlib
import io
import struct
import sys
import unittest
import zlib
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from tolkienai import cli, qr as qrmod

MADE = {"code": "4ZJB-SPUW", "ttl_s": 600, "capabilities": ["chat", "status"]}
SERVE = "https://example-server.tailnet.ts.net:8443"


class _Out(io.StringIO):
    def __init__(self, tty):
        super().__init__()
        self._tty = tty

    def isatty(self):
        return self._tty


class UrlTests(unittest.TestCase):
    def test_default_serve_url_from_tailnet_name(self):
        with mock.patch.object(qrmod, "tailnet_name", return_value="example-server.tailnet.ts.net"):
            base, note = qrmod.default_base("http://127.0.0.1:8787/")
        self.assertEqual(base, SERVE)
        self.assertIsNone(note)
        self.assertEqual(qrmod.pairing_url(base, "4ZJB-SPUW", "test"), SERVE + "/?code=4ZJB-SPUW&name=test")

    def test_fallback_to_local_url_says_so(self):
        with mock.patch.object(qrmod, "tailnet_name", return_value=None):
            base, note = qrmod.default_base("http://127.0.0.1:8787/")
        self.assertEqual(base, "http://127.0.0.1:8787")
        self.assertIn("local address", note)

    def test_address_override(self):
        base = qrmod.check_address("http://203.0.113.10:8082/")
        self.assertEqual(qrmod.pairing_url(base, "ABCD-2345"), "http://203.0.113.10:8082/?code=ABCD-2345")
        with self.assertRaises(qrmod.QrError):
            qrmod.check_address("hermes")

    def test_name_is_encoded_and_omitted_when_empty(self):
        url = qrmod.pairing_url(SERVE, "ABCD-2345", "Errin's phone & más")
        q = parse_qs(urlsplit(url).query)
        self.assertEqual(q["name"], ["Errin's phone & más"])
        self.assertNotIn(" ", url)
        self.assertNotIn("name", urlsplit(qrmod.pairing_url(SERVE, "ABCD-2345", "")).query)
        self.assertNotIn("name", urlsplit(qrmod.pairing_url(SERVE, "ABCD-2345", None)).query)


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.qr = qrmod.make_qr(SERVE + "/?code=4ZJB-SPUW&name=test")

    def test_finder_patterns(self):
        n = self.qr.get_size()
        for ox, oy in ((0, 0), (n - 7, 0), (0, n - 7)):
            for i in range(7):
                for j in range(7):
                    edge = i in (0, 6) or j in (0, 6)
                    core = 2 <= i <= 4 and 2 <= j <= 4
                    self.assertEqual(self.qr.get_module(ox + j, oy + i), edge or core)

    def test_ascii_has_quiet_zone_and_blocks(self):
        art = qrmod.render_ascii(self.qr, color=False)
        lines = art.splitlines()
        self.assertGreater(len(lines), 15)
        self.assertEqual(len({len(l) for l in lines}), 1)
        self.assertEqual(set(lines[0]), {"█"})                       # quiet zone: all light
        self.assertTrue(set(art) & {"▀", "▄", " "})
        self.assertIn("\x1b[30;47m", qrmod.render_ascii(self.qr, color=True))

    def test_png_is_valid(self):
        data = qrmod.png_bytes(self.qr, scale=2)
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        w, h = struct.unpack(">II", data[16:24])
        self.assertEqual(w, h)
        self.assertEqual(w, (self.qr.get_size() + 8) * 2)
        idat = data[data.index(b"IDAT") + 4:data.index(b"IEND") - 8]
        self.assertEqual(len(zlib.decompress(idat)), h * (w + 1))


class PairCommandTests(unittest.TestCase):
    def run_pair(self, tty, *argv):
        out = _Out(tty)
        nodes = mock.Mock()
        nodes.new_code.return_value = dict(MADE)
        with mock.patch.object(cli, "_nodes", return_value=nodes), \
             mock.patch.object(cli, "load_config", return_value={"service": {"bind": "127.0.0.1", "port": 8787}}), \
             mock.patch.object(qrmod, "tailnet_name", return_value="example-server.tailnet.ts.net"), \
             mock.patch.object(cli.sys, "stdout", out):
            rc = cli.main(["pair", *argv])
        return rc, out.getvalue()

    URL = SERVE + "/?code=4ZJB-SPUW&name=test"

    def test_tty_shows_qr_and_url(self):
        rc, text = self.run_pair(True, "--name", "test")
        self.assertEqual(rc, 0)
        self.assertIn("█", text)
        self.assertIn(self.URL, text)
        self.assertIn("4ZJB-SPUW", text)

    def test_no_qr_has_no_art(self):
        rc, text = self.run_pair(True, "--name", "test", "--no-qr")
        self.assertEqual(rc, 0)
        self.assertNotIn("█", text)
        self.assertNotIn("\x1b[", text)
        self.assertIn(self.URL, text)
        self.assertIn("good for 10 minutes and for one device · gives: chat, status", text)
        self.assertIn("on this machine the page is http://127.0.0.1:8787/", text)

    def test_non_tty_has_url_and_no_art(self):
        rc, text = self.run_pair(False, "--name", "test")
        self.assertEqual(rc, 0)
        self.assertNotIn("█", text)
        self.assertNotIn("\x1b[", text)
        self.assertIn(self.URL, text)
        self.assertEqual(text, self.run_pair(True, "--name", "test", "--no-qr")[1])

    def test_address_override_and_no_name(self):
        rc, text = self.run_pair(False, "--address", "http://203.0.113.10:8082")
        self.assertIn("http://203.0.113.10:8082/?code=4ZJB-SPUW\n", text)

    def test_bad_address_mints_no_code(self):
        nodes = mock.Mock()
        with mock.patch.object(cli, "_nodes", return_value=nodes), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["pair", "--address", "nope"]), 1)
        nodes.new_code.assert_not_called()

    def test_open_without_display_is_one_line_and_not_fatal(self):
        if sys.platform == "win32":      # Windows always has a "display": the picture opens in the default viewer
            with mock.patch.object(qrmod.os, "startfile", create=True) as startfile:
                rc, text = self.run_pair(False, "--open")
            self.assertEqual(rc, 0)
            startfile.assert_called_once()
            self.assertIn("--open: opened the QR picture", text)
            return
        with mock.patch.dict(qrmod.os.environ, {}, clear=True):
            rc, text = self.run_pair(False, "--open")
        self.assertEqual(rc, 0)
        self.assertIn("--open: no display", text)


if __name__ == "__main__":
    unittest.main()
