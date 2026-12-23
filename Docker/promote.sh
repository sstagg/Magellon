#!/usr/bin/env bash
# Put a tested build on the LIVE site — the exact images the test copy ran.
#
#   ./promote.sh v2026.12.05      a release tag (or a commit) that is on main
#   ./promote.sh --rollback       go back to what was live before the last promote
#   ./promote.sh --status         what is live now, and the release history
#   add --dry-run to see what would happen without changing anything
#   add --force to skip the safety checks (merged into main / no import running)
#
# How it works: Docker/test/deploy-test.sh labels every image it builds from
# the `testing` branch with the commit and with the code content (git tree),
# e.g. magellon-core-image:tree-1a2b3c4d. Promoting points the live label
# (:latest) at the images built from exactly the same code, and recreates only
# the live containers whose image changed. Nothing is rebuilt.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIVE_REPO="$(cd "$HERE/.." && pwd)"
RELEASE_WT="${MAGELLON_RELEASE_WORKTREE:-$(dirname "$LIVE_REPO")/Magellon-release}"
STATE_DIR="/gpfs/research/cryo_magellon/Magellon/test/state"
HISTORY="/gpfs/research/cryo_magellon/Magellon/releases.log"
mkdir -p "$STATE_DIR"

# Images built from source; live uses them as :latest.
IMAGES=(magellon-core-image magellon-react-app-image magellon_motioncor_plugin_image
  magellon_ctf_plugin_image magellon_fft_plugin_image magellon_topaz_plugin_image
  magellon_template_picker_plugin_image magellon_stack_maker_plugin_image
  magellon_can_classifier_plugin_image magellon_ptolemy_plugin_image)

dry=0; force=0; args=()
for a in "$@"; do
  case "$a" in --dry-run) dry=1 ;; --force) force=1 ;; *) args+=("$a") ;; esac
done
set -- "${args[@]:-}"
run() { if [ "$dry" = 1 ]; then echo "  [dry-run] $*"; else "$@"; fi; }

live_compose() {   # $1 = source dir holding Docker/ (the release checkout)
  local src="$1"; shift
  docker compose -p docker --project-directory "$src/Docker" \
    --env-file "$LIVE_REPO/Docker/.env" \
    -f "$src/Docker/docker-compose.yml" \
    -f "$LIVE_REPO/Docker/docker-compose.motioncor-gpu.generated.yml" \
    -f "$LIVE_REPO/Docker/docker-compose.ctf-scale.generated.yml" \
    --profile proxy "$@"
}

live_services_for_images() {   # live services that run one of IMAGES
  live_compose "$1" config --format json | python3 -c '
import json, sys
imgs = set(sys.argv[1:]); c = json.load(sys.stdin)
print(" ".join(n for n, s in c["services"].items() if (s.get("image") or "").split(":")[0] in imgs))' "${IMAGES[@]}"
}

health() {
  local code; code="$(curl -sk -o /dev/null -w '%{http_code}' https://magellon.rcc.fsu.edu/ || true)"
  echo "Live site answers: $code"; [ "$code" = 200 ]
}

if [ "${1:-}" = --status ]; then
  echo "Live now:      $(cat "$STATE_DIR/live-commit" 2>/dev/null || echo 'not promoted yet (built by hand)')"
  echo "Previous:      $(cat "$STATE_DIR/previous-commit" 2>/dev/null || echo '-')"
  echo "On test copy:  $(cat "$STATE_DIR/test-current" 2>/dev/null || echo '-')"
  echo; echo "History:"; tail -n 10 "$HISTORY" 2>/dev/null || echo "  (none)"
  exit 0
fi

if [ "${1:-}" = --rollback ]; then
  prev="$(cat "$STATE_DIR/previous-commit" 2>/dev/null || true)"
  [ -n "$prev" ] || { echo "Nothing to roll back to." >&2; exit 1; }
  for img in "${IMAGES[@]}"; do
    docker image inspect "$img:previous" >/dev/null 2>&1 || { echo "Missing $img:previous; can't roll back." >&2; exit 1; }
  done
  src="$RELEASE_WT"; [ -e "$src/.git" ] || src="$LIVE_REPO"
  echo "Rolling the live site back to: $prev"
  cur="$(cat "$STATE_DIR/live-commit" 2>/dev/null || echo unknown)"
  for img in "${IMAGES[@]}"; do
    run docker tag "$img:latest" "$img:rollback-tmp"
    run docker tag "$img:previous" "$img:latest"
    run docker tag "$img:rollback-tmp" "$img:previous"
    run docker rmi "$img:rollback-tmp" >/dev/null
  done
  # shellcheck disable=SC2046
  run live_compose "$src" up -d --no-deps $(live_services_for_images "$src")
  if [ "$dry" = 0 ]; then
    echo "$prev" > "$STATE_DIR/live-commit"; echo "$cur" > "$STATE_DIR/previous-commit"
    { mv "$STATE_DIR/live-labels" "$STATE_DIR/labels.tmp"; mv "$STATE_DIR/previous-labels" "$STATE_DIR/live-labels"; mv "$STATE_DIR/labels.tmp" "$STATE_DIR/previous-labels"; } 2>/dev/null || true
    echo "$(date -Is) ROLLBACK to $prev (was $cur) by $(id -un)" >> "$HISTORY"
    sleep 10; health
  fi
  exit 0
