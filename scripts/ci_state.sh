#!/usr/bin/env bash
# Keep the encrypted state on its own branch, apart from the code. The branch is checked out at
# sealed/, and holds a single commit: encrypted files don't compress, so history would only bloat.
#   ci_state.sh ensure   create the empty `state` branch if it doesn't exist
#   ci_state.sh commit   push sealed/ if it changed
set -euo pipefail

git config --global user.name "github-actions[bot]"
git config --global user.email "41898282+github-actions[bot]@users.noreply.github.com"

case "${1:-}" in
  ensure)
    if [ -z "$(git ls-remote --heads origin state)" ]; then
      commit=$(git commit-tree "$(git mktree </dev/null)" -m "Encrypted state")
      git push -q origin "$commit:refs/heads/state"
    fi
    ;;
  commit)
    cd sealed
    git add -A
    if git diff --cached --quiet; then
      echo "State is unchanged"
      exit 0
    fi
    base=$(git rev-parse HEAD)
    git commit -q --amend --reset-author -m "Encrypted state"
    for attempt in 1 2 3 4; do
      # The lease refuses to overwrite a state that another run saved in the meantime.
      if git push -q --force-with-lease="state:$base" origin HEAD:state; then
        exit 0
      fi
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
