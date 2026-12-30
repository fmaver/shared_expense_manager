#!/bin/bash
# Corre los mismos controles que el CI del backend, en paralelo, contra un Postgres LOCAL.
# Los tests de integración borran todas las tablas: las bases son descartables y fijas en localhost.
# Uso: check-backend.sh            lint + unit + integración
#      check-backend.sh migration  además prueba las migraciones de la rama sobre el esquema de origin/main
#      check-backend.sh only-migration  solo la prueba de migraciones
#      (BASE_REF=<commit> cambia el punto de partida)
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "$REPO"
LOGS="$(mktemp -d)"
PG="postgresql://postgres:postgres@localhost:5432"

if ! pg_isready -q -h localhost; then
  service postgresql start >/dev/null
  for _ in $(seq 15); do pg_isready -q -h localhost && break; sleep 1; done
  su postgres -c "psql -qc \"alter user postgres password 'postgres'\""
fi
fresh_db() {
  psql -q "$PG/postgres" -c "set client_min_messages=warning" -c "drop database if exists $1" -c "create database $1" >/dev/null
}
run() { # nombre, comando...
  local name=$1; shift
  if "$@" >"$LOGS/$name.log" 2>&1; then echo "OK    $name  $(grep -E '[0-9]+ passed' "$LOGS/$name.log" | tail -1)"
  else echo "FALLA $name  (log: $LOGS/$name.log)"; tail -25 "$LOGS/$name.log"; touch "$LOGS/failed"; fi
}
integration() { # nombre, rutas...
  local name=$1; shift
  fresh_db "jirens_$name"
  run "integration_$name" env TEST_DATABASE_URL="$PG/jirens_$name" poetry run pytest "$@" -q --tb=short
}
migration() {
  local base=$LOGS/main old bin
  bin="$(poetry env info -p)/bin"  # directo del venv: `poetry -C` cambiaría de carpeta y leería las migraciones de la rama
  fresh_db jirens_migration
  git fetch -q origin main && git worktree add -q --detach "$base" "${BASE_REF:-origin/main}" || return 1
  # El baseline no crea tablas: se parte del esquema de main (create_all) marcado en su head.
  (cd "$base" && DATABASE_URL="$PG/jirens_migration" PYTHONPATH="$base/src" "$bin/python" -c "
import os, sqlalchemy as sa
from template.adapters import orm
assert orm.__file__.startswith('$base'), orm.__file__
orm.Base.metadata.create_all(sa.create_engine(os.environ['DATABASE_URL']))")
  local rc=$?
  old=$(cd "$base" && DATABASE_URL="$PG/jirens_migration" PYTHONPATH="$base/src" "$bin/alembic" heads 2>/dev/null | awk '{print $1}')
  git worktree remove --force "$base"
  [ $rc -eq 0 ] && [ -n "$old" ] || { echo "no se pudo armar el esquema de main"; return 1; }
  export DATABASE_URL="$PG/jirens_migration"
  echo "desde $old hasta $(poetry run alembic heads)"
  poetry run alembic stamp "$old" && poetry run alembic upgrade head && poetry run alembic current
}

if [ "${1:-}" = only-migration ]; then
  run migration migration; cat "$LOGS/migration.log"; [ ! -e "$LOGS/failed" ]; exit
fi

# Cada archivo cae en un solo grupo, y cada grupo usa su propia base; se reparten por cantidad de tests.
GROUPS_N=4
mapfile -t BUCKET < <(TEST_DATABASE_URL="$PG/postgres" poetry run pytest tests/integration --collect-only -q 2>/dev/null |
  grep '::' | cut -d: -f1 | sort | uniq -c | sort -rn |
  awk -v n=$GROUPS_N '{m=0; for(i=1;i<n;i++) if(load[i]<load[m]) m=i; load[m]+=$1; files[m]=files[m] " " $2}
                      END{for(i=0;i<n;i++) print files[i]}')
[ -n "${BUCKET[*]// /}" ] || { echo "FALLA: no se encontraron tests de integración"; exit 1; }

run lint make lint &
run unit make test &
for g in $(seq 0 $((GROUPS_N - 1))); do integration "g$g" ${BUCKET[$g]} & done
wait
[ "${1:-}" = migration ] && run migration migration && cat "$LOGS/migration.log"
[ -e "$LOGS/failed" ] && { echo "HAY FALLAS"; exit 1; }
echo "TODO OK"
