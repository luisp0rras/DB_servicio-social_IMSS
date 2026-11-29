# SIGEM — Sistema Integral de Gestión de Equipo Médico

**SIGEM** es una aplicación web desarrollada durante mi Servicio Social en Ingeniería Biomédica para llevar el control del inventario de equipo médico hospitalario en unidades médicas del IMSS en Chihuahua.

La idea principal del sistema es dejar atrás el manejo disperso de hojas de cálculo y concentrar en un solo lugar los hospitales, censos de inventario, equipos médicos, transferencias entre unidades, mantenimientos, proveedores y documentos técnicos. Además, está pensada para funcionar **sin conexión a internet** dentro de redes hospitalarias locales.

> ¿Quieres instalarlo o ver cómo se usa paso a paso? Revisa la **[Guía de Instalación y Uso](https://github.com/luisp0rras/DB_servicio-social_IMSS/blob/main/Gu%C3%ADa%20de%20Instalaci%C3%B3n%20y%20Uso.md)**.

---

## ¿Qué hace el sistema?

### Panel de Control y Navegación
- **Interfaz basada en recuadros:** Menú lateral colapsable en Verde IMSS, buscador global en la parte superior para localizar equipos por nombre, `NNI` o `SN` desde cualquier pantalla y barra de accesos rápidos.
- **Indicadores ejecutivos (6 recuadros KPI):** Total de equipos, porcentaje de disponibilidad operativa con aro visual (calculado sobre los equipos que sí tienen estatus registrado), equipos fuera de servicio, garantías próximas/vencidas (30 días), mantenimientos programados/atrasados y unidades médicas activas. Cada recuadro filtra o lleva directo al módulo correspondiente.
- **Estado por Unidad Médica y Agenda de Alertas:** Tarjetas por hospital con barra de operatividad y lista de pendientes ordenada por urgencia, además de las tablas completas de detalle y un botón de actualización rápida.

### Equipos Médicos y Expediente Unificado
- **Catálogo Maestro con filtros en vivo:** Búsqueda y filtrado combinado por texto, inventario, hospital actual, proveedor, área, marca, **año de adquisición** (con autocompletado de años existentes o *Sin información*), garantía y estatus funcional (*Funcional*, *Inactivo* o *Sin información*), en una tabla con encabezados fijos y barra horizontal cómoda para ratón.
- **Expediente Unificado del Equipo (4 pestañas):** Al hacer clic en el nombre de cualquier equipo se abre su ficha completa con:
  1. **General:** Datos técnicos (incluyendo año de adquisición), ubicación, proveedor, estatus de garantía, estatus funcional y observaciones.
  2. **Mantenimientos:** Historial de intervenciones preventivas y correctivas del equipo.
  3. **Transferencias:** Bitácora histórica de cambios entre unidades médicas (origen, destino, fecha, motivo u oficio y responsable).
  4. **Documentos:** Archivos PDF o imágenes vinculados directamente a ese equipo.
- **Estatus de 3 opciones (`Funcional`, `Inactivo`, `Sin información`):** Permite registrar equipos cuyo estado físico no viene especificado en censos antiguos sin marcarlos por error como fuera de servicio.
- **Manejo flexible de `NNI` y `SN`:** Si un equipo no cuenta con `NNI` ni `SN` (como camillas o mobiliario clínico básico), se puede registrar dejando ambos campos vacíos sin generar errores. Cuando sí tienen código, el sistema valida que no se dupliquen y prioriza el `NNI` (o muestra el `SN` como respaldo) en alertas y correos.
- **Alta Flexible (Individual, Múltiple y CSV directo):** Desde **+ Nuevo Equipo** puedes:
  - Filtrar el hospital destino escribiendo primero la **ciudad**.
  - Activar **Añadir varios equipos** (o usar **Guardar y añadir otro**) para capturar varios activos seguidos conservando Ciudad, Hospital, Proveedor y Área.
  - Importar un lote completo desde **CSV** directo a un hospital sin necesidad de abrir un inventario, con recordatorio de formato y plantilla descargable.

### Inventarios, Hospitales e Importación Masiva
- **Vista de Tarjetas y Lista:** Alternancia entre recuadros por levantamiento (con conteo de equipos censados y estado `EN PROCESO` o `FINALIZADO`) y vista de tabla.
- **Gestión de Hospitales:** Ventana integrada en Inventarios para consultar, buscar, agregar, editar o eliminar unidades médicas (protegiendo hospitales que ya tengan registros asociados).
- **Filtro por Ciudad:** Al levantar un inventario puedes escribir la ciudad para listar solo los hospitales de esa localidad.
- **Pantalla dedicada de captura:** Al abrir o crear un inventario, la vista se enfoca únicamente en ese censo, con botón para volver al listado y tabla completa que incluye año de adquisición, proveedor, garantía, estatus y observaciones.
- **Importación desde Excel / CSV con *Drag & Drop*:** Plantilla descargable actualizada (con `anio_adquisicion` y soporte de celda vacía en `estatusfuncional` como *Sin información*), zona interactiva de arrastrar y soltar, soporte para equipos sin `NNI`/`SN` y **protección anti-duplicados con huella SHA-256** que impide subir dos veces el mismo archivo CSV por accidente.
- **Exportación a Excel (`.xlsx`):** Reportes con formato institucional IMSS tanto de un inventario completo como de cualquier filtro aplicado en el catálogo, incluyendo año de adquisición, proveedor, garantía, estatus (`FUNCIONAL`, `FUERA DE SERVICIO` o `SIN INFORMACIÓN`) y observaciones.

### Mantenimientos, Proveedores y Documentos
- **Mantenimientos con búsqueda inteligente:** Al registrar una intervención en la ventana emergente, puedes filtrar por **ciudad**, elegir el hospital y buscar el equipo por `NNI`, `SN` o nombre, mostrando una vista previa con marca, modelo y ubicación antes de guardar.
- **Directorio de Proveedores:** Vista en tarjetas o tabla con enlaces directos para llamar o enviar correo, además de alta, edición y baja segura (sin borrar el historial de equipos o mantenimientos).
- **Repositorio Documental inteligente:** Subida de PDFs e imágenes con zona *Drag & Drop*. Al asociar un documento a un **Inventario**, **Mantenimiento** o **Equipo**, aparecen filtros específicos (ciudad, hospital, fecha, proveedor o `NNI`/`SN`) y una tarjeta de vista previa para confirmar que se vincula al registro correcto.

### Alertas, Seguridad y Modo Offline
- **Operación 100 % Offline en la interfaz:** Bootstrap 5, Bootstrap Icons, tipografías del sistema, aros SVG y avatares por defecto con iniciales se generan y cargan localmente sin depender de internet.
- **Campanita de notificaciones y correo único por hitos:** La campanita muestra vencimientos en los próximos 30 días. En segundo plano, el servidor revisa las fechas y envía un correo natural y consolidado a los administradores únicamente en dos momentos: cuando faltan **7 días o menos** y cuando un registro **vence**, usando banderas en PostgreSQL para no repetir correos todos los días. *(El envío de correo solo opera si el equipo tiene conexión a internet y SMTP configurado; si está sin red, la aplicación sigue trabajando normalmente).*
- **Roles y acceso seguro:** Roles `ADMIN`, `EMPLEADO` e `INACTIVO`, contraseñas cifradas con `bcrypt` y recuperación de acceso mediante código temporal de 6 dígitos por correo.

---

## Tecnologías Utilizadas

- **Backend:** Python 3.10+, FastAPI, Uvicorn, SQLAlchemy, Pydantic v2, Bcrypt, Openpyxl.
- **Base de Datos:** PostgreSQL (administrable con pgAdmin 4).
- **Frontend:** HTML5, CSS3, JavaScript (Vanilla), Bootstrap 5 y Bootstrap Icons (archivos locales en `frontend/vendor/`).

---

## Base de Datos (10 tablas en PostgreSQL)

El script `sql/01_tablas.sql` crea la estructura relacional completa:

1. `hospital` — Unidades médicas (nombre, ciudad, estado).
2. `proveedor` — Empresas de soporte biomédico y datos de contacto.
3. `usuarios` — Cuentas, contraseñas cifradas, perfil y rol (`ADMIN`, `EMPLEADO`, `INACTIVO`).
4. `equipos` — Catálogo maestro de activos, año de adquisición, garantías, estatus (`TRUE`, `FALSE` o `NULL`) y banderas de alerta.
5. `inventarios` — Levantamientos por unidad médica y fecha (`EN_PROCESO` / `FINALIZADO`).
6. `mantenimientos` — Intervenciones (`PREVENTIVO`, `CORRECTIVO`, `OTRO`), próximas fechas y banderas de alerta.
7. `documentos` — Registro y ruta física de archivos vinculados a un inventario, equipo o mantenimiento.
8. `inventario_equipo` — Relación N:M entre inventarios y equipos censados.
9. `inventario_usuario` — Relación N:M de usuarios participantes en cada inventario.
10. `transferencias_equipo` — Historial de movimientos de equipos entre hospitales.

---

## Estructura del Proyecto

```text
├── app/
│   ├── __init__.py
│   ├── database.py               # Conexión a PostgreSQL y sesiones SQLAlchemy
│   ├── main.py                   # API REST, exportación Excel, control SHA-256 y motor de alertas
│   ├── models.py                 # Modelos ORM de las 10 tablas
│   └── schemas.py                # Validaciones de entrada y salida (Pydantic v2)
├── frontend/
│   ├── css/
│   │   └── styles.css            # Estilos institucionales CMMS, tarjetas, modales y dropzones
│   ├── vendor/                   # Bootstrap 5 y Bootstrap Icons locales (modo offline)
│   ├── dashboard.html            # Interfaz principal con los 8 módulos y expediente de equipos
│   ├── favicon.svg               # Ícono local de la aplicación
│   └── login.html                # Inicio de sesión, registro y recuperación de contraseña
├── sql/
│   └── 01_tablas.sql             # Script DDL de tablas, restricciones, índices y migraciones
├── archivos_subidos/             # PDFs, imágenes, avatares y control de CSV (ignorado en Git)
├── .env                          # Variables de entorno locales (ignorado en Git)
├── .gitignore
├── Guía de Instalación y Uso.md  # Guía paso a paso de instalación y manual de usuario
├── README.md
└── requirements.txt
```

---

## Inicio Rápido

```bash
git clone https://github.com/luisp0rras/DB_servicio-social_IMSS
cd backend_
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Abre en tu navegador: `http://127.0.0.1:8000` (o la documentación interactiva en `http://127.0.0.1:8000/docs`).

Para ver la configuración completa de PostgreSQL, el archivo `.env`, cómo crear tu primer administrador y cómo usar cada pantalla, consulta la **[Guía de Instalación y Uso](https://github.com/luisp0rras/DB_servicio-social_IMSS/blob/main/Gu%C3%ADa%20de%20Instalaci%C3%B3n%20y%20Uso.md)**.