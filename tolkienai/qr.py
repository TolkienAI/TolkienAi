"""QR pairing: build the pairing URL, draw it in the terminal, save it as a PNG.

The QR code holds ONE thing, a URL:   <base>/?code=<CODE>&name=<NAME>
(name is left out when there is none). The Android scanner and a plain camera app
both read that same URL. The encoder is the vendored Nayuki qrcodegen (no installs).
"""
from __future__ import annotations

import json
import os
import shutil
import struct
import subprocess
import zlib
from urllib.parse import quote, urlsplit

from . import hostos
from .vendor.qrcodegen import QrCode

SERVE_PORT = 8443                      # the Tailscale Serve port that fronts the service


class QrError(Exception):
    pass


def tailnet_name() -> str | None:
    """This machine's tailnet DNS name (tailscale status --json, Self.DNSName), or None."""
    exe = shutil.which("tailscale")
    if not exe:
        return None
    try:
        done = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=8)
        name = (json.loads(done.stdout).get("Self") or {}).get("DNSName") or ""
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return None
    name = name.strip().rstrip(".")
    return name or None


def default_base(local_url: str) -> tuple[str, str | None]:
    """(base URL, note). The note is set when we had to fall back to the local URL."""
    name = tailnet_name()
    if name:
        return f"https://{name}:{SERVE_PORT}", None
    return local_url.rstrip("/"), ("could not find this machine's tailnet name, so the QR code points at "
                                   f"the local address {local_url} (a phone cannot reach that; use --address)")


def check_address(address: str) -> str:
    parts = urlsplit(address.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise QrError(f"--address must look like https://host:port (got {address!r})")
    return f"{parts.scheme}://{parts.netloc}"


def pairing_url(base: str, code: str, name: str | None = None) -> str:
    url = f"{base.rstrip('/')}/?code={quote(code, safe='')}"
    if name:
        url += f"&name={quote(name, safe='')}"
    return url


def make_qr(url: str) -> QrCode:
    return QrCode.encode_text(url, QrCode.Ecc.MEDIUM)


def render_ascii(qr: QrCode, border: int = 4, color: bool = True) -> str:
    """Half-block art, two module rows per text line, with a quiet zone.

    color=True draws black modules on a white ground with explicit ANSI colours, so it scans on
    dark and light terminals alike. color=False uses plain block characters (light = filled).
    """
    size = qr.get_size()

    def dark(x: int, y: int) -> bool:
        return 0 <= x < size and 0 <= y < size and qr.get_module(x, y)

    lines = []
    for y in range(-border, size + border, 2):
        row = []
        for x in range(-border, size + border):
            top, bottom = dark(x, y), dark(x, y + 1)
            if color:       # fg = black = dark module, bg = white = light module
                row.append("█" if top and bottom else "▀" if top else "▄" if bottom else " ")
            else:           # light module = filled block
                row.append(" " if top and bottom else "▄" if top else "▀" if bottom else "█")
        text = "".join(row)
        lines.append(f"\x1b[30;47m{text}\x1b[0m" if color else text)
    return "\n".join(lines)


def png_bytes(qr: QrCode, scale: int = 10, border: int = 4) -> bytes:
    size = qr.get_size()
    full = (size + 2 * border) * scale
    rows = bytearray()
    for py in range(full):
        y = py // scale - border
        rows.append(0)                                   # PNG filter: none
        for px in range(full):
            x = px // scale - border
            rows.append(0 if (0 <= x < size and 0 <= y < size and qr.get_module(x, y)) else 255)

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", full, full, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b""))


def open_png(qr: QrCode) -> str:
    """Write the PNG to a temp file and open it on the screen. Returns one line saying what happened."""
    import tempfile
    fd, path = tempfile.mkstemp(prefix="tolkienai-pair-", suffix=".png")
    with os.fdopen(fd, "wb") as handle:
        handle.write(png_bytes(qr))
    hostos.restrict_to_owner(path, directory=False)
    if hostos.IS_WINDOWS:
        try:
            os.startfile(path)
        except OSError as exc:
            return f"--open: could not open it ({exc}); the picture is at {path}"
        return f"--open: opened the QR picture on this machine's screen ({path})"
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return f"--open: no display here, so nothing was opened (the picture is at {path})"
    opener = shutil.which("xdg-open")
    if not opener:
        return f"--open: xdg-open is not installed (the picture is at {path})"
    try:
        subprocess.Popen([opener, path], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        return f"--open: could not open it ({exc}); the picture is at {path}"
    return f"--open: opened the QR picture on this machine's screen ({path})"
