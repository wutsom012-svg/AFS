#!/usr/bin/env bash
set -euo pipefail
BRANCH="${1:-${GITHUB_REF_NAME:-main}}"
for attempt in 1 2 3; do
  git pull --rebase --autostash origin "$BRANCH" || true
  if git push origin "HEAD:${BRANCH}"; then
    exit 0
  fi
  sleep $((attempt * 2))
done
exit 1
