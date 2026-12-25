#!/bin/bash
# Runs inside the sandbox as the unprivileged user: the coding agent works in
# /work/repo (a throwaway clone of the public repository), then its change is
# exported as a patch. The host applies that patch to its own clean clone;
# nothing the agent wrote is ever executed on the host.
set -uo pipefail
cd /work/repo
export HOME=/tmp/home
mkdir -p "$HOME"

claude -p "$(cat /work/brief.md)" \
  --output-format json \
  --permission-mode acceptEdits \
  --allowedTools "Read,Edit,Write,Glob,Grep,WebSearch,Bash(python -m pytest:*),Bash(python -m ruff:*),Bash(git diff:*),Bash(git status:*),Bash(git log:*)" \
  --disallowedTools "WebFetch" \
  --max-turns "${JARVIS_AGENT_MAX_TURNS:-80}" \
  > /work/out/agent.json
status=$?

git add -A
git diff --cached --binary > /work/out/change.patch
exit $status
