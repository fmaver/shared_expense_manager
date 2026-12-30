# Cambiar la descripción en el atajo, y ver la foto de un borrador

Fecha: 2026-12-30

## Por qué

En una transferencia la captura solo dice el alias de quien cobra. El atajo no dejaba escribir qué se
compró, así que esos gastos terminaban acumulados en borradores. Y en borradores la foto se veía en
miniatura, cuando es lo que hace falta mirar antes de elegir el grupo.

## Atajo

- El menú suma "✏️ Cambiar la descripción": pide el texto (precargado con lo leído) y vuelve a mostrar
  los grupos. Con eso se crea el gasto sin abrir la app.
- `POST /quick-capture` agrega `prompt`, `description`, `options` y `optionsAfterEdit`, listos para mostrar.
- `POST /quick-capture/{id}/choose` recibe el texto tocado y la descripción, y hace lo que corresponda.
  El atajo pasa de dos bucles y tres ramas a un solo pedido final.
- Se compara por texto porque es lo que devuelve "Elegir de la lista". Si dos grupos se leen igual, el
  segundo lleva "(2)", numerado entre todos tus grupos para que no cambie si cambia el orden. Si
  ningún grupo se lee así, no se crea nada.
- Sin migración. Las copias instaladas siguen andando: `actions` y los endpoints viejos no cambian.

## Toque sin querer

- Hasta ahora toda captura sin monto quedaba en borradores. El lector ahora dice además si la imagen
  muestra un gasto; si no, el atajo descarta y avisa. Ante la duda contesta que sí.
- Si el lector falla, o hay un comprobante cuyo monto no se lee, sigue quedando en borradores.
- "Dejar para después" desde la app guarda siempre: ahí la foto se eligió.
- Anda con los atajos ya instalados: usa el `message` que ya muestran.

## Borradores (app)

- La miniatura abre la foto entera; un toque acerca donde se tocó. También en la hoja de carga.
- La resolución no cambia: el atajo ya manda 1280 px de ancho, lo mismo que la pantalla de un iPhone.
- Se muestra la fecha del gasto. Si la captura no la decía, "Guardado el …".

## Fuera de alcance

Recalcular la categoría cuando cambia la descripción; elegir en el atajo otro grupo, cuotas o división.
