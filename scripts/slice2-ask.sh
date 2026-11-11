#!/bin/bash
# Acceptance helper: send one message to the test chat and, if an approval request
# appears, decide it through the CLI the way the owner would (approve | deny | wait).
#   slice2-ask.sh <approve|deny|wait|none> [--timeout SECONDS] "message"
export PATH="$HOME/.local/bin:$PATH"
decision="$1"; shift
extra=()
if [ "$1" = "--timeout" ]; then extra=(--approval-timeout "$2"); shift 2; fi
out=$(mktemp)
tolkienai test-chat -b gemini -s "${SESSION:-slice2-acceptance}" "${extra[@]}" -m "$1" >"$out" 2>&1 &
chat=$!
if [ "$decision" = approve ] || [ "$decision" = deny ]; then
  for _ in $(seq 1 240); do
    id=$(tolkienai approvals --json | python3 -c 'import json,sys; r=json.load(sys.stdin); print(r[0]["id"] if r else "")')
    if [ -n "$id" ]; then
      echo '$ tolkienai approvals'; tolkienai approvals
      echo "\$ tolkienai $decision $id"; tolkienai "$decision" "$id"
      break
    fi
    kill -0 "$chat" 2>/dev/null || break
    sleep 0.5
  done
fi
wait "$chat"; code=$?
echo "--- test chat output ---"; cat "$out"; echo "[exit $code]"; rm -f "$out"
