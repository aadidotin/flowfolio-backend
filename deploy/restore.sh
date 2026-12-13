#!/usr/bin/env bash
# Restores a backup made by backup.sh into the database and upload directory
# named in ENV_FILE. Stop the API first (systemctl stop note-maker-api).
#
#   deploy/restore.sh /var/backups/note-maker/<timestamp>
#
# The target database must exist (it may be empty); existing objects in it are
# replaced. The upload directory's current contents are moved aside, not deleted.
set -euo pipefail

source_dir="${1:?usage: restore.sh <backup directory>}"
ENV_FILE="${ENV_FILE:-/etc/note-maker/api.env}"

set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a
UPLOAD_DIR="${UPLOAD_DIR:-upload}"

(cd "$source_dir" && sha256sum --check --quiet SHA256SUMS)

PGPASSWORD="$DATABASE_PASSWORD" pg_restore \
    --host="$DATABASE_HOST" --port="$DATABASE_PORT" --username="$DATABASE_USER" \
    --dbname="$DATABASE_NAME" --clean --if-exists --no-owner --exit-on-error \
    "$source_dir/database.dump"

if [ -e "$UPLOAD_DIR" ]; then
    mv "$UPLOAD_DIR" "$UPLOAD_DIR.before-restore.$(date -u +%Y%m%dT%H%M%SZ)"
fi
mkdir -p "$UPLOAD_DIR"
tar --extract --gzip --file="$source_dir/upload.tar.gz" --directory="$UPLOAD_DIR"
echo "Restored $source_dir. Run migrations if the code is newer: alembic upgrade head"
