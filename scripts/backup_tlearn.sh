#!/usr/bin/env bash
# THLearn/TLearn backup (Production Round 5; hardened in Stage 4.1 / CR-S4-5).
# READ-ONLY with respect to the running system: only pg_dump / psql SELECT / docker cp / redis-cli;
# it never stops or restarts a container and never overwrites an existing backup (timestamped directory).
#
#   bash scripts/backup_tlearn.sh              # full backup under <repo>/backups/<UTC timestamp>/
#   bash scripts/backup_tlearn.sh --prune N    # ALSO delete this script's backups older than the newest N
#                                              # (off by default; never touches non-backup directories)
#   bash scripts/backup_tlearn.sh --db-only    # PostgreSQL part only (no uploads, no Redis) -- used to test this
#                                              # script against a scratch database; recorded as scope=db-only
# Test/override environment (defaults = the real stack):
#   TLEARN_BACKUP_PG (tlearn-postgres)  TLEARN_BACKUP_API (tlearn-api)  TLEARN_BACKUP_REDIS (tlearn-redis)
#   TLEARN_BACKUP_DEST_ROOT (<repo>/backups)
#
# Files written (Stage 4.1):
#   database_revision.txt  alembic_version row(s) READ FROM THE BACKED-UP DATABASE itself, one per line
#   code_head.txt          `alembic heads` of the SOURCE CODE (what the code expects; NOT what the DB has)
#   MANIFEST.txt           created_utc, scope, database_revision(+status), code_head, toc_entries, ...
#   SHA256SUMS.txt         SHA-256 of every other file in the directory (check with `sha256sum -c`)
# If the database revision cannot be read the script stops BEFORE creating anything and writes no value.
# Older backups (alembic_head.txt only) stay valid: nothing here reads or rewrites them.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PG="${TLEARN_BACKUP_PG:-tlearn-postgres}"; API="${TLEARN_BACKUP_API:-tlearn-api}"; RD="${TLEARN_BACKUP_REDIS:-tlearn-redis}"
DEST_ROOT="${TLEARN_BACKUP_DEST_ROOT:-$ROOT/backups}"
PRUNE=""; DB_ONLY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --prune) PRUNE="${2:-}"; [ -n "$PRUNE" ] || { echo "ERROR: --prune needs a number" >&2; exit 64; }; shift 2 ;;
    --db-only) DB_ONLY=1; shift ;;
    *) echo "ERROR: unknown argument '$1'" >&2; exit 64 ;;
  esac
done
die(){ echo "ERROR: $*" >&2; exit 2; }

# ---- [0] read the database revision BEFORE touching anything on disk ---------------------------------------
# credentials come from the container's own environment; nothing is read from .env; stderr is shown trimmed
ERR="$(mktemp)"; trap 'rm -f "$ERR"' EXIT
if ! REV_RAW="$(docker exec "$PG" sh -c 'PGOPTIONS="-c default_transaction_read_only=on" psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -c "select version_num from alembic_version order by version_num"' 2>"$ERR")"; then
  die "cannot read alembic_version from '$PG' (database unreachable, or the table is missing): $(head -c 300 "$ERR" | tr '\n' ' ')"
fi
REV_READ_UTC="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
REV_COUNT=$(printf '%s\n' "$REV_RAW" | grep -c '[^[:space:]]' || true)
[ "$REV_COUNT" -ge 1 ] || die "alembic_version in '$PG' has no row: the database revision is unknown (refusing to write a made-up value)"
REV_STATUS=OK; [ "$REV_COUNT" -eq 1 ] || { REV_STATUS=MULTIPLE_HEADS; echo "WARNING: alembic_version has $REV_COUNT rows (multiple heads) -- all are recorded; resolve before any migration" >&2; }
while read -r r; do [[ -z "$r" || "$r" =~ ^[0-9a-zA-Z_]+$ ]] || die "unexpected alembic_version value (refusing to record it)"; done <<< "$REV_RAW"

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
DEST="$DEST_ROOT/$STAMP"
[ -e "$DEST" ] && { echo "refusing to overwrite $DEST"; exit 1; }
mkdir -p "$DEST"
printf '%s\n' "$REV_RAW" | grep '[^[:space:]]' > "$DEST/database_revision.txt"