fi

ref="${1:-}"
[ -n "$ref" ] || { sed -n '2,12p' "$0"; exit 1; }

git -C "$LIVE_REPO" fetch --quiet --tags origin 2>/dev/null || echo "NOTE: could not reach GitHub; using local refs."
sha="$(git -C "$LIVE_REPO" rev-parse --short=8 "$ref^{commit}")"
tree="tree-$(git -C "$LIVE_REPO" rev-parse --short=8 "$ref^{tree}")"
echo "Promoting $ref = commit $sha (code $tree)"

# 1. It must be released through main.
main_ref="origin/main"; git -C "$LIVE_REPO" rev-parse --verify --quiet "$main_ref" >/dev/null || main_ref="main"
if ! git -C "$LIVE_REPO" merge-base --is-ancestor "$sha" "$main_ref"; then
  echo "STOP: $sha is not on $main_ref. Merge testing into main first." >&2
  [ "$force" = 1 ] || exit 1
fi

# 2. The test copy must have built exactly this code (what the testers tried).
#    Matched by code content, so a merge commit with identical code counts.
missing=()
for img in "${IMAGES[@]}"; do docker image inspect "$img:$tree" >/dev/null 2>&1 || missing+=("$img"); done
if [ "${#missing[@]}" -gt 0 ]; then
  echo "STOP: the test copy never built this exact code ($tree is missing for: ${missing[*]})." >&2
  echo "      Deploy it to the test copy first (Docker/test/deploy-test.sh), let it be tested, then promote." >&2
  exit 1
fi

# 3. Don't cut an import off halfway.
running="$(docker exec magellon-mysql_container sh -c 'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" -N "$MYSQL_DATABASE" -e "select count(*) from import_job_queue where status in (\"running\",\"stopping\")"' 2>/dev/null || echo "?")"
if [ "$running" != 0 ]; then
  echo "STOP: $running import(s) running on the live site. Wait for them, or use --force." >&2
  [ "$force" = 1 ] || exit 1
fi

# 4. A checkout of the release, for its compose files.
if [ ! -e "$RELEASE_WT/.git" ]; then
  run git -C "$LIVE_REPO" worktree add --detach "$RELEASE_WT" "$sha"
else
  run git -C "$RELEASE_WT" checkout --quiet --detach "$sha"
fi
src="$RELEASE_WT"; [ "$dry" = 1 ] && [ ! -e "$RELEASE_WT/.git" ] && src="$LIVE_REPO"

# 5. Keep what is live now as :previous, then point :latest at the tested build.
cur="$(cat "$STATE_DIR/live-commit" 2>/dev/null || echo "before-$sha")"
for img in "${IMAGES[@]}"; do
  run docker tag "$img:latest" "$img:previous"
  run docker tag "$img:$tree" "$img:latest"
done
services="$(live_services_for_images "$src")"
echo "Recreating live services: $services"
# shellcheck disable=SC2086
run live_compose "$src" up -d --no-deps $services

if [ "$dry" = 1 ]; then echo "Dry run: nothing was changed."; exit 0; fi
echo "$sha" > "$STATE_DIR/live-commit"; echo "$cur" > "$STATE_DIR/previous-commit"
cp "$STATE_DIR/live-labels" "$STATE_DIR/previous-labels" 2>/dev/null || true
echo "$sha $tree" > "$STATE_DIR/live-labels"
echo "$(date -Is) PROMOTE $ref ($sha) (was $cur) by $(id -un)" >> "$HISTORY"
sleep 10
if health; then echo "Live is now $ref ($sha). To undo: ./promote.sh --rollback"
else echo "WARNING: the live site isn't answering 200. Check it, or roll back: ./promote.sh --rollback" >&2; exit 1; fi
