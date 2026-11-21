"""Who may connect at all. Dreamed by Tolkien · Coded by Muse & Claude.

The plan's first safety rail: tailnet-only, nothing reachable from the open
internet. Three checks hold that line, each on its own:

* the service may only BIND to this machine (loopback) or to a tailnet
  address — a config that says anything else does not load (config.py);
* a connection is only ANSWERED if it comes from this machine or from a
  tailnet address, whatever the socket happens to be bound to;
* the Host header must name this machine, a tailnet address or a `*.ts.net`
  name — so a web page somewhere else cannot point a browser at the service
  under its own name (DNS rebinding).

Tailscale hands out 100.64.0.0/10 (IPv4) and fd7a:115c:a1e0::/48 (IPv6).
"""

from __future__ import annotations

import ipaddress
import socket

TAILNET_V4 = ipaddress.ip_network("100.64.0.0/10")
TAILNET_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")
FORWARDED_HEADERS = ("x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "forwarded", "x-real-ip",
                     "tailscale-user-login", "tailscale-user-name", "tailscale-headers-info")


def _address(text: str):
    text = str(text or "").strip()
    if text.startswith("[") and "]" in text:
        text = text[1:text.index("]")]
    text = text.split("%", 1)[0]                    # drop an IPv6 zone
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return None
    mapped = getattr(addr, "ipv4_mapped", None)
    return mapped or addr


def is_loopback(text: str) -> bool:
    addr = _address(text)
    return bool(addr and addr.is_loopback)


def is_tailnet(text: str) -> bool:
    addr = _address(text)
    if addr is None:
        return False
    return addr in (TAILNET_V4 if addr.version == 4 else TAILNET_V6)


def bind_allowed(text: str) -> bool:
    """A bind address the service may listen on: loopback or a tailnet address."""
    return is_loopback(text) or is_tailnet(text)


def peer_allowed(text: str) -> bool:
    """A caller the service will answer: this machine or a tailnet device."""
    return is_loopback(text) or is_tailnet(text)


def came_through_a_proxy(headers: dict) -> bool:
    """True if a forwarding header is present. `tailscale serve` connects from
    loopback on behalf of a tailnet device and always adds these, so a loopback
    caller that carries one is NOT a program on this machine."""
    return any(name in headers for name in FORWARDED_HEADERS)


def host_allowed(host_header: str, extra: list[str] | tuple[str, ...] = ()) -> bool:
    """The Host header names this machine, a tailnet address or a *.ts.net name."""
    host = str(host_header or "").strip().lower()
    if not host:
        return False
    if host.startswith("["):                        # [ipv6]:port
        name = host[1:host.index("]")] if "]" in host else host
    else:
        name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    name = name.rstrip(".")
    if _address(name) is not None:
        return is_loopback(name) or is_tailnet(name)
    allowed = {"localhost", socket.gethostname().lower()} | {str(item).lower().rstrip(".") for item in extra}
    return name in allowed or name.endswith(".ts.net")
