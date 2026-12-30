---
name: hotfix
description: Arregla de punta a punta un error de Jirens (backend y/o frontend) y lo publica en producción sin pedir aprobación, avisando al terminar. Usar solo cuando el usuario escribe /hotfix seguido de una descripción.
argument-hint: <descripción del error>
---

# /hotfix

Pedido: $ARGUMENTS

Leé `../_jirens/proceso.md` (relativo a esta carpeta) y seguí sus pasos en orden, con estas reglas:

- **Primero reproducí el error** y encontrá la causa. Escribí el test que falla antes de arreglarlo
  (en el frontend, que no tiene tests unitarios, reproducilo en el navegador).
- **Cambio mínimo**: solo lo que corrige el error. Lo demás que encuentres se menciona al final.
- **Rama y commits**: `fix/<tema>` y `fix: ...`. **Versión**: sube el PATCH.
- **Autorizado sin preguntar**: todo el recorrido, incluido el release a producción, si cada control
  pasó. Avisá una sola vez, cuando producción ya esté corriendo el arreglo: causa, qué cambió,
  versión y cómo lo verificaste.

**Frená y consultá antes de producción** si pasa cualquiera de estas cosas:

- no pudiste reproducir el error o no estás seguro de la causa;
- hace falta una migración, o corregir datos ya guardados;
- `main` tiene commits sin publicar que no son de este arreglo (el release los publicaría también);
- algún control falló o no se pudo hacer, incluida la prueba en staging;
- el arreglo resultó ser un cambio de comportamiento, no una corrección.
