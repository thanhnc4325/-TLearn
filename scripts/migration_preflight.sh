#!/usr/bin/env bash
# THLearn Stage 3.3: READ-ONLY final pre-flight for applying the 8-revision training/registry migration chain (CR-11).
# It changes NOTHING: no migration, no backup, no restart, no flag, no .env access. Exit 0 = every STOP
# condition is clear; non-zero = at least one STOP condition is active (do NOT migrate).
#
#   bash scripts/migration_preflight.sh [BACKUP_DIR]     (BACKUP_DIR defaults to the newest backups/2*T*Z)
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PG=tlearn-postgres; API=tlearn-api
EXPECT_BASE=674606aceb82; EXPECT_HEAD=h9d4f6b8c3e5a; EXPECT_REVISIONS=8
MAX_BACKUP_AGE_MIN=60; MAX_TXN_AGE_SEC=30
fail=0; ok(){ echo "  OK    $*"; }; stop(){ echo "  STOP  $*"; fail=1; }
RO='PGOPTIONS="-c default_transaction_read_only=on" psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At'
q(){ docker exec "$PG" sh -c "$RO -c \"$1\"" 2>/dev/null; }

echo "[1] schema revision and chain"
cur=$(docker exec "$API" sh -c 'cd /app && alembic current 2>/dev/null | tail -1' | awk '{print $1}')
[ "$cur" = "$EXPECT_BASE" ] && ok "alembic current = $cur" || stop "alembic current = '$cur' (expected $EXPECT_BASE)"
heads=$(docker exec "$API" sh -c 'cd /app && alembic heads 2>/dev/null' | awk '{print $1}' | tr '\n' ' ')
[ "$heads" = "$EXPECT_HEAD " ] && ok "single head = $EXPECT_HEAD" || stop "heads = '$heads' (expected single $EXPECT_HEAD)"
n=$(docker exec "$API" sh -c "cd /app && alembic history -r $EXPECT_BASE:head 2>/dev/null" | grep -cE '^[0-9a-f]{12} -> [0-9a-z]{12}')
[ "$n" = "$EXPECT_REVISIONS" ] && ok "exactly $n revisions between $EXPECT_BASE and head" || stop "$n revisions in chain (expected $EXPECT_REVISIONS)"

echo "[2] files are exactly the reviewed ones (SHA-256): 8 revisions + env.py lock-timeout hook"
( cd "$ROOT/backend/alembic" && sha256sum -c MIGRATION_MANIFEST_STAGE3_3.sha256 >/dev/null 2>&1 ) \
  && ok "MIGRATION_MANIFEST_STAGE3_3.sha256 matches (8 revisions + env.py)" || stop "a revision or env.py differs from the reviewed manifest"
( cd "$ROOT/migration_artifacts/cr11_stage3_3" 2>/dev/null && sha256sum -c ARCHIVE_SHA256SUMS.txt >/dev/null 2>&1 ) \
  && ok "preserved archive migration_artifacts/cr11_stage3_3 verifies" || stop "preserved archive missing or corrupt"
grep -q "_apply_lock_timeout" "$ROOT/backend/alembic/env.py" && ok "env.py contains the CR-20 lock_timeout hook" || stop "env.py lacks the lock_timeout hook"
docker exec "$API" sh -c 'grep -q _apply_lock_timeout /app/alembic/env.py' 2>/dev/null && ok "the api container sees the same env.py (bind mount)" || stop "api container's env.py lacks the hook"

echo "[3] feature flags are OFF (behavioural check; .env is never read) and new routes do not exist"
for p in /api/v1/admin/training-data/overview /api/v1/teacher/training-data/tasks /api/v1/speaking/training-consents /api/v1/admin/ai/models; do
  c=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "http://localhost:8000$p"); [ "$c" = 404 ] && ok "$p -> 404" || stop "$p -> $c"
done

