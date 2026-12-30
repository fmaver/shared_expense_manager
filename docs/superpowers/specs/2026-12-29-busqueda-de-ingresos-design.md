# Búsqueda de ingresos — diseño

Fecha: 29 de diciembre de 2026. Estado: aprobado en conversación.
Abarca los dos repos: `shared_expense_manager` (la búsqueda existente devuelve un tipo más) y
`shared_expense_front` (filas, filtro y link al ingreso).

## Para qué

Buscar un monto o un nombre en la lupa general hoy sólo mira gastos: los ingresos (sueldo, ingresos
sueltos) no aparecen nunca y para encontrar uno hay que recorrer `/personal/incomes` mes por mes. El
diseño de la búsqueda (`2026-09-27-busqueda-y-meses-sin-saldar-design.md`) los dejó afuera a
propósito; esto lo revierte.

## Objetivos

- La lupa general encuentra ingresos **por monto y por nombre**, con las mismas reglas que los gastos.
- Los meses de un mismo ingreso recurrente se agrupan en **un solo resultado** cuando hay más de uno.
- Tocar un ingreso lleva a su mes en `/personal/incomes` y abre su detalle.

## No objetivos

- La lupa de un grupo no muestra ingresos (son personales, no del grupo).
- No se convierte moneda para el monto: "1000" encuentra USD 1000, no su equivalente en pesos.
- No hay lupa del mes dentro de `/personal/incomes`.
- El endpoint no cambia de nombre (`GET /search/expenses`).

## Enfoques

- **A — elegido: un `kind` más en la búsqueda existente.** Una sola consulta y un solo tope de 50.
  El agrupado por plantilla ya existe para los fijos personales, en el backend y en el front.
- B — endpoint aparte para ingresos: dos pedidos, dos topes, dos estados de error; el "50+" deja de
  ser cierto. Descartado.
- C — filtrar en el cliente: no hay forma de traer los ingresos de todos los meses, así que igual hace
  falta un endpoint, y viajan más datos. Descartado.

## Diseño

### Backend

- `ExpenseSearchResult.kind` pasa a `"expense" | "recurring_personal" | "income"`.
- Fila de ingreso: `id` = id de `income_instances`, `description` = `label`, su `amount` y `currency`,
  `date` = `null`, `period_year/month` = su mes, `recurring_template_id` = `recurring_income_id`
  (`null` en los variables), `payer_id/payer_name` = el dueño, `group_*` = su grupo personal,
  `parent_expense_id`/`your_share`/`period_settled` = `null`, `installment_no`/`installments` = 1,
  `category` = `""`.
- Entran sólo cuando el grupo personal del que busca está en el alcance (la misma condición que los
  fijos personales). Nunca un ingreso de otro miembro: es el test más importante.
- Coincidencia igual que los fijos personales: cada palabra en el `label`; una palabra que es parte del
  nombre del dueño cuenta como coincidencia (si todas lo son, coinciden todos sus ingresos); con un
  número, también el monto exacto (±0,005). Sin acentos ni mayúsculas.
- Tope por **plantilla**: un recurrente es una sola "compra", con todos sus meses; cada variable es
  la suya. Comparte los 50 con gastos y fijos.

### Frontend

- Tipo `ExpenseSearchResult.kind` con `'income'`; `groupPurchases` agrupa por plantilla con una clave
  propia (`ri`), para que no choque con un fijo personal del mismo id.
- Fila de ingreso: monto en verde con "+", 💰 en lugar del emoji de categoría (el mismo del
  "💰 Cargar Ingreso" del chatbot; las filas de búsqueda ya reciben un emoji, no un ícono) y "ingreso"
  donde los gastos personales dicen "tuyo". Un recurrente con varios meses usa la fila agrupada que
  ya existe.
- Filtros de la búsqueda general: chip **"Ingresos"** aparte. "Personal" deja de contar ingresos.
- Al tocar: `/personal/incomes?year=…&month=…&income=<id>`. `IncomesSection` lee `income` y abre
  `IncomeDetailDialog`, como `PersonalExpensesSection` ya hace con `expense`.

## Restricciones y límites conocidos

- Los meses de un sueldo recurrente existen recién cuando alguien abre ese mes (se materializan al
  cargar el ledger). Un mes nunca abierto no aparece. Es el mismo límite que ya tienen los fijos
  personales.
- Sin migración: es lectura sobre tablas que ya existen (`ix_income_instances_group_period` cubre
  el filtro por grupo personal).
- Sólo lectura: no toca saldos ni plata.

## Queda para quien construye

- Textos (es/en) del chip y de la fila.
- Cómo se ve exactamente la fila de ingreso dentro de las que ya existen, siempre que se distinga de
  un gasto a simple vista.
