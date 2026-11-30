#! /usr/bin/env bash
# Deploys a branch to the API server and restarts the backend.
#
# Usage: refresh_backend.sh [branch]      (default: main)
#
# On the server: fetch, switch to the branch (creating it from origin if needed),
# fast-forward it to origin, restart the service and show its status.
# Stops at the first failure, e.g. local changes on the server that would be lost.

set -euo pipefail

BRANCH="${1:-main}"
HOST="ubuntu@api-rsvp.theodor-emma.fr"

if ! git check-ref-format --branch "$BRANCH" >/dev/null 2>&1; then
    echo "Not a valid branch name: $BRANCH" >&2
    exit 1
fi

echo "Deploying '$BRANCH' to $HOST…"

# The branch goes over as an argument, quoted for the remote shell
ssh "$HOST" "bash -s -- $(printf '%q' "$BRANCH")" <<'REMOTE'
set -euo pipefail
branch="$1"

cd theodor-emma.github.io
git fetch --prune origin
git checkout "$branch"
git pull --ff-only origin "$branch"
echo "Now at: $(git log -1 --format='%h %s')"

systemctl --user restart backend.service
systemctl --user status backend.service --no-pager
REMOTE
