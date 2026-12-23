#!/usr/bin/env bash
# GPU 3 is shared: the test copy uses it only while the LIVE site doesn't need it.
#
# Runs every minute (cron). When live has MotionCor work queued or running, or
# an import running, the test copy's GPU worker is stopped (a test job it was
# running goes back to the test queue and runs later). After live has been
# idle for 3 checks in a row, the worker is started again.
# Only a worker this script stopped is ever started by it.
#
# Install (once):  ./gpu-guard.sh --install     Remove: --uninstall     Now: --status
set -uo pipefail
export PATH="/usr/local/bin:/usr/bin:/bin:$PATH"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
set -a; . "$HERE/test.env"; set +a
STATE_DIR="$(dirname "$MAGELLON_HOME_PATH")/state"; mkdir -p "$STATE_DIR"
LOG="$STATE_DIR/gpu-guard.log"
TEST_GPU_WORKERS=(magellon-motioncor-test)
IDLE_CHECKS_BEFORE_RESUME=3
CRON_LINE="* * * * * $HERE/gpu-guard.sh >> $LOG 2>&1"

case "${1:-}" in
  --install)
    ( crontab -l 2>/dev/null | grep -v 'gpu-guard.sh'; echo "$CRON_LINE" ) | crontab -
    echo "Installed: checks every minute. Log: $LOG"; exit 0 ;;
  --uninstall)
    crontab -l 2>/dev/null | grep -v 'gpu-guard.sh' | crontab -
    echo "Removed the GPU guard."; exit 0 ;;
  --status)
    echo "Test GPU worker: $(docker inspect -f '{{.State.Status}}' "${TEST_GPU_WORKERS[0]}" 2>/dev/null || echo missing)"
    echo "Held by the guard: $( [ -f "$STATE_DIR/gpu-guard.held" ] && echo yes || echo no)"
    tail -n 5 "$LOG" 2>/dev/null; exit 0 ;;
esac

exec 9>"$STATE_DIR/gpu-guard.lock"; flock -n 9 || exit 0
now() { date -Is; }

# Is live using (or about to use) the GPUs?
mc="$(timeout 40 docker exec magellon-rabbitmq-container rabbitmqctl -q list_queues name messages 2>/dev/null \
      | awk '$1=="motioncor_tasks_queue"{print $2}')"
imports="$(timeout 20 docker exec magellon-mysql_container sh -c \
      'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" -N "$MYSQL_DATABASE" -e "select count(*) from import_job_queue where status in (\"running\",\"stopping\")"' 2>/dev/null)"
if [ -z "$mc" ] || [ -z "$imports" ]; then
  exit 0   # can't tell (live restarting?): change nothing
fi
busy=0; { [ "$mc" -gt 0 ] || [ "$imports" -gt 0 ]; } && busy=1
[ -n "${GUARD_SIMULATE_BUSY:-}" ] && busy=1   # for testing the guard

if [ "$busy" = 1 ]; then
  echo 0 > "$STATE_DIR/gpu-guard.idle"
  for w in "${TEST_GPU_WORKERS[@]}"; do
    if [ "$(docker inspect -f '{{.State.Running}}' "$w" 2>/dev/null)" = true ]; then
      docker stop -t 20 "$w" >/dev/null && echo "$w" >> "$STATE_DIR/gpu-guard.held"
      echo "$(now) live busy (motioncor queue=$mc, imports=$imports): stopped $w"
    fi
  done
  exit 0
fi

# Live is idle.
idle=$(( $(cat "$STATE_DIR/gpu-guard.idle" 2>/dev/null || echo 0) + 1 ))
echo "$idle" > "$STATE_DIR/gpu-guard.idle"
if [ -f "$STATE_DIR/gpu-guard.held" ] && [ "$idle" -ge "$IDLE_CHECKS_BEFORE_RESUME" ]; then
  for w in $(sort -u "$STATE_DIR/gpu-guard.held"); do
    docker start "$w" >/dev/null && echo "$(now) live idle for $idle checks: started $w again"
  done
  rm -f "$STATE_DIR/gpu-guard.held"
fi
