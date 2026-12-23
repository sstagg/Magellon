#!/usr/bin/env bash
# Make every live session folder visible in the test copy, read-only.
# Each entry in the test home becomes a link to /magellon-live/<name>, the
# live home mounted read-only inside the test containers. Folders the test
# copy writes to itself (plugins, templates, messages…) are left alone.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
set -a; . "$HERE/test.env"; set +a

OWN="plugins plugin_packages templates messages exports testing ops_events.jsonl"
added=0
for path in "$MAGELLON_LIVE_HOME_PATH"/*; do
  name="$(basename "$path")"
  case " $OWN " in *" $name "*) continue ;; esac
  target="$MAGELLON_HOME_PATH/$name"
  if [ ! -e "$target" ] && [ ! -L "$target" ]; then
    ln -s "/magellon-live/$name" "$target"
    added=$((added + 1))
  fi
done
echo "Live sessions linked read-only into the test copy (new links: $added)."
