import json
import sys

try:
    tool_input = json.load(sys.stdin).get("tool_input", {})
except (json.JSONDecodeError, ValueError):
    sys.exit(0)

path = tool_input.get("file_path", "")
if not isinstance(path, str):
    sys.exit(0)

GUARDED_SUFFIXES = ("policy/allowlist.v1.json", "tolkienai/web/net.py", ".env")

if path.endswith(GUARDED_SUFFIXES):
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": "Safety-critical file: " + path,
        }
    }))