echo "[1/6] PostgreSQL (pg_dump custom format; includes pgvector data)"
docker exec "$PG" sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc --no-owner' > "$DEST/postgres.dump"

echo "[2/6] Verify dump is a readable archive and its alembic_version equals the one read in step 0"
docker exec -i "$PG" pg_restore --list < "$DEST/postgres.dump" > "$DEST/postgres.toc.txt"
TOC_ENTRIES=$(grep -vc '^;' "$DEST/postgres.toc.txt" || true)
DUMP_REV=$(docker exec -i "$PG" pg_restore -a -t alembic_version -f - < "$DEST/postgres.dump" | awk '/^COPY public.alembic_version/{f=1;next} /^\\\./{f=0} f' | grep '[^[:space:]]' | sort)
if [ "$DUMP_REV" != "$(sort "$DEST/database_revision.txt")" ]; then
  die "revision inside the dump ('$DUMP_REV') differs from the one read before dumping -- the database changed during the backup; discard $DEST and retry"
fi

if [ "$DB_ONLY" -eq 1 ]; then
  SCOPE=db-only; echo "[3/6][4/6] skipped (--db-only)"
else
  SCOPE=full
  echo "[3/6] Uploads volume (slides, audio) via docker cp"
  mkdir -p "$DEST/uploads"
  docker cp "$API:/app/uploads/." "$DEST/uploads/" 2>/dev/null || echo "  (uploads empty or unreadable)"
  tar -czf "$DEST/uploads.tar.gz" -C "$DEST" uploads && rm -rf "$DEST/uploads"
  echo "[4/6] Redis snapshot (sessions/quota are ephemeral; copied for completeness)"
  docker exec "$RD" redis-cli BGSAVE >/dev/null || true
  sleep 2
  mkdir -p "$DEST/redis"; docker cp "$RD:/data/." "$DEST/redis/" 2>/dev/null || true
  tar -czf "$DEST/redis.tar.gz" -C "$DEST" redis && rm -rf "$DEST/redis"
fi

echo "[5/6] Project config that is NOT secret + code head (what the SOURCE expects, not what the DB has)"
[ "$DB_ONLY" -eq 1 ] || cp "$ROOT/docker-compose.yml" "$DEST/docker-compose.yml"
if CODE_HEAD="$(docker exec "$API" sh -c 'cd /app && alembic heads 2>/dev/null' 2>/dev/null | awk '{print $1}' | grep . )"; then :; else CODE_HEAD="UNAVAILABLE (could not run alembic in $API)"; fi
printf '%s\n' "$CODE_HEAD" > "$DEST/code_head.txt"
{
  echo "created_utc=$STAMP"
  echo "scope=$SCOPE"
  echo "database_revision_read_utc=$REV_READ_UTC"
  echo "database_revision=$(paste -sd, "$DEST/database_revision.txt")"
  echo "database_revision_rows=$REV_COUNT"
  echo "database_revision_status=$REV_STATUS"
  echo "revision_verified_inside_dump=yes"
  echo "code_head=$(paste -sd, "$DEST/code_head.txt")"
  echo "toc_entries=$TOC_ENTRIES"
  echo "note=.env is deliberately NOT included (secrets); keep a separate secured copy"
} > "$DEST/MANIFEST.txt"

echo "[6/6] SHA-256 manifest of every file, then verify it"
( cd "$DEST" && find . -maxdepth 1 -type f ! -name SHA256SUMS.txt -printf '%P\n' | sort | xargs sha256sum > SHA256SUMS.txt && sha256sum -c SHA256SUMS.txt >/dev/null ) \
  || die "checksum manifest failed to verify"
echo "OK -> $DEST  (database_revision=$(paste -sd, "$DEST/database_revision.txt") status=$REV_STATUS scope=$SCOPE)"; ls -la "$DEST"

if [ -n "$PRUNE" ]; then
  echo "pruning: keep newest $PRUNE"
  ls -1d "$DEST_ROOT"/2*T*Z 2>/dev/null | sort | head -n -"$PRUNE" | while read -r d; do echo "  removing $d"; rm -rf "$d"; done
fi
