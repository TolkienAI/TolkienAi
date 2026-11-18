"""The startup splash: an ASCII TOLKIENAI banner and a box with the real state of this install.

Shown only to a person at a terminal (bare `tolkienai`, interactive test-chat). Never for
scripted use: `should_show` is the single gate. Colour is ANSI sage and gold; NO_COLOR or a
terminal without colour gets the same layout in plain text.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import unicodedata
import urllib.request

SAGE = (0x6F, 0xB3, 0x9F)   # #6fb39f
GOLD = (0xF0, 0xC0, 0x60)   # #f0c060

# Original 5-row block letters, 5 columns wide each.
_FONT = {
    "T": ["█████", "  █  ", "  █  ", "  █  ", "  █  "],
    "O": [" ███ ", "█   █", "█   █", "█   █", " ███ "],
    "L": ["█    ", "█    ", "█    ", "█    ", "█████"],
    "K": ["█   █", "█  █ ", "███  ", "█  █ ", "█   █"],
    "I": ["█████", "  █  ", "  █  ", "  █  ", "█████"],
    "E": ["█████", "█    ", "████ ", "█    ", "█████"],
    "N": ["█   █", "██  █", "█ █ █", "█  ██", "█   █"],
    "A": [" ███ ", "█   █", "█████", "█   █", "█   █"],
}
WORD = "TOLKIENAI"

# The ring-and-T mark: ring in sage, T in gold, 5 rows to sit beside the letters.
_MARK5 = [
    [("  ▄▄▄▄▄▄▄  ", "sage")],
    [(" █ ", "sage"), ("█████", "gold"), (" █ ", "sage")],
    [("█▌", "sage"), ("   █   ", "gold"), ("▐█", "sage")],
    [(" █ ", "sage"), ("  █  ", "gold"), (" █ ", "sage")],
    [("  ▀▀▀▀▀▀▀  ", "sage")],
]

BOX_MIN = 60
BOX_MAX = 78
MARK_WIDTH = 11


# --------------------------------------------------------------------- colour

def color_mode(env=None, stream=None) -> str:
    """'truecolor', '256' or 'none'. NO_COLOR (any value) and dumb terminals get none."""
    env = os.environ if env is None else env
    if "NO_COLOR" in env:
        return "none"
    term = env.get("TERM", "")
    if term == "dumb":
        return "none"
    if env.get("COLORTERM", "").lower() in ("truecolor", "24bit"):
        return "truecolor"
    if "256" in term or term.startswith(("xterm", "screen", "tmux", "linux", "vt100", "rxvt")) or env.get("COLORTERM"):
        return "256"
    return "none"


def _rgb_to_256(rgb) -> int:
    r, g, b = rgb
    return 16 + 36 * round(r / 255 * 5) + 6 * round(g / 255 * 5) + round(b / 255 * 5)


def _paint(text: str, rgb, mode: str, bold: bool = False) -> str:
    if mode == "none" or not text.strip():
        return text
    b = "1;" if bold else ""
    if mode == "truecolor":
        return f"\x1b[{b}38;2;{rgb[0]};{rgb[1]};{rgb[2]}m{text}\x1b[0m"
    return f"\x1b[{b}38;5;{_rgb_to_256(rgb)}m{text}\x1b[0m"


def _blend(t: float):
    return tuple(round(SAGE[i] + (GOLD[i] - SAGE[i]) * t) for i in range(3))


# --------------------------------------------------------------------- layout

def _width(text: str) -> int:
    return sum(0 if unicodedata.combining(c) else (2 if unicodedata.east_asian_width(c) in "WF" else 1)
               for c in text)


def _wrap(text: str, width: int) -> list[str]:
    lines, cur = [], ""
    for word in text.split(" "):
        if cur and _width(cur) + 1 + _width(word) > width:
            lines.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}" if cur else word
    lines.append(cur)
    return lines


def word_rows(word: str = WORD) -> list[str]:
    return [" ".join(_FONT[ch][row] for ch in word) for row in range(5)]


def banner_rows(width: int, mode: str) -> list[str]:
    """The art, coloured: sage fading to gold, top to bottom; the mark on the left if it fits."""
    letters = word_rows()
    art_w = _width(letters[0])
    out = []
    show_mark = width >= art_w + MARK_WIDTH + 3
    for i, row in enumerate(letters):
        line = _paint(row, _blend(i / 4), mode, bold=True)
        if show_mark:
            mark = "".join(_paint(text, SAGE if c == "sage" else GOLD, mode, bold=True)
                           for text, c in _MARK5[i])
            line = mark + "   " + line
        out.append(line)
    return out


# --------------------------------------------------------------------- the real state

def _door_state(enabled: bool, live: bool, off="off", on="live", idle="ready") -> tuple[str, str]:
    if not enabled:
        return off, "off"
    return (on, "live") if live else (idle, "idle")


def collect(agent=None, cfg=None, nodes=None, secrets=None, probe=None) -> dict:
    """Read the state of this install without spending tokens or changing anything."""
    from . import __version__, paths
    from .config import load_config
    from .tools import SPECS

    cfg = cfg if cfg is not None else (agent.cfg if agent is not None else load_config())
    if secrets is None:
        secrets = agent.secrets if agent is not None else __import__("tolkienai.secrets", fromlist=["Secrets"]).Secrets()
    doors_cfg = cfg.get("doors") or {}

    try:
        devices = nodes.list() if nodes is not None else []
    except Exception:  # a broken node file must not stop the splash
        devices = []
    platforms = {d.get("platform") for d in devices}

    serving = (probe or _service_up)(cfg)

    tg = doors_cfg.get("telegram") or {}
    tg_token = secrets.has("TELEGRAM_BOT_TOKEN")
    tg_paired = _telegram_paired(cfg)
    if not tg.get("enabled"):
        tg_state = "off"
    elif not tg_token:
        tg_state = "no token"
    elif not tg_paired:
        tg_state = "needs pairing"
    else:
        tg_state = "live" if serving else "ready"

    web_on = bool((doors_cfg.get("web") or {}).get("enabled"))
    app_on = bool((doors_cfg.get("app") or {}).get("enabled"))
    web_state = "off" if not web_on else ("live" if serving else "service stopped")

    def paired_state(plats):
        if not app_on:
            return "off"
        return "live" if platforms & set(plats) and serving else ("paired" if platforms & set(plats) else "ready")

    doors = [("Telegram", tg_state), ("Web", web_state),
             ("Android", paired_state(["android"])), ("Desktop", paired_state(["windows"]))]

    brains = []
    default = (cfg.get("agent") or {}).get("default_brain")
    for name, label in (("chatgpt", "ChatGPT"), ("gemini", "Gemini")):
        bcfg = (cfg.get("brains") or {}).get(name) or {}
        if not bcfg.get("enabled"):
            state = "off"
        elif agent is not None and name in agent.brains:
            state = agent.brains[name].status().state
        else:
            state = "unknown"
        brains.append((label + (" (default)" if name == default else ""), state))
    if secrets.has("RADIUM_API_KEY"):
        brains.append(("Radium", "key present"))

    return {"version": __version__, "workspace": str(paths.workspace_dir()), "devices": len(devices),
            "tools": [s.name for s in SPECS], "doors": doors, "brains": brains}


def _telegram_paired(cfg: dict) -> bool:
    try:
        from .telegram import Pairing
        return Pairing().owner_id() is not None
    except Exception:
        return bool((cfg.get("telegram") or {}).get("owner_id"))


def _service_up(cfg: dict) -> bool:
    svc = cfg.get("service") or {}
    try:
        with urllib.request.urlopen(f"http://{svc.get('bind', '127.0.0.1')}:{svc.get('port', 8787)}/api/health",
                                    timeout=0.4) as resp:
            return bool(json.load(resp))
    except Exception:
        return False


# --------------------------------------------------------------------- render

_GOOD = {"live", "ready", "paired", "key present"}


def render(info: dict, *, width: int | None = None, mode: str = "none") -> str:
    width = width or shutil.get_terminal_size((80, 24)).columns
    box_w = max(BOX_MIN, min(BOX_MAX, width - 2)) if width >= BOX_MIN + 2 else width
    inner = max(20, box_w - 4)

    def sage(t, bold=False):
        return _paint(t, SAGE, mode, bold)

    def gold(t, bold=False):
        return _paint(t, GOLD, mode, bold)

    def state(word):
        return gold(word) if word in _GOOD else _paint(word, (0xB0, 0xB0, 0xB0), mode)

    out = [""]
    if width >= 56:
        out += banner_rows(width, mode)
    else:
        out.append(gold("TOLKIENAI", bold=True))
    out.append("")

    rows: list[tuple[str, int]] = []   # (coloured text, visible width)

    def add(plain_label: str, items_plain: str, items_coloured: str | None = None, indent=0):
        label = f"{plain_label:<17}"
        body_w = inner - 17
        coloured = items_coloured
        if coloured is None:
            plain_lines = _wrap(items_plain, body_w)
            for i, ln in enumerate(plain_lines):
                head = sage(label, True) if i == 0 else " " * 17
                rows.append((head + ln, 17 + _width(ln)))
            return
        # coloured entries: wrap on the separator, entries kept whole
        entries = coloured
        line, line_w = [], 0
        first = True
        for plain, painted in entries:
            need = _width(plain) + (3 if line else 0)
            if line and line_w + need > body_w:
                head = sage(label, True) if first else " " * 17
                rows.append((head + sage(" · ").join(line), 17 + line_w))
                line, line_w, first = [], 0, False
                need = _width(plain)
            line.append(painted)
            line_w += need
        head = sage(label, True) if first else " " * 17
        rows.append((head + sage(" · ").join(line), 17 + line_w))

    tools = info["tools"]
    add(f"Available Tools", "", [(t, gold(t)) for t in tools])
    live_doors = sum(1 for _, s in info["doors"] if s == "live")
    add("Doors", "", [(f"{n} {s}", f"{n} {state(s)}") for n, s in info["doors"]])
    add("Brains", "", [(f"{n} {s}", f"{n} {state(s)}") for n, s in info["brains"]])
    rows.append(("", 0))
    add("Version", info["version"])
    add("Workspace", info["workspace"])
    add("Paired devices", str(info["devices"]))

    title = " TolkienAI "
    top = "┌─" + title + "─" * (box_w - 3 - len(title)) + "┐"
    out.append(sage(top[:2]) + gold(title, True) + sage(top[2 + len(title):]))
    for text, w in rows:
        pad = " " * max(0, box_w - 4 - w)
        out.append(sage("│") + " " + text + pad + " " + sage("│"))
    out.append(sage("└" + "─" * (box_w - 2) + "┘"))

    footer = (f"{len(tools)} tools · {live_doors} of {len(info['doors'])} doors live · "
              "type /help, or run `tolkienai --help`")
    out.extend(sage(line) for line in _wrap(footer, max(20, width - 1)))
    out.append("")
    out.append(gold("Welcome back. What shall we work on?", bold=True))
    out.append("")
    return "\n".join(out)


# --------------------------------------------------------------------- when to show

def should_show(*, quiet: bool = False, stream=None, env=None) -> bool:
    """Interactive use only: never when --quiet, and never when stdout is not a terminal."""
    stream = stream or sys.stdout
    if quiet:
        return False
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError):
        return False


def show(agent=None, *, nodes=None, file=None, env=None, probe=None) -> None:
    file = file or sys.stdout
    mode = color_mode(env)
    info = collect(agent, nodes=nodes, probe=probe)
    print(render(info, width=shutil.get_terminal_size((80, 24)).columns, mode=mode), file=file)
