#!/usr/bin/env bash
# deploy-vps.sh — full medwiss-db deploy to the VPS (playbook slices 2/3/5).
# Usage: scripts/deploy-vps.sh [--dry-run]
# Backend + frontend as a whole; writes /srv/medwiss/.git-revision so the
# fleet dashboard shows the deployed git sha.
set -euo pipefail

cd "$(dirname "$0")/.."
APP="$PWD"
# Host and port stay out of git. This checkout keeps them in .private/deploy.env.
PRIVATE_ENV="$APP/.private/deploy.env"
if [ -f "$PRIVATE_ENV" ]; then
  set -a
  . "$PRIVATE_ENV"
  set +a
fi
: "${MEDWISS_DEPLOY_HOST:?Set MEDWISS_DEPLOY_HOST in .private/deploy.env}"
: "${MEDWISS_DEPLOY_PORT:?Set MEDWISS_DEPLOY_PORT in .private/deploy.env}"
RSH="ssh -p ${MEDWISS_DEPLOY_PORT}"
HOST="$MEDWISS_DEPLOY_HOST"
DEST="$HOST:/srv/medwiss/app/"
RP='sudo -u medwiss rsync'
DRY=""

[ "${1:-}" = "--dry-run" ] && DRY="--dry-run"

# .git-revision claims HEAD — refuse to ship anything else.
if [ -z "$DRY" ] && [ -n "$(git status --porcelain)" ]; then
  echo "ERROR: working tree not clean. Commit or stash first." >&2
  exit 1
fi

SHA="$(git rev-parse HEAD)"
echo "=== medwiss deploy $(date +%Y%m%d_%H%M%S) sha=$SHA ==="

# Slice 2 — app tree (never .env; never pip). --delete on code dirs only;
# excluded files are kept, and data/ also holds files created on the VPS.
rsync -a $DRY --delete -e "$RSH" --rsync-path="$RP" \
  --exclude '.venv' --exclude '__pycache__' --exclude '.env' \
  "$APP/api/" "$DEST/api/"
rsync -a $DRY --delete -e "$RSH" --rsync-path="$RP" --exclude '__pycache__' "$APP/search/"   "$DEST/search/"
rsync -a $DRY --delete -e "$RSH" --rsync-path="$RP" --exclude '__pycache__' "$APP/pipeline/" "$DEST/pipeline/"
rsync -a $DRY --delete -e "$RSH" --rsync-path="$RP" --exclude '__pycache__' "$APP/config/"   "$DEST/config/"
rsync -a $DRY --delete -e "$RSH" --rsync-path="$RP" --exclude '__pycache__' "$APP/database/" "$DEST/database/"
rsync -a $DRY -e "$RSH" --rsync-path="$RP" --exclude 'ddi/ddinter_*.csv' --exclude 'ddi/basg_*.csv' "$APP/data/" "$DEST/data/"
rsync -a $DRY -e "$RSH" --rsync-path="$RP" "$APP/pyproject.toml" "$APP/uv.lock" "$APP/CHANGELOG.md" "$DEST"

# New or removed Python deps: frozen sync against the lock we just copied.
# Side effects after the rsynces stay dry-run-gated: --dry-run must not write
# the revision file or restart services on old code.
if [ -z "$DRY" ]; then
  ssh -p "$MEDWISS_DEPLOY_PORT" "$HOST" 'sudo -u medwiss bash -lc "cd /srv/medwiss/app && UV_PYTHON_PREFERENCE=system uv sync --frozen"'
fi

# Slice 3 — SPA build on tux, rsync static
( cd ui && bun run build )
rsync -a $DRY --delete -e "$RSH" --rsync-path="$RP" "$APP/ui/build/" "$HOST:/srv/medwiss/build/"

if [ -z "$DRY" ]; then
  # Deployed git sha for the fleet dashboard (medwiss-serve /healthz git field)
  echo -n "$SHA" | $RSH "$HOST" 'sudo tee /srv/medwiss/.git-revision >/dev/null'

  # Slice 5 — restart + active check (no UI checks; boss verifies the app)
  $RSH "$HOST" 'sudo systemctl restart medwiss-api medwiss-web && systemctl is-active medwiss-api medwiss-web postgresql'

  # is-active right after a restart also passes for a unit that then crashes.
  HEALTH_URL="https://$($RSH -G "$HOST" | awk '/^hostname /{print $2}'):8040/healthz"
  HEALTH=""
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    sleep 2
    HEALTH="$(curl -kfsS --max-time 5 "$HEALTH_URL" 2>/dev/null || true)"
    [[ "$HEALTH" == *'"ok":true'*"$SHA"* ]] && break
  done
  if [[ "$HEALTH" != *'"ok":true'*"$SHA"* ]]; then
    echo "ERROR: health check failed or old revision live: ${HEALTH:-no answer}" >&2
    exit 1
  fi
  echo "healthy: $HEALTH"

  # /healthz only covers the web server. This call goes through it to the API and
  # the database; the API needs several seconds to start.
  API_URL="${HEALTH_URL%/healthz}/api/v1/stats/overview"
  API_OK=""
  for _ in {1..30}; do
    if curl -kfsS --max-time 5 -o /dev/null "$API_URL" 2>/dev/null; then API_OK=1; break; fi
    sleep 2
  done
  if [ -z "$API_OK" ]; then
    echo "ERROR: web server is up but the API does not answer: $API_URL" >&2
    echo "Check: journalctl -u medwiss-api" >&2
    exit 1
  fi
  echo "API healthy: $API_URL"
fi
echo "=== done (sha=$SHA) ==="
