"""`tolkienai plugin …` — plugins from the terminal on the service machine (the terminal is the owner).

  tolkienai plugin list
  tolkienai plugin enable ID | disable ID
  tolkienai plugin install-git URL [--ref BRANCH_OR_TAG]     shows everything, installs only when you type the id
  tolkienai plugin remove-git ID                             removes a Git code plugin (type the id to confirm)

See plugins/gitcode.py for what a Git code plugin may do and how its code runs.
"""

from __future__ import annotations

import getpass
import sys

from .base import PluginError


def _registry():
    from .. import cli
    from ..crew.commands import crew_for
    from .registry import PluginHost, PluginRegistry
    agent = cli._agent()
    crew = crew_for(agent)
    return PluginRegistry(PluginHost(agent=agent, crew=crew, home=crew.bots.path.parent))


def _by() -> str:
    return f"cli:{getpass.getuser()}"


def _plain(text) -> str:
    """No escape codes or control characters reach the terminal (the manifest is checked too)."""
    return "".join(c if c.isprintable() or c == "\n" else "?" for c in str(text))


def show_preview(p: dict, out=None) -> None:
    out = out or sys.stdout
    w = lambda s="": print(_plain(s), file=out)
    w(f"Code plugin  {p['name']}  (id {p['id']}, version {p['version']})" + (f" by {p['author']}" if p["author"] else ""))
    w(f"  from     {p['url']}" + (f"  (ref {p['ref']})" if p["ref"] else ""))
    w(f"  commit   {p['commit']}")
    if p["summary"]:
        w(f"  summary  {p['summary']}")
    w(f"\n  Tools it adds for the chief ({len(p['tools'])}):")
    for t in p["tools"]:
        w(f"    {t['as']}  runs: {t['run'][0]} {t['run'][1]}")
        w(f"      {t['description']}")
        for name, words in t["parameters"].items():
            w(f"      - {name}{' (required)' if name in t['required'] else ''}: {words}")
    w(f"\n  Files ({len(p['files'])}, {p['bytes']:,} bytes) — pinned by sha256:")
    for f in p["files"]:
        w(f"    {f['sha256'][:16]}  {f['bytes']:>8,}  {f['path']}")
    w(f"\n  {p['security']}")


def cmd_plugin(args) -> int:
    reg = _registry()
    try:
        if args.action == "list":
            for row in reg.listing()["plugins"]:
                print(f"{'ON ' if row['enabled'] else 'off'}  {row['id']:<22} {row['tier']:<8} {row['state']:<14} "
                      f"{row['summary'][:70]}")
            return 0
        if args.action in ("enable", "disable"):
            row = reg.set_enabled(args.target, args.action == "enable", by=_by())
            print(f"{row['name']} is now {'switched on' if row['enabled'] else 'switched off'}.")
            return 0
        if args.action == "install-git":
            preview = reg.git.preview(args.target, args.ref)
            show_preview(preview)
            if not sys.stdin.isatty():
                print("\nNot installed: installing code needs you at this terminal to confirm.")
                return 1
            typed = input(f"\nInstall this code? Type the plugin id ({preview['id']}) to install, "
                          "anything else to cancel: ").strip()
            if typed != preview["id"]:
                print("Cancelled; nothing was installed.")
                return 1
            done = reg.git.install(args.target, args.ref, preview["commit"], confirm=True, by=_by())
            print(f"Installed {done['name']} at {done['commit'][:12]}. It is switched OFF: "
                  f"tolkienai plugin enable {done['id']}")
            return 0
        if args.action == "remove-git":
            if not sys.stdin.isatty():
                print("Not removed: this needs you at this terminal to confirm.")
                return 1
            if input(f"Remove the code plugin {args.target}? Type its id to confirm: ").strip() != args.target:
                print("Cancelled.")
                return 1
            reg.git.remove(args.target, confirm=True, by=_by())
            print(f"Removed {args.target}: its tools are gone and its code folder was deleted.")
            return 0
    except PluginError as exc:
        print(str(exc))
        return 1
    return 2


def register(sub) -> None:
    p = sub.add_parser("plugin", help="plugins: list, switch on/off, install or remove a Git code plugin")
    p.add_argument("action", choices=["list", "enable", "disable", "install-git", "remove-git"])
    p.add_argument("target", nargs="?", help="a plugin id, or (install-git) the https Git address")
    p.add_argument("--ref", default=None, help="install-git: a branch or tag (default: the repository's default)")
    p.set_defaults(func=_checked)


def _checked(args) -> int:
    if args.action != "list" and not args.target:
        print(f"Say which: tolkienai plugin {args.action} <{'url' if args.action == 'install-git' else 'id'}>")
        return 2
    return cmd_plugin(args)
