#!/usr/bin/env bash
# Replaces the database with a dump written by scripts/backup.sh, then applies the migrations newer than
# the dump. Stop `mi serve` and `mi index` first: it refuses while anything is connected to the database.
#
# The dump is restored into a new database, which then takes the current one's place. A dump that fails
# to restore leaves the current database as it was.
#
#   scripts/restore.sh data/backups/meeting-indexer-2026-12-06-101500.dump
set -euo pipefail

file="${1:?usage: scripts/restore.sh <file.dump>}"
[[ -f "$file" ]] || {
	echo "No such file: $file" >&2
	exit 1
}
cd "$(dirname "$0")/.."

read -r -p "Replace the database with $(basename "$file")? What it holds now is lost unless it is backed up. [y/N] " answer
[[ "$answer" == [yY] ]] || {
	echo "Cancelled." >&2
	exit 1
}

# Runs in the db container, with the dump on stdin. $POSTGRES_USER and $POSTGRES_DB are the container's.
restore='
set -eu
export PGOPTIONS="-c client_min_messages=warning"
new="${POSTGRES_DB}_restoring"
in_use=$(psql -U "$POSTGRES_USER" -d postgres -tAc "SELECT count(*) FROM pg_stat_activity WHERE datname = '\''$POSTGRES_DB'\''")
if [ "$in_use" != 0 ]; then
	echo "The database is in use: stop mi serve and mi index first." >&2
	exit 1
fi
dropdb -U "$POSTGRES_USER" --if-exists "$new"
createdb -U "$POSTGRES_USER" "$new"
if ! pg_restore -U "$POSTGRES_USER" -d "$new" --no-owner --exit-on-error; then
	dropdb -U "$POSTGRES_USER" "$new"
	echo "The dump could not be restored. The database was not changed." >&2
	exit 1
fi
dropdb -U "$POSTGRES_USER" "$POSTGRES_DB"
psql -U "$POSTGRES_USER" -d postgres -qc "ALTER DATABASE \"$new\" RENAME TO \"$POSTGRES_DB\""
'
docker compose exec -T db sh -c "$restore" <"$file"
docker compose run --rm migrate
echo "Restored $(basename "$file")."
