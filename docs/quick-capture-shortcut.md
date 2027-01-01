# Atajo "Cargar gasto" (carga rápida)

Un atajo de iOS que manda una captura de pantalla (por ejemplo, un comprobante de Mercado Pago o de tu banco) al backend, lee el gasto y te pregunta qué hacer. **Nada se crea sin que lo confirmes**: el lector (LLM) sugiere, vos decidís.

El atajo es "tonto" a propósito: los textos y las opciones del menú vienen armados del backend (`prompt`, `options`, `message`), así que si cambia la lógica no hay que tocar el atajo.

## Antes de armarlo

1. Entrá a la app (PWA) y generá el **código de conexión** del atajo (Perfil, sección del atajo). Se muestra **una sola vez**; copialo.
   - Formato: `<URL del API>|<token>`, por ejemplo `https://shared-expense-manager.onrender.com|jrn_Ab3x...`. La URL es la del API del entorno donde lo generaste; el token (`jrn_...`) no vence. Hay uno activo por persona: al regenerarlo, el anterior deja de andar (el atajo viejo responde 401).
   - El token no es un JWT: solo sirve para los endpoints de `/quick-capture`. El atajo manda únicamente el token (`Authorization: Bearer <token>`); la URL nunca va en un query string ni hay que tipearla.

Las respuestas vienen envueltas: `{ "data": ... }`, en camelCase. Los errores vienen como `{ "detail": "..." }` de FastAPI.

## Pasos del atajo

Receta armada y probada en un iPhone (iOS en inglés). Cada acción va con su nombre en inglés y, entre paréntesis, en español. Al armarlo vos no hay pregunta de importación: eso es sólo para publicarlo (ver más abajo).

1. **Text** (Texto) con el código de conexión que pegás desde el perfil (`https://…|jrn_…`).
2. **Split Text** (Dividir texto) por **Custom** (separador personalizado) `|`.
3. **Get Item from List** (Obtener elemento de la lista): **First Item** de Split Text, y **Set Variable** (Establecer variable) `servidor`.
4. **Get Item from List**: **Last Item** de **Split Text**. Tocá la parte azul, **Select Variable** y elegí la acción Split Text, porque por defecto agarra la variable anterior. **Set Variable** `token`.
5. **Take Screenshot** (Tomar captura de pantalla).
6. **Resize Image** (Cambiar tamaño de imagen) a ancho `1280` (alto automático).
7. **Convert Image** (Convertir imagen) a `JPEG`. Mantiene el peso bien debajo del tope de 8 MB del backend.
8. **Get Contents of URL** (Obtener contenido de URL):
   - URL: chip `servidor` + `/api/v1/quick-capture`
   - Método: `POST`
   - Encabezado: `Authorization` = `Bearer ` (con espacio) + chip `token`
   - Cuerpo de la solicitud: **Form** (Formulario), **Add new field**, tipo **File** (Archivo), clave `file`, valor **Converted Image**.

   Respuesta (`data`). Todos los textos los arma el backend:

   ```json
   {
     "draftId": 12,
     "description": "Verdulería",
     "prompt": "🛒 Verdulería · $4.500 · pagaste vos · débito\n⚠️ Parecido a uno que ya está en Casa: $4.500 Verdulería",
     "options": ["Casa · $2.250 c/u", "Personal · todo tuyo", "✏️ Cambiar la descripción", "Editar en la app", "Cancelar"],
     "optionsAfterEdit": ["Casa · $2.250 c/u", "Personal · todo tuyo", "Editar en la app", "Cancelar"],
     "message": null
   }
   ```

   También trae `status`, `summary`, `warning` y `actions`: los usa la primera versión del atajo, que
   sigue andando igual (ver "Versión anterior").

9. **Get Dictionary Value** (Obtener valor del diccionario) clave `data` en Contents of URL, y **Set Variable** `respuesta`.
10. **Get Dictionary Value** clave `message` en `respuesta`, y un **If** (Si): Dictionary Value **has any value** (tiene algún valor). Adentro: **Show Notification** (Mostrar notificación) con ese Dictionary Value y **Stop This Shortcut** (Detener este atajo). Cerrá con **End If**. (`message` sólo viene cuando no hay nada para elegir: no se pudo leer la captura y quedó en borradores, o no tenía ningún gasto —un toque sin querer— y no se guardó.)
11. **Get Dictionary Value** clave `prompt` en `respuesta`, y **Set Variable** `titulo`.
12. **Get Dictionary Value** clave `options` en `respuesta`.
13. **Choose from List** (Elegir de la lista) con ese Dictionary Value, y **Prompt** = `titulo`. (No uses "Elegir del menú": sus ítems son fijos.)
14. **Text** con **Chosen Item**, y **Set Variable** `eleccion` con ese Text.
15. **If** `eleccion` **contains** (contiene) `Cambiar la descripción`, escrito a mano, con tilde y sin el lápiz. Adentro:
    1. **Get Dictionary Value** clave `description` en `respuesta`.
    2. **Ask for Input** (Solicitar entrada), tipo **Text**, pregunta `¿Qué fue este gasto?`, y en **Default Answer** (Respuesta por omisión) ese Dictionary Value.
    3. **Set Variable** `descripcion` con **Provided Input** (Entrada proporcionada).
    4. **Get Dictionary Value** clave `optionsAfterEdit` en `respuesta`.
    5. **Choose from List** con ese Dictionary Value, y **Prompt** = `descripcion`.
    6. **Text** con ese **Chosen Item**, y **Set Variable** `eleccion` con ese Text.

    Cerrá con **End If**.
