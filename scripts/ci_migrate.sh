#!/bin/bash
# Lleva la base de DATABASE_URL a la última migración. Lo usan los workflows Build (staging) y Release (producción).
# Uso: ci_migrate.sh <commit ya publicado>
# Sin DATABASE_URL solo pasa si no hay migraciones nuevas desde ese commit.
# Los logs del repo son públicos: nunca se imprime el error completo, que puede traer filas o el host.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ -z "${DATABASE_URL:-}" ]; then
  if git diff --quiet "$1" HEAD -- migrations/versions; then
    echo "::warning::Falta el secreto DATABASE_URL. No hay migraciones nuevas, se sigue."
    exit 0
  fi
  echo "::error::Hay migraciones nuevas y falta el secreto DATABASE_URL en este entorno."
  exit 1
fi

export DATABASE_ENV=PROD
pip install -q --disable-pip-version-check poetry
poetry install -q --only main

LOG="$(mktemp)"
if poetry run alembic upgrade head >"$LOG" 2>&1; then
  grep -o 'Running upgrade.*' "$LOG" || echo "La base ya estaba al día."
else
  grep -o 'Running upgrade.*' "$LOG" || true
  echo "::error::Falló la migración ($(grep -oE '(psycopg2|sqlalchemy|alembic)[A-Za-z0-9_.]*\.[A-Z][A-Za-z]+' "$LOG" | tail -1)). La base quedó como estaba; probala con check-backend.sh migration."
  exit 1
fi
