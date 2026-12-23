#!/usr/bin/env bash
# Run every few minutes (cron). If `testing` on GitHub has a commit the test
# copy hasn't deployed yet, deploy it. Otherwise do nothing.
#
# A manual `deploy-test.sh --working-tree` stays on the test copy until the
# next new commit is pushed to `testing`.
#
# Install (once):  ./auto-deploy-test.sh --install     Remove:  --uninstall
set -uo pipefail
export PATH="/usr/local/bin:/usr/bin:/bin:$PATH"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIVE_REPO="$(cd "$HERE/../.." && pwd)"
BRANCH="${MAGELLON_TEST_BRANCH:-testing}"
set -a; . "$HERE/test.env"; set +a
STATE_DIR="$(dirname "$MAGELLON_HOME_PATH")/state"; mkdir -p "$STATE_DIR"
LOG="$STATE_DIR/auto-deploy.log"
CRON_LINE="*/5 * * * * $HERE/auto-deploy-test.sh >> $LOG 2>&1"

case "${1:-}" in
  --install)
    ( crontab -l 2>/dev/null | grep -v 'auto-deploy-test.sh'; echo "$CRON_LINE" ) | crontab -
    echo "Installed: checks GitHub '$BRANCH' every 5 minutes. Log: $LOG"; exit 0 ;;
  --uninstall)
    crontab -l 2>/dev/null | grep -v 'auto-deploy-test.sh' | crontab -
    echo "Removed the automatic test-copy updates."; exit 0 ;;
esac

# One run at a time (a full build can take longer than 5 minutes).
exec 9>"$STATE_DIR/auto-deploy.lock"
flock -n 9 || exit 0

remote="$(timeout 60 git -C "$LIVE_REPO" ls-remote origin "refs/heads/$BRANCH" 2>/dev/null | cut -c1-8)"
[ -n "$remote" ] || exit 0                                    # not on GitHub yet, or offline
last="$(cat "$STATE_DIR/auto-last-commit" 2>/dev/null || true)"
[ "$remote" = "$last" ] && exit 0                             # nothing new

echo "=== $(date -Is) new commit on $BRANCH: $remote (was ${last:-none})"
if "$HERE/deploy-test.sh"; then
  echo "$remote" > "$STATE_DIR/auto-last-commit"
  echo "=== $(date -Is) deployed $remote"
else
  # Remember it anyway so a broken commit isn't rebuilt every 5 minutes;
  # the next push triggers a new attempt.
  echo "$remote" > "$STATE_DIR/auto-last-commit"
  echo "=== $(date -Is) DEPLOY FAILED for $remote (see above)"
fi