16. **Get Dictionary Value** clave `draftId` en `respuesta`, y **Set Variable** `borrador`.
17. **Get Contents of URL**:
    - URL: chip `servidor` + `/api/v1/quick-capture/` + chip `borrador` + `/choose`
    - Método `POST`, mismo encabezado `Authorization`
    - Cuerpo **JSON** con dos campos de tipo **Text**: `option` = `eleccion`, y `description` = `descripcion` (vacío si no la cambiaste: queda la que leyó).
18. **Get Dictionary Value** `data` en ese Contents of URL, **Get Dictionary Value** `message` en él, y **Show Notification** con ese valor.
19. **Asignarlo a Toque posterior** (ver abajo).

Un solo pedido resuelve todas las opciones: el backend compara `option` con el menú que mandó y crea el gasto en ese grupo (partes iguales, pagás vos), lo deja en borradores o lo descarta. Si no se puede crear (mes saldado, borrador ya resuelto), el motivo viene en `message` y se ve en la notificación. La descripción nueva se guarda igual en el borrador.

Errores que vas a ver:

- `401`: token revocado o regenerado; generá un código nuevo y pegalo en el paso 1.
- `404`: el borrador no existe o no es tuyo.
- `400` en el paso 8: el archivo no es una imagen o está vacío (no se guarda nada).

## Versión anterior del atajo

Quien instaló el atajo antes de "Cambiar la descripción" lo puede seguir usando: recorre `actions` y llama a `/confirm`, `/keep` o `DELETE`. Esos endpoints y campos no se pueden sacar mientras haya copias viejas instaladas, y a `actions` no se le suman opciones nuevas (la versión vieja las mostraría sin hacer nada).

## Si algo falla

- Las claves distinguen mayúsculas, y la **I** de `draftId` es una i mayúscula: en el teclado del iPhone se ve igual que una ele minúscula. Si un valor sale vacío, reescribila.
- Si armaste un paso copiando otro, sus chips pueden seguir apuntando a las acciones del original. El síntoma es una notificación con sólo el título "Notification" y sin texto. Con **Select Variable**, repuntá cada chip a la acción que corresponde.
- Para ver qué contestó el servidor, sumá temporalmente **Show Content** (Mostrar contenido) de Contents of URL después del pedido. Un error viene como `{"detail": "…"}`. Si dice sólo "Not Found", la URL está mal (por ejemplo, un `borrador` vacío deja `//`).
- `401`: generá un código nuevo en el perfil y pegalo en el paso 1. `409`: mes saldado o borrador ya resuelto.

## Asignarlo a Toque posterior

Para dispararlo con un doble o triple toque en la parte de atrás del teléfono:

1. Ajustes (Settings) → Accesibilidad (Accessibility) → Tocar (Touch) → **Toque posterior** (Back Tap).
2. Elegí **Doble toque** (Double Tap) o **Triple toque**.
3. En la sección **Atajos**, elegí **Cargar gasto**.

Así, desde cualquier pantalla, con un doble toque se saca la captura y arranca el flujo.

## Publicar el atajo

Se hace cuando el atajo ya anda, y **de nuevo cada vez que cambian sus pasos**: en los detalles del atajo, configurá una **pregunta de importación** (import question) sobre la acción **Text** del paso 1, para que quien lo instale tenga que pegar su propio "Código de conexión". Después, **Compartir → Copiar enlace de iCloud**. Ese enlace es genérico (no lleva ningún código adentro) y sirve para todos los usuarios y todos los entornos. Cargalo como `VITE_SHORTCUT_URL` en el host del frontend y redeployá; desde ahí la app muestra "Instalar el atajo" con ese link.

**Un enlace de iCloud es una foto del atajo**: cambiar el tuyo no cambia el enlace ni las copias ya instaladas. Para que otros tengan una versión nueva: compartí de nuevo (sale otro enlace), actualizá `VITE_SHORTCUT_URL`, y cada persona lo instala otra vez con su código. Puede copiar el código del primer paso de su atajo viejo, sin generar uno nuevo; después borra el viejo y reasigna el toque posterior.

## Seguridad: no compartas el atajo con el código puesto

El código de conexión (con tu token adentro) queda guardado dentro del atajo. Si lo compartís (AirDrop, enlace de iCloud, mensaje) **ya con tu código pegado**, quien lo reciba puede cargar gastos a tu nombre. Antes de compartirlo, borrá el valor del código (o armá una copia limpia): el enlace que se publica tiene que salir de una copia sin código. Si compartiste uno por error, regenerá el código desde la app: el token anterior queda revocado al instante.

## Superficie del API que usa

| Endpoint | Auth | Uso |
|---|---|---|
| `POST /api/v1/quick-capture` | token del atajo | multipart `file`; guarda el borrador y lee la imagen |
| `POST /api/v1/quick-capture/{draftId}/choose` | token del atajo | `{"option", "description"}`; hace lo que dice la opción tocada |
| `POST /api/v1/quick-capture/{draftId}/confirm` | token del atajo | `{"groupId"}`; crea el gasto (versión anterior) |
| `POST /api/v1/quick-capture/{draftId}/keep` | token del atajo | deja el borrador pendiente + push (versión anterior) |
| `DELETE /api/v1/quick-capture/{draftId}` | token del atajo | descarta (versión anterior) |
| `POST /api/v1/drafts` | JWT | "Dejar para después" desde la app: multipart `file`, responde 201 con el borrador, sin push |
| `GET/POST/DELETE /api/v1/members/me/shortcut-token` | JWT | estado / emitir (se muestra una vez) / revocar |
