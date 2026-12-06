#!/usr/bin/env bash
# Dumps the database to data/backups/, or to the folder given, as one file that scripts/restore.sh reads.
# pg_dump runs inside the db container, so its version always matches the server's.
#
#   scripts/backup.sh                     # data/backups/meeting-indexer-2026-12-06-101500.dump
#   scripts/backup.sh /Volumes/Backup     # another disk
set -euo pipefail

dir="${1:-$(dirname "$0")/../data/backups}"
mkdir -p "$dir"
dir="$(cd "$dir" && pwd)"
cd "$(dirname "$0")/.."

file="$dir/meeting-indexer-$(date +%Y-%m-%d-%H%M%S).dump"
partial="$file.partial"
trap 'rm -f "$partial"' EXIT

# --format=custom is compressed, and pg_restore can restore it into a database of any name.
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom' >"$partial"
mv "$partial" "$file"
echo "$file ($(du -h "$file" | cut -f1))"
