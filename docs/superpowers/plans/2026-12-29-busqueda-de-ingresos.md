# Búsqueda de ingresos — plan de implementación

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** que la lupa general encuentre ingresos por monto y por nombre, con los meses de un recurrente agrupados, y que tocar uno abra su detalle.

**Architecture:** `GET /search/expenses` suma un tercer `kind` (`income`) que sale de `income_instances`, con el mismo patrón que los fijos personales (`search_personal_fixed` / `_from_fixed`). El front lo agrupa por plantilla con clave propia, le da fila verde con "+", un chip "Ingresos", y navega a `/personal/incomes?…&income=<id>`, donde `IncomesSection` abre el detalle.

**Tech Stack:** FastAPI + SQLAlchemy 2 (backend), React 18 + TS + Vite (front). Sin migración.

**Spec:** `docs/superpowers/specs/2026-12-29-busqueda-de-ingresos-design.md`

## Global Constraints

- Imports `from template.xxx import ...`; plata `float`.
- Monto exacto **en la moneda del ingreso**, tolerancia `< 0.005`; sin conversión al blue.
- Coincidencia de texto: la misma normalización que `search_query.normalize` (minúsculas, sin acentos) y el mismo escape de `%`/`_` (`SearchRepository._like`).
- Los ingresos entran **sólo** si el grupo personal del que busca está en el alcance. Nunca de otro miembro.
- Tope compartido: `MAX_RESULTS = 50` compras; un recurrente (`recurring_income_id`) es **una** compra, cada variable es la suya.
- Wire camelCase en `{ "data": … }`; `kind` = `"expense" | "recurring_personal" | "income"`.
- Front: `npm run typecheck:ratchet` (no `build`) es el chequeo de tipos.
- El front se trabaja en un worktree aparte: el repo principal tiene trabajo sin commitear en `feat/gasto-de-una-persona` que no se toca.

## Review Focus

1. Un fijo personal y un sueldo recurrente con **el mismo id de plantilla** (son dos tablas, ambas secuencias arrancan en 1) tienen que quedar como dos resultados distintos, en el backend y en el front. → test unitario en Task 1; clave `ri` en Task 2.
2. Un ingreso de **otro miembro** nunca aparece, ni por nombre ni por monto. → test de integración en Task 1.
3. Buscar **sólo el nombre del dueño** ("tester") trae todos sus ingresos, igual que hoy con los fijos. → test de integración en Task 1.
4. La lupa **de un grupo** nunca trae ingresos, aunque busques el monto exacto de uno. → test de integración en Task 1.
5. Un link a un ingreso que **ya no está** en ese mes (lo borraron) abre el mes sin diálogo y sin romper. → chequeo en la app en Task 3.

---

### Task 1: Backend — ingresos en la búsqueda

**Files:**
- Modify: `src/template/domain/schemas/search.py` (`kind`)
- Modify: `src/template/adapters/repositories.py` (`SearchRepository`)
- Modify: `src/template/service_layer/search_service.py`
- Test: `tests/integration/search/test_search_router.py`
- Create: `tests/unit/service/test_search_service_grouping.py`
- Docs: `CLAUDE.md` (sección "Search" de la API), `../CLAUDE.md` raíz (bullet "Search"), y en `docs/superpowers/specs/2026-09-27-busqueda-y-meses-sin-saldar-design.md` una línea bajo "Quedan afuera los ingresos" que apunte al diseño nuevo.

**Interfaces:**
- Produces (wire): `ExpenseSearchResult.kind` incluye `"income"`. Fila de ingreso: `id` = `income_instances.id`, `description` = `label`, `amount`, `currency`, `date=None`, `periodYear/Month`, `recurringTemplateId` = `recurring_income_id` (None si variable), `payerId/payerName` = dueño, `groupId/groupName/groupType="personal"`, `parentExpenseId=None`, `yourShare=None`, `periodSettled=None`, `installmentNo=1`, `installments=1`, `category=""`.
- Produces: `SearchRepository.search_incomes(personal_group_id: int, owner_name: str, query: ParsedQuery, limit: int) -> list[IncomeInstanceModel]`
- Produces: `SearchRepository._owner_aware_match(owner_name: str, query: ParsedQuery, label_col, amount_col)` — la regla de "palabra del nombre del dueño cuenta como coincidencia" + monto, extraída de `search_personal_fixed` y usada por las dos.
- Produces: `SearchService._group_into_purchases(expense_results, fixed_results, income_results) -> list[list[ExpenseSearchResult]]`, claves `("recurring_income", template_id)` y `("income", id)`.

- [ ] **Step 1: Escribir los tests de integración que fallan**

Helpers nuevos en el archivo: `_variable_income(client, headers, label, amount, year=2026, month=5, currency="ARS")` → `POST /api/v1/personal/income/variable` (201, devuelve `data`); `_recurring_income(client, headers, label, amount, start_year=2026, start_month=1)` → `POST /api/v1/personal/income/recurring` (201, devuelve `data`). Para materializar meses: `client.get(f"/api/v1/personal/ledger/2026/{m}")`.

