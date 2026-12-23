#!/usr/bin/env bash
# Build and (re)start the Magellon TEST copy, next to the live one.
#
#   ./deploy-test.sh                  build from the `testing` branch (default)
#   ./deploy-test.sh --working-tree   build from this checkout, uncommitted changes included
#   ./deploy-test.sh [mode] web backend   rebuild only these services
#   ./deploy-test.sh --down           stop the test copy (live is not touched)
#   ./deploy-test.sh --status         show the test containers
#
# Open it through an SSH tunnel:  ssh -L 18080:localhost:18080 <you>@<server>
# then browse http://localhost:18080
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIVE_REPO="$(cd "$HERE/../.." && pwd)"           # the live checkout (has Docker/.env)
WORKTREE="${MAGELLON_TEST_WORKTREE:-$(dirname "$LIVE_REPO")/Magellon-testing}"
BRANCH="${MAGELLON_TEST_BRANCH:-testing}"
export BUILDX_BUILDER="${BUILDX_BUILDER:-magellon-builder}"

SERVICES_ALL=(mysql rabbitmq nats dragonfly backend import_worker web
  magellon_motioncor_plugin_gpu0 magellon_ctf_plugin_0 magellon_fft_plugin
  magellon_topaz_plugin magellon_template_picker_plugin magellon_stack_maker_plugin
  magellon_can_classifier_plugin magellon_ptolemy_plugin)

mode=branch
case "${1:-}" in
  --working-tree) mode=tree; shift ;;
  --branch) mode=branch; shift ;;
  --down|--status) mode="${1#--}"; shift ;;
esac

if [ "$mode" = tree ]; then
  SRC="$LIVE_REPO"
else
  SRC="$WORKTREE"
fi

# Test paths (no secrets; compose reads the passwords from Docker/.env itself).
set -a; . "$HERE/test.env"; set +a

compose() {
  docker compose -p magellon-test \
    --project-directory "$SRC/Docker" \
    --env-file "$LIVE_REPO/Docker/.env" --env-file "$HERE/test.env" \
    -f "$SRC/Docker/docker-compose.yml" \
    -f "$LIVE_REPO/Docker/docker-compose.motioncor-gpu.generated.yml" \
    -f "$LIVE_REPO/Docker/docker-compose.ctf-scale.generated.yml" \
    -f "$HERE/docker-compose.test.yml" "$@"
}

if [ "$mode" = down ]; then compose down; exit 0; fi
if [ "$mode" = status ]; then compose ps; exit 0; fi

# --- source code -------------------------------------------------------------
# The branch checkout is *detached* at origin/testing, so it never holds the
# `testing` branch itself: you can still `git switch testing` in your own folder.
if [ "$mode" = branch ]; then
  git -C "$LIVE_REPO" fetch --quiet origin "$BRANCH" 2>/dev/null || true
  if git -C "$LIVE_REPO" rev-parse --verify --quiet "origin/$BRANCH" >/dev/null; then
    REF="origin/$BRANCH"
  else
    REF="$BRANCH"; echo "NOTE: '$BRANCH' is not on GitHub yet; using the local branch."
  fi
  if [ ! -e "$WORKTREE/.git" ]; then
    echo "Creating a checkout for the test copy at $WORKTREE"
    git -C "$LIVE_REPO" worktree add --detach "$WORKTREE" "$REF"
  else
    git -C "$WORKTREE" checkout --quiet --detach "$(git -C "$LIVE_REPO" rev-parse "$REF")"
  fi
fi
SHA="$(git -C "$SRC" rev-parse --short=8 HEAD)"
DIRTY=""; [ "$mode" = tree ] && ! git -C "$SRC" diff --quiet HEAD && DIRTY=" + uncommitted changes"
echo "Source: $SRC @ $SHA$DIRTY"

# --- folders (first run only creates what is missing) -------------------------
mkdir -p "$MAGELLON_HOME_PATH" "$MAGELLON_JOBS_PATH" \
  "$MAGELLON_HOME_PATH/plugins" "$MAGELLON_HOME_PATH/plugin_packages" "$MAGELLON_HOME_PATH/messages"
