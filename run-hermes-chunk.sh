#!/bin/bash
# Kick off the Hermes TolkienAI Phase-0 chunk, detached, logged.
cd /home/errin/tolkienai || exit 1
mkdir -p docs logs
PROMPT="$(cat docs/HERMES-TASK-PROMPT-2026-11-10.md)"
nohup /home/errin/.local/bin/hermes --yolo -z "$PROMPT" > logs/hermes-chunk-2026-11-10.log 2>&1 </dev/null &
echo $! > logs/hermes-chunk.pid
echo "started pid $(cat logs/hermes-chunk.pid)"