echo "[4] system healthy; nothing else migrating; no long transactions"
curl -s --max-time 10 http://localhost:8000/health/ready | grep -q '"status":"ready"' && ok "/health/ready ready" || stop "/health/ready not ready"
procs=$(docker exec "$API" sh -c 'for p in /proc/[0-9]*; do tr "\0" " " < $p/cmdline 2>/dev/null; echo; done | grep -c "[a]lembic"')
[ "${procs:-1}" = 0 ] && ok "no alembic process running in the api container" || stop "an alembic process is running ($procs)"
wproc=$(docker exec tlearn-worker sh -c 'for p in /proc/[0-9]*; do tr "\0" " " < $p/cmdline 2>/dev/null; echo; done | grep -c "[a]lembic"' 2>/dev/null)
[ "${wproc:-0}" = 0 ] && ok "no alembic process running in the worker container" || stop "an alembic process is running in the worker"
alock=$(q "select count(*) from pg_locks l join pg_class c on c.oid=l.relation where c.relname='alembic_version' and l.pid<>pg_backend_pid()")
[ "${alock:-1}" = 0 ] && ok "no session holds a lock on alembic_version" || stop "alembic_version is locked by another session ($alock)"
adv=$(q "select count(*) from pg_locks where locktype='advisory'")
[ "${adv:-1}" = 0 ] && ok "no advisory locks held" || stop "advisory locks present ($adv)"
idle=$(q "select count(*) from pg_stat_activity where datname=current_database() and state like 'idle in transaction%'")
[ "${idle:-1}" = 0 ] && ok "no idle-in-transaction sessions" || stop "idle-in-transaction sessions: $idle"
longtx=$(q "select count(*) from pg_stat_activity where datname=current_database() and pid<>pg_backend_pid() and xact_start is not null and now()-xact_start > interval '${MAX_TXN_AGE_SEC} seconds'")
[ "${longtx:-1}" = 0 ] && ok "no transaction older than ${MAX_TXN_AGE_SEC}s" || stop "$longtx transaction(s) older than ${MAX_TXN_AGE_SEC}s (could block the users lock)"
usrlock=$(q "select count(*) from pg_locks l join pg_class c on c.oid=l.relation where c.relname='users' and l.pid<>pg_backend_pid() and l.mode in ('RowExclusiveLock','ShareRowExclusiveLock','ShareLock','ExclusiveLock','AccessExclusiveLock','ShareUpdateExclusiveLock')")
[ "${usrlock:-1}" = 0 ] && ok "no session currently holds a write-type lock on users" || stop "write-type locks on users right now ($usrlock) -- retry in a moment"

echo "[5] a FRESH, VALID backup exists (made by scripts/backup_tlearn.sh immediately before migrating)"
B="${1:-$(ls -1d "$ROOT"/backups/2*T*Z 2>/dev/null | sort | tail -1)}"
if [ -z "$B" ] || [ ! -d "$B" ]; then stop "no backup directory"; else
  echo "      using $B"
  ( cd "$B" && sha256sum -c SHA256SUMS.txt >/dev/null 2>&1 ) && ok "SHA-256 of every backup file verifies" || stop "SHA-256 mismatch"
  t=$(grep -vc '^;' "$B/postgres.toc.txt" 2>/dev/null || echo 0); [ "${t:-0}" -ge 150 ] && ok "pg_restore --list recorded $t entries" || stop "TOC too small ($t)"
  grep -q "TABLE DATA public users" "$B/postgres.toc.txt" 2>/dev/null && ok "TOC contains users data" || stop "TOC lacks users data"
  # authoritative: the alembic_version row stored INSIDE the dump (alembic_head.txt only records the CODE head)
  dumprev=$(docker exec -i "$PG" pg_restore -a -t alembic_version -f - < "$B/postgres.dump" 2>/dev/null | grep -A1 "COPY public.alembic_version" | tail -1 | tr -d '[:space:]')
  [ "$dumprev" = "$EXPECT_BASE" ] && ok "dump contains alembic_version = $EXPECT_BASE" || stop "dump's alembic_version is '$dumprev' (expected $EXPECT_BASE)"
  # backups made since Stage 4.1 also carry database_revision.txt (read from the DB); older ones do not -> skipped
  if [ -f "$B/database_revision.txt" ]; then
    [ "$(paste -sd, "$B/database_revision.txt")" = "$dumprev" ] && ok "database_revision.txt agrees with the dump ($dumprev)" || stop "database_revision.txt disagrees with the dump"
  fi
  stamp=$(basename "$B"); epoch=$(date -u -d "${stamp:0:4}-${stamp:4:2}-${stamp:6:2} ${stamp:9:2}:${stamp:11:2}:${stamp:13:2}" +%s 2>/dev/null || echo 0)
  age=$(( ( $(date -u +%s) - epoch ) / 60 )); [ "$epoch" -gt 0 ] && [ "$age" -le "$MAX_BACKUP_AGE_MIN" ] && ok "backup age ${age} min" || stop "backup age ${age} min (> ${MAX_BACKUP_AGE_MIN}); make a new one"
fi

echo "[6] free disk space"
free_gb=$(df -P "$ROOT" | awk 'NR==2{print int($4/1024/1024)}'); [ "$free_gb" -ge 5 ] && ok "${free_gb} GB free on the project drive" || stop "only ${free_gb} GB free"

echo
if [ $fail -eq 0 ]; then
  echo "PREFLIGHT: ALL CLEAR (no STOP condition active). The ONLY approved migration command (CR-11 + CR-20) is:"
  echo "  docker exec -e MIGRATION_LOCK_TIMEOUT=10s $API sh -c 'cd /app && alembic upgrade head'"
else
  echo "PREFLIGHT: STOP -- do not migrate"
fi
exit $fail