[ -d "$MAGELLON_HOME_PATH/templates" ] || cp -r "$MAGELLON_LIVE_HOME_PATH/templates" "$MAGELLON_HOME_PATH/templates"
"$HERE/link-live-sessions.sh"
if [ ! -d "$MAGELLON_DB_DIR/data" ]; then
  mkdir -p "$MAGELLON_DB_DIR/data" "$MAGELLON_DB_DIR/conf" "$MAGELLON_DB_DIR/init"
  cp "$LIVE_REPO/services/mysql/init/magellon01db.sql" "$MAGELLON_DB_DIR/init/"
  chmod 777 "$MAGELLON_DB_DIR" "$MAGELLON_DB_DIR/data" "$MAGELLON_DB_DIR/conf" "$MAGELLON_DB_DIR/init"
  FIRST_DB=1
fi

# --- build and start -----------------------------------------------------------
if [ "$#" -gt 0 ]; then targets=("$@"); else targets=("${SERVICES_ALL[@]}"); fi
compose build "${targets[@]}"
# Infrastructure first: plugins connect to RabbitMQ once at start and don't
# retry, so they must only start once the broker is ready.
infra=(); rest=()
for t in "${targets[@]}"; do
  case "$t" in mysql|rabbitmq|nats|dragonfly) infra+=("$t") ;; *) rest+=("$t") ;; esac
done
[ "${#infra[@]}" -gt 0 ] && compose up -d --no-deps "${infra[@]}"
echo "Waiting for the test RabbitMQ..."
for _ in $(seq 1 90); do
  docker exec magellon-rabbitmq-test rabbitmq-diagnostics -q check_port_connectivity >/dev/null 2>&1 && break
  sleep 2
done
[ "${#rest[@]}" -gt 0 ] && compose up -d --no-deps "${rest[@]}"
# The web proxy looks the backend up once at start: restart it after the backend.
case " ${targets[*]} " in *" backend "*) compose restart web ;; esac

if [ "${FIRST_DB:-0}" = 1 ]; then
  echo "New test database: copying the live database into it..."
  "$HERE/refresh-test-db.sh"
fi
# --- label the build with its commit (for promote.sh) ------------------------
STATE_DIR="$(dirname "$MAGELLON_HOME_PATH")/state"; mkdir -p "$STATE_DIR"
if [ "$mode" = branch ]; then
  # Two labels per image: the commit (for people) and the code content (git
  # tree), so a merge commit on main with exactly this code finds this build.
  TREE="$(git -C "$SRC" rev-parse --short=8 'HEAD^{tree}')"
  for img in $(compose config --images "${targets[@]}" | grep ':test$'); do
    docker tag "$img" "${img%:test}:$SHA"
    docker tag "$img" "${img%:test}:tree-$TREE"
  done
  echo "Images labelled :$SHA and :tree-$TREE (promote.sh can put exactly this build live)."
  # Keep the labels of the last 5 deploys here, plus whatever is live or previous.
  echo "$SHA tree-$TREE" >> "$STATE_DIR/deployed-commits"
  keep="$(tail -n 5 "$STATE_DIR/deployed-commits" | tr ' ' '\n'; cat "$STATE_DIR/live-labels" "$STATE_DIR/previous-labels" 2>/dev/null | tr ' ' '\n' || true)"
  for old in $(tr ' ' '\n' < "$STATE_DIR/deployed-commits" | sort -u); do
    grep -qx "$old" <<<"$keep" && continue
    docker images --format '{{.Repository}}:{{.Tag}}' | grep ":$old$" | xargs -r docker rmi >/dev/null 2>&1 || true
  done
fi
echo "$(date -Is) $mode $SHA$DIRTY" >> "$STATE_DIR/test-deploys.log"
echo "$SHA$DIRTY" > "$STATE_DIR/test-current"

# --- quick health check (the backend needs a moment after a restart) ----------
ok=0
for _ in $(seq 1 24); do
  w=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:18080/)
  l=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:18080/socket.io/?EIO=4&transport=polling")
  [ "$w" = 200 ] && [ "$l" = 200 ] && { ok=1; break; }
  sleep 5
done
[ "$ok" = 1 ] || echo "CHECK FAILED: web page $w, live updates $l (after 2 minutes)"
compose ps --format 'table {{.Name}}\t{{.Status}}'
echo
[ "$ok" = 1 ] && echo "Test copy is up at $SHA$DIRTY." || echo "Test copy started with problems (see above)."
echo "Open: http://localhost:18080  (via: ssh -L 18080:localhost:18080 <you>@$(hostname -f))"
[ "$ok" = 1 ]
