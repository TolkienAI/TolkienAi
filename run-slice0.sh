#!/bin/bash
export PATH="$HOME/.hermes/tools/node-26.12.1-linux-x64/bin:$PATH"
cd "$HOME/tolkienai"
exec claude -p "$(cat docs/SLICE0-FABLE-PROMPT.md)" --model fable --dangerously-skip-permissions
