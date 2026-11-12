#!/usr/bin/env bash
# macOS/Linux: ./run.sh   (first run creates .venv and installs packages)
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
source .venv/bin/activate
pip install -q -r requirements.txt
python -m smarterp_agents.chat "$@"
