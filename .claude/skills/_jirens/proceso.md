# Proceso de Jirens: de la idea a producción

Lo comparten `/feature` y `/hotfix`; cada skill dice qué se puede hacer sin preguntar.

| | Backend | Frontend |
|---|---|---|
| Repo | `fmaver/shared_expense_manager` | `fmaver/shared_expense_front` |
| Staging | `main` (Render lo publica solo al mergear) | ídem |
| Producción | `prod_render`, solo la mueve el workflow `Release` | ídem |
| URL de staging | `$JIRENS_STAGING_API_URL` | `$JIRENS_STAGING_WEB_URL` |
| URL de producción | `$JIRENS_PROD_API_URL` | `$JIRENS_PROD_WEB_URL` |

Las variables vienen del entorno «Jirens» de Claude Code en la nube. Si no están definidas, la sesión
usa otro entorno: pedile al usuario que la abra con ese.

**Los dos repos son públicos.** Nunca escribas en archivos, commits, PRs ni logs una clave, una URL de
base de datos o datos de personas, aunque el usuario los haya pasado por el chat.

Hablale al usuario en español y sin jerga. Nunca pidas claves ni URLs de base de datos por el chat.
Un paso que no se pudo hacer se informa como no hecho; no se da por bueno.

## 1. Preparar

- Leé el `CLAUDE.md` de cada repo que vayas a tocar. Si falta un repo en la sesión, sumalo.
- `git fetch origin main` y partí de `origin/main`. Si la sesión asigna una rama, usá esa; si no,
  creá `feat/<tema>` o `fix/<tema>`, con el mismo nombre en los dos repos.
- Dependencias: `poetry env use python3.11 && poetry install` (backend), `npm ci` (frontend).

## 2. Desarrollar

- Test primero en el backend. Si cambia la API, actualizá `src/api/` y los tipos del frontend.
- Backend y frontend se publican por separado: el backend nuevo tiene que funcionar con el frontend
  viejo. Agregá campos y endpoints; no renombres ni borres en el mismo release.
- Migración: a mano en `migrations/versions/`, con `down_revision` = head actual, y aditiva (columna
  con default o nullable). Actualizá la cadena en `CLAUDE.md`.
- Textos en `es.json` y `en.json`. Probá claro/oscuro y celular/escritorio.
- Actualizá `CLAUDE.md` si el cambio deja viejo algo de lo que dice.
- Si cambia el frontend, subí `version` en `package.json` y `package-lock.json`
  (`npm version X.Y.Z --no-git-tag-version`): es la que muestra el perfil.

## 3. Verificar en local

- Backend: `.claude/skills/_jirens/check-backend.sh` (lint, unitarios e integración en paralelo, unos
  2 minutos). Con migración nueva, agregá el argumento `migration`: la prueba sobre el esquema de
  `main`. `alembic upgrade head` sobre una base vacía falla siempre: el baseline no crea tablas.
- **Los tests de integración borran todas las tablas. Nunca los apuntes a staging ni a producción.**
- Frontend: `npm run lint`, `npm run typecheck:ratchet` y `npm run build`. Antes de commitear,
  descartá `tsconfig.*.tsbuildinfo`: el chequeo los modifica solo.
- Si hay algo visible, probalo en el navegador con Playwright contra un backend local:
  - base `jirens_dev` en el Postgres local; `DATABASE_ENV=PROD
    DATABASE_URL=postgresql://postgres:postgres@localhost:5432/jirens_dev poetry run uvicorn template.main:app --port 8000`
  - `VITE_API_URL=http://localhost:8000 npm run dev`
  - recorré el caso pedido y los vecinos que puedan romperse, a 390 px y en escritorio, y mirá las
    capturas.
- Repasá el diff completo con `/code-review` y corregí lo que encuentre.

## 4. PR a main

- Commit, push y un PR por repo (`gh api repos/{owner}/{repo}/pulls`), enlazados entre sí: qué cambia,
  cómo se probó, si hay migraciones.
- Esperá el CI con `subscribe_pr_activity`, sin sondear. Si falla, arreglá la causa; nunca saltees un test.
- El CI no corre si el PR solo toca archivos fuera de `paths` en `build.yml`: ahí no hay nada que esperar.

## 5. Staging

Orden: **merge del backend → staging del backend verificado → merge del frontend**.

1. No migres a mano: al mergear, el job `migrate-staging` de `Build` migra la base. Ver «Migraciones».
2. Mergeá con el CI en verde.
3. Confirmá qué commit está corriendo antes de probar; Render puede tardar varios minutos:
   - backend: `curl -s $JIRENS_STAGING_API_URL/liveness` devuelve el commit;
   - frontend: `curl -s $JIRENS_STAGING_WEB_URL/ | grep app-commit`.
4. Probá el cambio en staging con el usuario de prueba (`$JIRENS_STAGING_TEST_EMAIL` y
   `$JIRENS_STAGING_TEST_PASSWORD`, del entorno «Jirens»; ya tiene un «Grupo de prueba»), y que login, lista de gastos y saldos sigan
   andando. No uses datos ni cuentas de personas reales.
5. Si falla, arreglalo con otro PR y repetí desde el paso 3 de este documento.

## 6. Release a producción

Llegá acá solo si la skill lo habilita.

1. En cada repo, `git fetch origin main prod_render && git log --oneline origin/prod_render..origin/main`:
   el release publica **todo** eso. Se publica solo el repo que tenga cambios.
2. Versión: la siguiente al mayor tag entre los dos repos, la misma para ambos. En el frontend
   tiene que coincidir con `package.json`.
3. PR de release: un PR por repo que solo cambia el archivo `RELEASE` (una línea, `vX.Y.Z`; se crea
   si no existe). Mergearlo **es** publicar: dispara `Release`, que migra producción, crea el tag y
   mueve `prod_render`. Primero el backend; el frontend, cuando el backend ya esté verificado.
4. Si `Release` falla no se publicó nada, salvo que el error esté en el último paso (la nota de
   GitHub). Leé el error, corregí y abrí otro PR de release. Nunca muevas `prod_render` por otra vía.
5. Verificá en las URLs de producción que el commit publicado sea el del tag, y que la app responda.
   Solo lectura: no crees ni edites datos en producción.
6. Recién entonces avisá que está productivo.

**Si producción queda mal**: avisá enseguida, revertí con un PR y publicá un PATCH nuevo. Nunca muevas
`prod_render` para atrás ni bajes una migración sin que el usuario lo apruebe.

## Migraciones en Neon

- Las corre GitHub con `scripts/ci_migrate.sh`: staging al mergear a `main`, producción en el release.
  Usa el secreto `DATABASE_URL` de cada environment (`staging`, `production`); no hay que pedirlo.
- Si falta el secreto y hay una migración nueva, el job falla a propósito. Pedile al usuario que lo
  cargue; nunca que lo pase por el chat.
- Si falla porque la tabla ya existe (la creó `create_all`), no reintentes: hay que comparar el
  esquema y usar `alembic stamp <revisión>`. Consultalo con el usuario.
