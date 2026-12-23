#!/usr/bin/env bash
# Replace the TEST database with a fresh copy of the live one.
# The live database is only read (mysqldump --single-transaction: no locks,
# the live site keeps working). Everything done on the test copy since the
# last refresh is replaced.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIVE_REPO="$(cd "$HERE/../.." && pwd)"

LIVE_DB=magellon-mysql_container
TEST_DB=magellon-mysql-test
DB="$(grep -E '^MYSQL_DATABASE=' "$LIVE_REPO/Docker/.env" | cut -d= -f2- | tr -d '"\r')"
DB="${DB:-magellon01}"

echo "Waiting for the test database to accept connections..."
# TCP on 127.0.0.1: the temporary server MySQL runs during first-time setup
# listens on no port, so this only succeeds once setup has finished.
ready=0
for _ in $(seq 1 300); do
  if docker exec "$TEST_DB" sh -c 'mysql -h127.0.0.1 -P3306 -uroot -p"$MYSQL_ROOT_PASSWORD" -e "select 1"' >/dev/null 2>&1; then ready=1; break; fi
  sleep 2
done
[ "$ready" = 1 ] || { echo "ERROR: the test database did not become ready." >&2; exit 1; }

echo "Stopping the test backend and import worker during the copy..."
docker stop magellon-core-test magellon-import-worker-test >/dev/null 2>&1 || true

echo "Copying $DB from the live database (this takes a few minutes)..."
set +e
docker exec "$LIVE_DB" sh -c 'exec mysqldump -uroot -p"$MYSQL_ROOT_PASSWORD" --single-transaction --quick --routines --triggers --set-gtid-purged=OFF --databases "$0" 2>/tmp/dump.err' "$DB" \
  | docker exec -i "$TEST_DB" sh -c 'exec mysql -h127.0.0.1 -P3306 -uroot -p"$MYSQL_ROOT_PASSWORD" 2>/tmp/load.err'
status=("${PIPESTATUS[@]}")
set -e
if [ "${status[0]}" != 0 ] || [ "${status[1]}" != 0 ]; then
  echo "ERROR: copying the database failed (dump=${status[0]}, load=${status[1]})." >&2
  docker exec "$LIVE_DB" grep -v "Using a password" /tmp/dump.err >&2 2>/dev/null || true
  docker exec "$TEST_DB" grep -v "Using a password" /tmp/load.err >&2 2>/dev/null || true
  exit 1
fi

# Imports that were waiting or running on the live site must not run again here.
docker exec "$TEST_DB" sh -c 'mysql -h127.0.0.1 -P3306 -uroot -p"$MYSQL_ROOT_PASSWORD" "$0" -e "
  UPDATE import_job_queue SET status=\"cancelled\", error=\"Copied from the live site; not run in the test copy\"
  WHERE status IN (\"queued\",\"running\",\"stopping\");" 2>&1 | grep -v "Using a password"' "$DB" || true

images="$(docker exec "$TEST_DB" sh -c 'mysql -h127.0.0.1 -P3306 -uroot -p"$MYSQL_ROOT_PASSWORD" -N "$0" -e "select count(*) from image"' "$DB" 2>/dev/null || true)"
[ -n "$images" ] && [ "$images" -gt 0 ] || { echo "ERROR: the test database has no images after the copy." >&2; exit 1; }
echo "Images in the test copy: $images"
"$HERE/link-live-sessions.sh"

docker start magellon-core-test magellon-import-worker-test >/dev/null 2>&1 || true
# The web container's proxy looks the backend up once at start: refresh it.
docker restart magellon-web-test >/dev/null 2>&1 || true
echo "Test database refreshed from live."
