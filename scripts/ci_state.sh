#!/usr/bin/env bash
# Keep state/ on its own branch, apart from the code.
#   ci_state.sh ensure   create the empty `state` branch if it doesn't exist
#   ci_state.sh commit   commit and push state/
set -euo pipefail

git config --global user.name "github-actions[bot]"
git config --global user.email "41898282+github-actions[bot]@users.noreply.github.com"

case "${1:-}" in
  ensure)
    if [ -z "$(git ls-remote --heads origin state)" ]; then
      commit=$(git commit-tree "$(git mktree </dev/null)" -m "Start state")
      git push origin "$commit:refs/heads/state"
    fi
    ;;
  commit)
    cd state
    git add -A
    if git diff --cached --quiet; then
      echo "State is unchanged"
      exit 0
    fi
    git commit -qm "Update state (${GITHUB_WORKFLOW:-local} ${GITHUB_RUN_ID:-})"
    for attempt in 1 2 3 4 5; do
      if git pull -q --rebase origin state && git push -q origin HEAD:state; then
        exit 0
      fi
      git rebase --abort 2>/dev/null || true
      sleep $((attempt * 3))
    done
    echo "::error::Could not push the state branch"
    exit 1
    ;;
  *)
    echo "usage: $0 ensure|commit" >&2
    exit 2
    ;;
esac
