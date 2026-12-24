#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) and __debug__ else 1)' || {
  echo "Use Python 3.10+ without optimization" >&2; exit 1;
}
case "${1:-}" in
 verify-archive) exec python3 scripts/verify.py "${2:-results/primary}" ;;
 smoke|full) ;;
 *) echo "Use smoke, full or verify-archive [directory]" >&2; exit 2 ;;
esac
if [[ ! -f vendor/zveno/.git || "$(git rev-parse HEAD:vendor/zveno)" != "$(git -C vendor/zveno rev-parse HEAD)" ]]; then
  echo "Missing or mismatched zveno. Run git submodule update --init" >&2; exit 1
fi
docker compose version >/dev/null || { echo "Install Docker with Compose v2 or newer" >&2; exit 1; }
for image in $(python3 -c 'from experiments.db import IMAGES;print(*IMAGES.values())'); do
  docker image inspect "$image" >/dev/null 2>&1 || docker pull "$image"
done
test -z "$(git status --porcelain --ignore-submodules=none)" || { echo "Use a clean checkout" >&2; exit 1; }
unset LAB_IMAGE
docker compose build runner
docker compose run --rm --no-deps -e LOAD_TEST=1 runner
python3 -m unittest discover -s tests
exec python3 -u scripts/run.py "$1" "${2:-out/$1-$(date -u +%Y%m%dT%H%M%SZ)}"
