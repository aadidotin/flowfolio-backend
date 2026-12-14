#!/usr/bin/env bash
# deploy.sh - Python (uv) project deployment script.
#
# Uploads only committed files (no .git, no .env), lets uv build the
# environment on the server from uv.lock, switches the live version,
# runs database migrations, restarts the service, health-checks it,
# and rolls back automatically if the app is not healthy.

set -euo pipefail

# ---------- Settings: edit these lines ----------

SERVER="home_server"                    # SSH host alias from ~/.ssh/config
APP="flowfolio_api"                     # systemd service name and folder under /srv
HOST="api.flowfolio.emmitone.in"        # Same name as server_name in Nginx
PORT=8000                               # Must match the systemd service port
HEALTH_PATH="/"                         # URL path returning 200 when healthy
BRANCH="main"                           # Only deploy from this branch
TEST_CMD=""                             # Optional local test command, e.g. "uv run pytest -q"
MIGRATE="yes"                           # yes = run alembic upgrade head; no = skip

# ------------------------------------------------

KEEP=5                                  # Releases to keep on server
HEALTH_TRIES=10                         # Health check attempts
HEALTH_WAIT=2                           # Seconds between attempts

BASE="/srv/$APP"
UV_PYTHON_DIR="/opt/uv/python"

cd "$(dirname "$0")"
REL="$(date +%Y%m%d-%H%M%S)"
RELDIR="$BASE/releases/$REL"

say() {
    printf '\n==> %s\n' "$*"
}

die() {
    printf 'ERROR: %s\n' "$*" >&2
    exit 1
}

# 1. Pre-flight checks
say "Pre-flight checks"
[ -f pyproject.toml ] || die "pyproject.toml not found in this folder"
git ls-files --error-unmatch uv.lock >/dev/null 2>&1 \
    || die "uv.lock is missing or not committed (run: uv lock, then commit it)"

[ "$(git branch --show-current)" = "$BRANCH" ] \
    || die "not on branch '$BRANCH'"

[ -z "$(git status --porcelain)" ] \
  || die "uncommitted changes - commit or stash first"
if git ls-files --error-unmatch .env >/dev/null 2>&1; then
  die ".env is tracked by Git and would be uploaded. Run: git rm --cached .env, add it to .gitignore, and change any secrets it held"
fi
[ -z "$(git ls-files .venv | head -n 1)" ] \
  || die ".venv is tracked by Git. Run: git rm -r --cached .venv, and add it to .gitignore"
ssh -o ConnectTimeout=10 -o BatchMode=yes "$SERVER" true \
  || die "cannot reach $SERVER (is Tailscale running?)"
ssh "$SERVER" "[ -d '$BASE/releases' ]" \
  || die "$BASE/releases does not exist on the server"
ssh "$SERVER" "[ ! -e '$BASE/current' ] || [ -L '$BASE/current' ]" \
  || die "$BASE/current is a real folder, not a link. Move it aside once (mv current current.old) and run again"
ssh "$SERVER" "command -v uv >/dev/null" \
  || die "uv is not installed on the server"
ssh "$SERVER" "[ -d '$UV_PYTHON_DIR' ] && [ -w '$UV_PYTHON_DIR' ]" \
  || die "$UV_PYTHON_DIR is missing or not writable by your server user"
ssh "$SERVER" "sudo -n -l systemctl restart '$APP.service' >/dev/null 2>&1" \
  || die "the sudo rule for restarting $APP.service is missing on the server"

# Migration configuration checks
RUN_MIGRATE=0

case "$MIGRATE" in
    yes)
        RUN_MIGRATE=1

        git ls-files --error-unmatch alembic.ini >/dev/null 2>&1 \
            || die "MIGRATE=\"yes\" but alembic.ini is not committed in the project root"

        ;;
    no)
        ;;
    *)
        die "MIGRATE must be \"yes\" or \"no\""
        ;;
esac

# 2. Optional tests on your laptop
if [ -n "$TEST_CMD" ]; then
    say "Running tests"
    eval "$TEST_CMD"
fi

