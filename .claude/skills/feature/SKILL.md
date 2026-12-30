---
name: feature
description: Implementa de punta a punta una mejora o funcionalidad nueva de Jirens (backend y/o frontend) - desarrollo, tests, migraciones, PR a main, prueba en staging y release a producción previa aprobación. Usar solo cuando el usuario escribe /feature seguido de una descripción.
argument-hint: <descripción de la mejora>
---

# /feature

Pedido: $ARGUMENTS

Leé `../_jirens/proceso.md` (relativo a esta carpeta) y seguí sus pasos en orden, con estas reglas:

- **Antes de programar**: si el pedido admite interpretaciones que cambian lo que ve el usuario o los
  datos, preguntá una sola vez, con todas las dudas juntas y una recomendación. Si no, elegí lo
  razonable, contalo y seguí.
- **Diseño**: si toca pantallas nuevas, el modelo de datos o las cuentas de saldos, dejá una spec
  corta en `docs/superpowers/specs/AAAA-MM-DD-<tema>-design.md` del repo principal del cambio.
- **Rama y commits**: `feat/<tema>` y `feat: ...`. **Versión**: sube el MINOR.
- **Autorizado sin volver a preguntar**: pushear la rama, abrir el PR, mergearlo a `main` con el CI en
  verde, y migrar la base de staging.
- **PARADA OBLIGATORIA antes de producción.** Con staging probado, no migres la base de producción
  ni hagas el release. Mostrá:
  1. qué cambia para quien usa la app, en pocas líneas;
  2. qué probaste en staging y con qué resultado, y qué no pudiste probar;
  3. qué sale en el release: versión, repos, migraciones, y cualquier otro commit que ya estuviera
     en `main` sin publicar;
  4. la pregunta: «¿Publico vX.Y.Z en producción?»

  Terminá el turno ahí. Solo un sí del usuario a esa pregunta habilita el release. Si pide cambios,
  volvé al paso de desarrollo y pedí la aprobación de nuevo.
