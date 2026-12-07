# Alertas con acceso directo

Al hacer clic en una alerta del panel, SIGEM abre directamente el registro que la originó, sin que el usuario tenga que buscarlo.

## Comportamiento para el usuario

| Origen del clic | Tipo de alerta | Qué se abre |
|---|---|---|
| Agenda de alertas o campanita | Garantía vencida o por vencer | **Equipos médicos**, con la tabla limitada a ese equipo |
| Agenda de alertas o campanita | Mantenimiento atrasado o próximo | **Mantenimientos**, con el historial de ese equipo y la orden de la alerta resaltada |

- Arriba de la tabla aparece el aviso **Desde alertas** con el nombre del equipo, su NNI (o SN) y el motivo: la fecha de garantía o el número de orden.
- El botón **Ver todos los equipos** o **Ver todos los mantenimientos** regresa a la lista completa.
- El filtro de la alerta también se quita solo cuando el usuario:
  - cambia cualquier filtro del catálogo de equipos o usa **Limpiar filtros**;
  - usa la búsqueda de la barra superior;
  - entra a la sección desde el menú lateral, un recuadro KPI o una tarjeta de hospital.
- Con el filtro de garantía activo, **Exportar a Excel** genera el reporte de ese mismo equipo.
- La alerta abierta queda marcada como vista (se guarda en el navegador, igual que antes).

En mantenimientos se muestra el historial completo del equipo, y no solo la orden, para que se vea el contexto: intervenciones anteriores, proveedor y observaciones.

## Detalle técnico

### Backend (`app/main.py`)

- `construir_consulta_equipos(...)` acepta el parámetro opcional `id_equipo` y filtra por coincidencia exacta.
- `GET /equipos/` y `GET /exportar/equipos-excel` exponen `id_equipo` como parámetro de consulta opcional. Sin él, ambos se comportan igual que antes.
- Para mantenimientos se usa el filtro existente `GET /mantenimientos/?id_equipo=`.

### Frontend (`frontend/dashboard.html`)

| Elemento | Función |
|---|---|
| `construirListaNotificacionesCampana()` | Cada alerta guarda `idEquipo`, `idMantenimiento` (en mantenimientos), `etiquetaEquipo` y `detalleEnfoque`. |
| `marcarNotificacionComoLeida(uid)` | Recibe solo el `uid`, busca la alerta en `listaNotificacionesGlobal`, la marca como vista y llama a `irAAlerta`. |
| `irAAlerta(item)` | Guarda el filtro en `enfoqueEquiposAlerta` o `enfoqueMantenimientosAlerta` y abre la vista con `cambiarVista(..., { conservarEnfoque: true })`. |
| `cambiarVista(idVista, boton, opciones)` | Si no recibe `conservarEnfoque: true`, borra ambos filtros. Así el menú lateral y los demás accesos siempre muestran la lista completa. |
| `obtenerParametrosFiltroEquipos()` | Añade `id_equipo` cuando hay filtro de alerta. Lo usan la tabla y la exportación a Excel. |
| `cargarMantenimientos()` | Con filtro activo consulta `/mantenimientos/?id_equipo=`, marca la fila de la orden con la clase `fila-enfocada` y la desplaza a la vista. |
| `actualizarAvisoEnfoque(idAviso, enfoque)` | Muestra u oculta el aviso **Desde alertas**. Escribe con `textContent` para no interpretar HTML proveniente de la base de datos. |
| Escucha en `#filtros-catalogo-equipos` | En fase de captura, quita el filtro de alerta antes de que se ejecuten los `oninput` y `onchange` de los campos. |

Estilos en `frontend/css/styles.css`, sección **ENFOQUE DESDE ALERTAS** (`.aviso-enfoque`, `.fila-enfocada`).

## Casos límite

- Si el equipo fue eliminado después de generarse la alerta, la tabla indica que *ya no existe en el catálogo*.
- Si el equipo ya no tiene mantenimientos, se muestra *Este equipo ya no tiene mantenimientos registrados*.
- Si una alerta no trae `id_equipo`, que no debería ocurrir con la API actual, se abre la vista sin filtro, como antes.