```python
def test_finds_variable_income_by_label(client, auth_headers):
    inc = _variable_income(client, auth_headers, "Freelance diseño", 150000.0)
    [r] = _search(client, auth_headers, "freelance")["results"]
    assert r["kind"] == "income" and r["id"] == inc["id"]
    assert r["date"] is None and (r["periodYear"], r["periodMonth"]) == (2026, 5)
    assert r["recurringTemplateId"] is None and r["yourShare"] is None and r["periodSettled"] is None
    assert r["groupType"] == "personal" and r["payerName"] == "Tester" and r["amount"] == 150000.0

def test_income_matches_without_accents(...):       # "Bonificación" ← "bonificacion"
def test_finds_income_and_expense_by_exact_amount(client, auth_headers, primary_member_id, primary_group_id):
    # income 150000 + group expense 150000 + income 15000 → "150.000" trae exactamente los dos primeros
    assert sorted(r["kind"] for r in results) == ["expense", "income"]
def test_income_amount_matches_in_its_own_currency(...):  # USD 1000 ← "1000", currency == "USD"
def test_recurring_income_months_share_recurring_template_id(...):
    # _recurring_income("Sueldo", 900000) + ledger meses 1..3 → 3 filas kind income, {recurringTemplateId} == {tpl["id"]}
def test_recurring_income_template_counts_as_one_purchase(client, auth_headers, primary_member_id):
    # 49 gastos personales "Kiosco ingreso {i}" (2025-05-10) + recurrente "Kiosco ingreso mensual" meses 1..3
    assert len(data["results"]) == 52 and data["hasMore"] is False
def test_owner_name_term_matches_own_income(...):
    # "sueldo tester" trae "Sueldo"; "tester" solo también lo trae (Review Focus 3)
def test_never_returns_another_members_income(client, auth_headers):
    # _other_user crea "Sueldo secreto" 777000 → para auth_headers, "secreto" y "777.000" dan [] (Review Focus 2)
def test_group_scope_excludes_incomes(client, auth_headers, primary_group_id):
    # income "Reintegro" 4321 → _search(..., "4321", group_id=primary_group_id) == [] y sin groupId trae 1 (Review Focus 4)
```

- [ ] **Step 2: Escribir el unit test que falla** (`tests/unit/service/test_search_service_grouping.py`, Review Focus 1)

```python
def test_fixed_and_recurring_income_with_same_template_id_are_separate_purchases():
    fixed = _row(kind="recurring_personal", id=1, recurring_template_id=1)
    income = _row(kind="income", id=1, recurring_template_id=1)
    assert len(SearchService._group_into_purchases([], [fixed], [income])) == 2

def test_each_variable_income_is_its_own_purchase():
    a, b = _row(kind="income", id=1), _row(kind="income", id=2)
    assert len(SearchService._group_into_purchases([], [], [a, b])) == 2

def test_months_of_one_recurring_income_are_one_purchase():
    rows = [_row(kind="income", id=i, recurring_template_id=7, period_month=i) for i in (1, 2, 3)]
    assert len(SearchService._group_into_purchases([], [], rows)) == 1
```
`_row(**over)` arma un `ExpenseSearchResult` válido con defaults (personal, `parent_expense_id=None`, `period_year=2026`, `period_month=1`).

- [ ] **Step 3: Correrlos y ver que fallan**

Run: `poetry run pytest tests/unit/service/test_search_service_grouping.py -v` → FAIL (`_group_into_purchases` recibe 2 args).
Run: `env -u DATABASE_URL TEST_DATABASE_URL=postgresql://franciscomaver@localhost:5432/se_test poetry run pytest tests/integration/search -v` → los nuevos FAIL (no hay filas `income`), los viejos PASS.

- [ ] **Step 4: Implementar**

- `search.py`: `kind: Literal["expense", "recurring_personal", "income"]`; actualizar el docstring de la clase.
- `repositories.py`: extraer `_owner_aware_match` de `search_personal_fixed` (sin cambiar su comportamiento) y agregar `search_incomes`, mismo esquema de dos pasos que `search_personal_fixed`: claves = `case((recurring_income_id IS NOT NULL, recurring_income_id), else_=-id)`, ordenadas por `max(year*100+month) desc, max(id) desc`, `limit`; después todas las filas de esas claves, `year desc, month desc, id desc`. Filtro por `IncomeInstanceModel.personal_group_id == personal_group_id`.
- `search_service.py`: `_search_incomes` (misma guarda de grupo personal que `_search_fixed`; conviene resolver `personal` una vez y pasárselo a las dos), `_from_income` según el wire de arriba, y la tercera lista en `_group_into_purchases`.

- [ ] **Step 5: Correr todo y ver que pasa**

