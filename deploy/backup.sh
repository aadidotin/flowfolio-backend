#!/usr/bin/env bash
# Backs up the database (pg_dump custom format) and the uploaded files, then
# deletes backups older than RETENTION_DAYS. Run nightly (note-maker-backup.timer).
#
#   ENV_FILE        settings file with DATABASE_* and UPLOAD_DIR (default /etc/note-maker/api.env)
#   BACKUP_DIR      where backups go (default /var/backups/note-maker)
#   RETENTION_DAYS  how long to keep them (default 14)
#
# Produces BACKUP_DIR/<UTC timestamp>/{database.dump,upload.tar.gz,SHA256SUMS}.
# Copy BACKUP_DIR off the server (another machine or object storage): a backup
# on the same disk does not survive losing that disk.
set -euo pipefail

ENV_FILE="${ENV_FILE:-/etc/note-maker/api.env}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/note-maker}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"

set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a
UPLOAD_DIR="${UPLOAD_DIR:-upload}"

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
target="$BACKUP_DIR/$stamp"
partial="$BACKUP_DIR/.$stamp.partial"
umask 077
mkdir -p "$partial"
trap 'rm -rf "$partial"' EXIT

# Consistent snapshot of the database, compressed; restorable with pg_restore.
PGPASSWORD="$DATABASE_PASSWORD" pg_dump \
    --host="$DATABASE_HOST" --port="$DATABASE_PORT" --username="$DATABASE_USER" \
    --format=custom --no-owner --file="$partial/database.dump" "$DATABASE_NAME"

# Files after the dump: a file uploaded in between is kept (harmless; maintenance
# removes it after a restore if its row is missing), never the other way round.
if [ -d "$UPLOAD_DIR" ]; then
    tar --create --gzip --file="$partial/upload.tar.gz" --directory="$UPLOAD_DIR" --exclude='*.part' .
else
    tar --create --gzip --file="$partial/upload.tar.gz" --files-from=/dev/null
fi

(cd "$partial" && sha256sum database.dump upload.tar.gz > SHA256SUMS)
mv "$partial" "$target"
trap - EXIT

find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -name '20*' -mtime +"$RETENTION_DAYS" -exec rm -rf {} +
echo "Backup written to $target"
