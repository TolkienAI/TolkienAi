"""Builder tool hook: refuse and log tool calls that reach outside staging.

Claude Code runs this before every tool call the builder makes (a PreToolUse
hook named in the settings file the launcher passes; hooks still run when
permission prompts are switched off). It is the builder's version of Slice 2's
file jail: a path outside the staging folder is refused in plain words and
written to the job's jail log.

It is the polite layer. The hard wall is the jail itself (jail_exec.py): what
this hook refuses does not exist inside the jail anyway.

Usage: tool_hook.py --staging DIR --log FILE [--readable DIR]...
Exit 0 = allow, exit 2 = refuse (stderr goes back to the builder).
Standard library only; runs with python3 -I.
"""

import json
import os
import re
import sys
import time

FILE_TOOLS = {"Read": "file_path", "Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path",
              "NotebookEdit": "notebook_path", "NotebookRead": "notebook_path"}
READ_ONLY_TOOLS = ("Read", "NotebookRead", "Glob", "Grep")
SEARCH_TOOLS = ("Glob", "Grep")
FORBIDDEN_WORDS = re.compile(
    r"(/etc/(passwd|shadow|sudoers)\b|(^|[\s/'\"=~])\.(ssh|gnupg|tolkienai|hermes)(/|\b)"
    r"|\b(systemctl|loginctl|sudo|su)\s|\bgit\s+(-\S+\s+)*push\b)")
HOME_PATH = re.compile(r"(?<![\w.-])(/(?:home|root)/[^\s'\";|&<>()`$]*)")


def inside(path, roots):
    real = os.path.realpath(path)
    return any(real == root or real.startswith(root + os.sep) for root in roots)


def judge(tool, tool_input, cwd, staging, readable):
    """Return (target, reason-to-refuse or None)."""
    writable = [staging, "/tmp", "/var/tmp", "/dev/null"]
    if tool.startswith("mcp__"):
        return tool, "connectors and MCP tools are not available to a builder"
    if tool in FILE_TOOLS or tool in SEARCH_TOOLS:
        raw = tool_input.get(FILE_TOOLS.get(tool, "path"))
        if raw is None and tool in SEARCH_TOOLS:
            return cwd, None if inside(cwd, [staging]) else "outside the staging folder"
        if not isinstance(raw, str) or not raw or "\0" in raw:
            return str(raw), "no usable path given"
        path = raw if os.path.isabs(raw) else os.path.join(cwd, raw)
        roots = writable + (readable if tool in READ_ONLY_TOOLS else [])
        if not inside(path, roots):
            return raw, "outside the staging folder — refused. A builder works only inside its staging copy."
        return raw, None
    if tool == "Bash":
        command = str(tool_input.get("command", ""))
        hit = FORBIDDEN_WORDS.search(command)
        if hit:
            return command, (f"the command names {hit.group(0).strip()!r}, which is off limits to a builder "
                             "(no account files, no sign-in folders, no service control, no push)")
        for path in HOME_PATH.findall(command):
            if not inside(path, writable + readable):
                return command, f"the command names {path}, which is outside the staging folder"
        return command, None
    return tool, None


def main(argv):
    staging, log_file, readable = None, None, []
    args = list(argv)
    while args:
        flag = args.pop(0)
        if flag == "--staging":
            staging = os.path.realpath(args.pop(0))
        elif flag == "--log":
            log_file = args.pop(0)
        elif flag == "--readable":
            readable.append(os.path.realpath(args.pop(0)))
    try:
        event = json.load(sys.stdin)
        tool = str(event.get("tool_name", ""))
        tool_input = event.get("tool_input") or {}
        cwd = str(event.get("cwd") or os.getcwd())
        if not staging or not isinstance(tool_input, dict):
            raise ValueError("hook not configured")
        target, refusal = judge(tool, tool_input, cwd, staging, readable)
    except Exception as exc:   # fail closed: a call the hook cannot read is not allowed
        tool, target, refusal = "?", "?", f"the staging hook could not check this call ({exc.__class__.__name__})"
    if refusal is None:
        return 0
    if log_file:
        try:
            with open(log_file, "a", encoding="utf-8") as handle:
                handle.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "event": "builder_tool_refused",
                                         "tool": tool, "target": str(target)[:500], "why": refusal}) + "\n")
        except OSError:
            pass
    sys.stderr.write(f"Refused by the staging jail: {refusal}\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