Run: `make test` → PASS. Run: `env -u DATABASE_URL TEST_DATABASE_URL=postgresql://franciscomaver@localhost:5432/se_test make integration` → PASS.

- [ ] **Step 6: Docs y commit**

Actualizar los tres docs listados en Files. `git add -A && make lint` → Passed. Commit `feat(search): la búsqueda encuentra ingresos por nombre y monto`.

---

### Task 2: Front — los ingresos en la lupa general

**Files** (worktree del front, rama `feat/busqueda-ingresos` desde `origin/main`):
- Modify: `src/types/expense.ts` (`ExpenseSearchResult.kind`)
- Modify: `src/utils/search.ts` (`purchaseKey`)
- Modify: `src/components/search/SearchResultRow.tsx`, `src/components/search/RecurringRow.tsx`
- Modify: `src/components/search/SearchOverlay.tsx`
- Modify: `src/i18n/locales/es.json`, `src/i18n/locales/en.json`
- Docs: `CLAUDE.md` del front (línea "Search = `SearchOverlay`…": mencionar ingresos)

**Interfaces:**
- Consumes: el wire de Task 1.
- Produces: `export const INCOME_EMOJI = '💰'` en `SearchResultRow.tsx`; filtro `type Filter = 'all' | 'personal' | 'incomes' | number`.
- Produces (URL): `/personal/incomes?year=<periodYear>&month=<periodMonth>&income=<id>` — lo consume Task 3.

- [ ] **Step 1: Tipo y clave.** `kind: 'expense' | 'recurring_personal' | 'income'`. En `purchaseKey`, la letra del recurrente: `recurring_personal → 'rp'`, `income → 'ri'`, resto `'r'`. Los variables ya caen en `${groupId}:income:${id}` por el fallback existente.
- [ ] **Step 2: Filas.** Con `kind === 'income'`: emoji `INCOME_EMOJI`, subtítulo = chip personal (en `scope === 'all'`) + `· ingreso` (`search.income`) en lugar de "tuyo", monto `+{formatAmount(...)}` con `text-positive`. Igual en `RecurringRow` (manteniendo "cada mes · N meses" y "/mes").
- [ ] **Step 3: Overlay.** `matchesFilter`: `'incomes'` → `kind === 'income'`; `'personal'` → personal **y** `kind !== 'income'`. `filterChips` suma `incomes` y lo saca de `personal`. Chip "Ingresos" (`search.incomes`) después de "Personal", sólo si hay. El emoji de la fila: `INCOME_EMOJI` para ingresos (no buscar categoría). `select`: ingreso → la URL de Interfaces.
- [ ] **Step 4: Textos.** es: `"income": "ingreso"`, `"incomes": "Ingresos"`; en: `"income": "income"`, `"incomes": "Income"`. `search.hint` pasa a "Buscá por nombre, monto o quién pagó, en gastos e ingresos" / en equivalente.
- [ ] **Step 5: Gates.** `npm run lint` → sin errores nuevos; `npm run typecheck:ratchet` → OK; `npm run build` → OK.
- [ ] **Step 6: Probar en la app local** (backend de la rama contra `se_dev`, front en :5173, Playwright a 390px): con un sueldo en 3 meses, un ingreso variable y un gasto del mismo monto → buscar el monto muestra gasto e ingreso; "sueldo" muestra una sola fila agrupada "cada mes · 3 meses"; chip "Ingresos" filtra sólo ingresos y "Personal" ya no los cuenta; con un fijo personal y un sueldo de igual id de plantilla salen dos filas (Review Focus 1).
- [ ] **Step 7: Commit** `feat(search): ingresos en la lupa general`.

---

### Task 3: Front — abrir el ingreso desde la búsqueda

**Files:**
- Modify: `src/components/personal/IncomesSection.tsx`

**Interfaces:**
- Consumes: `?income=<instanceId>` de Task 2.

- [ ] **Step 1: Implementar** el mismo patrón que `PersonalExpensesSection` con `?recurring=`: `useSearchParams`, `Number(searchParams.get('income')) || null`, un `useRef` con el id ya abierto, y un `useEffect` sobre `[id, ledger]` que busca en `ledger.incomes` y hace `setDetailIncome`. Un id que no está no hace nada.
- [ ] **Step 2: Gates.** `npm run lint`, `npm run typecheck:ratchet`, `npm run build` → OK.
- [ ] **Step 3: Probar en la app local:** tocar un ingreso en la búsqueda abre `/personal/incomes` en su mes con el detalle; cerrarlo no lo reabre al refrescar el ledger; `?income=999999` abre el mes sin diálogo ni error en consola (Review Focus 5).
- [ ] **Step 4: Commit** `feat(personal): el link de búsqueda abre el detalle del ingreso`.

---

## Después de las tareas

1. Review de la rama completa en los dos repos (`superpowers:requesting-code-review`).
2. Camino a producción: `.claude/skills/_shared/release.md` completo, versión **minor**. Backend primero. Sin migración.