# 3. Upload only committed files into a new release folder
say "Uploading code to $SERVER:$RELDIR"
PREV="$(ssh "$SERVER" "if [ -L '$BASE/current' ]; then readlink -f '$BASE/current'; fi")"
if ! git archive --format=tar HEAD | ssh "$SERVER" "mkdir -p '$RELDIR' && tar -x --no-same-owner -C '$RELDIR'"; then
    ssh "$SERVER" "rm -rf '$RELDIR'" || true
    die "upload failed - the live site was not changed"
fi

# 4. Let uv build the environment from uv.lock
say "Installing Python and dependencies with uv on the server"
if ! ssh "$SERVER" "cd '$RELDIR' && UV_PYTHON_INSTALL_DIR='$UV_PYTHON_DIR' UV_PYTHON_PREFERENCE=only-managed uv sync --locked --no-dev --compile-bytecode"; then
    ssh "$SERVER" "rm -rf '$RELDIR'" || true
    die "uv sync failed - the live site was not changed (if it mentions the lockfile, run: uv lock, commit, deploy again)"
fi

# Verify Alembic is installed in the production environment
if [ "$RUN_MIGRATE" -eq 1 ] && ! ssh "$SERVER" "[ -x '$RELDIR/.venv/bin/alembic' ]"; then
    ssh "$SERVER" "rm -rf '$RELDIR'" || true
    die "alembic is not installed in the production environment. Add it with: uv add alembic (not --dev), commit, and deploy again"
fi

# 5. Switch the live link and restart the service
switch_to() {
  ssh "$SERVER" "ln -sfn '$1' '$BASE/current.tmp' && mv -Tf '$BASE/current.tmp' '$BASE/current'"
}
restart_app() {
  ssh "$SERVER" "sudo -n systemctl restart '$APP.service'"
}
healthy() {
  ssh "$SERVER" "for _ in \$(seq 1 $HEALTH_TRIES); do curl -fsS --max-time 5 -o /dev/null 'http://127.0.0.1:$PORT$HEALTH_PATH' && exit 0; sleep $HEALTH_WAIT; done; exit 1"
}

say "Switching live version"

switch_to "$RELDIR"

# Run migrations directly using the new release's virtual environment.
# The old application keeps serving traffic while migrations run.
if [ "$RUN_MIGRATE" -eq 1 ]; then
    say "Running database migrations (alembic upgrade head)"

    # if ! ssh "$SERVER" "cd '$RELDIR' && .venv/bin/alembic upgrade head"; then
    if ! ssh "$SERVER" "cd '$RELDIR' && set -a && source /etc/$APP/.env && set +a && .venv/bin/alembic upgrade head"; then
        echo "Migration FAILED."

        if [ -n "$PREV" ]; then
            switch_to "$PREV"
            ssh "$SERVER" "rm -rf '$RELDIR'" || true
            echo "Reverted to $PREV. The running app was not restarted."
        else
            echo "No previous release to revert to."
        fi

        exit 1
    fi

    echo "Migrations completed successfully."
fi

say "Restarting $APP"

restart_app

# 6. Health check; roll back if the app does not come up
say "Health check"
if ! healthy; then
  echo "Health check FAILED. Recent logs:"
  ssh "$SERVER" "journalctl -u '$APP.service' -n 25 --no-pager" || true
  if [ -n "$PREV" ]; then
    switch_to "$PREV"
    restart_app
    if healthy; then
      echo "Rolled back to $PREV and it is healthy."
      ssh "$SERVER" "rm -rf '$RELDIR'" || true
    else
      echo "Rolled back to $PREV, but it is still unhealthy. Check the logs above."
    fi
  else
    echo "No previous release to roll back to."
  fi
  exit 1
fi

# 7. Keep only the newest releases
say "Cleaning old releases (keeping $KEEP)"
ssh "$SERVER" "cd '$BASE/releases' && ls -1dt -- */ | tail -n +$((KEEP + 1)) | xargs -r rm -rf --"

# 8. Final check through the public address
say "Deployed $REL"
if curl -fsS --max-time 15 -o /dev/null "https://$HOST$HEALTH_PATH"; then
  echo "Public URL OK: https://$HOST"
else
  echo "Deployed, but https://$HOST is not reachable yet (check the Cloudflare route and DNS)."
fi