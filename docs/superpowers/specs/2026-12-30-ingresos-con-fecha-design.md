# Ingresos con fecha y aviso de similares

**Pedido.** Que los ingresos se vean como los gastos (agrupados por día) y que avisen si ya cargaste uno parecido.

## Datos
- `income_instances.income_date` (DATE, nullable, `m19_income_date`). Solo los puntuales tienen día; `year`/`month` siguen mandando en el ledger y la fecha siempre cae dentro de ellos.
- Ingresos ya cargados (decisión del usuario): toman el día en que se cargaron, hora de Buenos Aires, si cae en su mes. Si no, quedan en NULL y se muestran bajo «Sin fecha».
- Los saldos no cambian: ningún ingreso cambia de mes por la migración.

## API
- Alta y edición aceptan `incomeDate`, que decide el mes. El frontend viejo no la manda: queda hoy si el mes es el actual, o sin fecha.
- `GET /personal/income/similar`: mismo monto y moneda, y mismo día o mismo nombre en el mes. Son las dos señales de `find_similar_expenses`.

## Pantallas
- `/personal/incomes`: «Cada mes» (recurrentes), un bloque por día y «Sin fecha» al final. Sin etiquetas Puntual/Recurrente.
- El alta de un extra pide «Cuándo». Por defecto es hoy; mirando otro mes, un día de ese mes, para que siga entrando en el mes que se ve.
- Un aviso de similar siempre se puede saltear con «Guardar igual».

## Afuera
La búsqueda general sigue mostrando los ingresos por mes.
