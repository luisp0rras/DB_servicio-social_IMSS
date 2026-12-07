# Flujo de Trabajo del Sistema

## Descripción

SIGEM (Sistema Integral de Gestión de Equipo Médico) gestiona el equipo médico de las unidades del IMSS: hospitales, inventarios, usuarios participantes, equipos, proveedores, mantenimientos, transferencias entre hospitales, documentos y alertas de vencimiento.

El sistema tiene tres capas:

```text
Navegador (interfaz web: login.html y dashboard.html)
↓
Servidor FastAPI (app/main.py)
   ├─ Middleware de sesión (app/seguridad.py): identifica al usuario en cada petición
   └─ Reglas del negocio: validaciones, asociaciones automáticas y permisos
↓
PostgreSQL (10 tablas)  +  carpeta archivos_subidos/ (PDFs, imágenes y fotos de perfil)
```

> **Cambio respecto al diseño original:** en la primera versión, la automatización se hacía con *triggers* y tablas auxiliares (`hospital_actual`, `inventario_actual` y `equipos_importacion`). Ahora esa lógica vive en el servidor FastAPI. Cada operación indica de forma explícita a qué hospital e inventario pertenece, así que se pueden capturar **varios inventarios en distintos hospitales al mismo tiempo** sin que uno pise al otro. El script `sql/01_tablas.sql` ya no crea esos triggers ni esas tablas.

---

# Flujo General

```text
0. Acceso (registro → aprobación por un administrador → inicio de sesión)
↓
1. Hospital (unidad médica)
↓
2. Inventario (levantamiento EN_PROCESO en un hospital y una fecha)
↓
3. Usuarios participantes
↓
4. Captura de equipos (manual o importación CSV)
↓
5. Finalizar inventario (queda cerrado)

Operación continua sobre los equipos ya registrados:
   ├─ Proveedores
   ├─ Mantenimientos
   ├─ Transferencias entre hospitales
   ├─ Documentos
   └─ Alertas de garantías y mantenimientos
```

---

# 0. Acceso y usuarios

```text
Registro (pantalla de login)
↓
Cuenta creada con rol INACTIVO (pendiente de aprobación)
↓
Un ADMIN la aprueba en "Usuarios y permisos" (rol EMPLEADO o ADMIN)
↓
Inicio de sesión → el servidor entrega una cookie de sesión firmada
↓
Cada petición se valida con esa sesión
```

- Al registrarse se validan nombres (solo letras), nombre de usuario (caracteres seguros) y contraseña (mínimo 8 caracteres).
- La sesión dura 12 horas (configurable con `SESION_HORAS`). Se invalida al cerrar sesión, al cambiar la contraseña o si un administrador desactiva la cuenta.
- Tras 5 intentos fallidos de contraseña, ese correo queda bloqueado 15 minutos en esa computadora.
- Recuperación de contraseña: código de 6 dígitos por correo, válido 15 minutos y con máximo 5 intentos. Requiere SMTP configurado.
- **Primer administrador de una instalación nueva:** se registra normalmente y se aprueba desde pgAdmin:

```sql
UPDATE usuarios SET rol = 'ADMIN' WHERE correo = 'tu_correo@ejemplo.com';
```

Roles:

| Rol | Puede |
|---|---|
| `ADMIN` | Todo: crear y finalizar inventarios, editar y eliminar registros, transferir equipos, importar catálogos y administrar usuarios. |
| `EMPLEADO` | Consultar todo, capturar equipos en inventarios abiertos, registrar hospitales, proveedores y mantenimientos, y subir documentos. |
| `INACTIVO` | Nada: cuenta pendiente de aprobación o bloqueada. |

Detalle técnico en `docs/seguridad-y-rendimiento.md`.

---

# 1. Registro de Hospital

Se registra la unidad médica: nombre, ciudad y estado (Chihuahua por defecto).

```text
Interfaz: Inventarios → botón "Hospitales"
API:      POST /hospitales/
Tabla:    hospital
```

- Cualquier usuario con sesión puede registrar hospitales. Editarlos y eliminarlos es solo para `ADMIN`.
- El hospital también se puede registrar desde la ventana de "Nuevo inventario" si aún no existe.

---

# 2. Creación de Inventario

Un administrador abre un levantamiento indicando **hospital, fecha y participantes**.

```text
Interfaz: Inventarios → "Nuevo inventario"
API:      POST /inventarios/   (solo ADMIN)

hospital elegido
↓
inventarios  (estado = 'EN_PROCESO')
↓
inventario_usuario  (participantes + el administrador que lo crea)
```

Resultado:

- El inventario queda ligado al hospital elegido, sin depender de un "hospital activo".
- El administrador que lo crea queda como participante de forma automática.
- Puede haber varios inventarios `EN_PROCESO` al mismo tiempo, en hospitales distintos.

---

# 3. Asociación de Usuarios

Los participantes se eligen al crear el inventario y se guardan en la tabla intermedia:

```text
usuarios
↓
inventario_usuario
↓
inventarios
```

Consulta de verificación: ver la sección *Consultas de Validación*.

---

# 4. Captura de Equipos

Hay cuatro formas de dar de alta equipos.

| Forma | Dónde | API | Quién |
|---|---|---|---|
| Manual dentro de un inventario | Pantalla de captura del inventario → *Registro manual* | `POST /inventarios/{id}/equipos/` | Cualquier usuario |
| CSV dentro de un inventario | Pantalla de captura → *Importación masiva* | `POST /inventarios/{id}/importar-csv` | Cualquier usuario |
| Alta individual (adquisiciones nuevas) | Equipos médicos → *Nuevo equipo* | `POST /equipos/` | `ADMIN` |
| CSV directo a un hospital (sin inventario) | Equipos médicos → *Nuevo equipo* → CSV | `POST /equipos/importar-csv` | `ADMIN` |

## 4.1 Captura dentro de un inventario

```text
equipo capturado
↓
Validaciones del servidor:
   - El inventario existe y está EN_PROCESO (si está FINALIZADO se rechaza)
   - SN / NNI no repetidos en toda la base de datos (si vienen vacíos se guardan como NULL)
↓
equipos  (id_hospital = hospital del inventario)
↓
inventario_equipo  (vínculo con el inventario)
```

Resultado:

- El equipo queda asignado automáticamente al hospital del inventario.
- El equipo queda asociado automáticamente al inventario.

## 4.2 Importación masiva desde CSV

```text
CSV exportado desde Excel (UTF-8 o Latin-1)
↓
Huella SHA-256 del archivo → si ese archivo ya se importó, se rechaza
↓
Lectura fila por fila
↓
Limpieza y validación de cada fila
↓
Detección de duplicados (SN / NNI) → las filas repetidas se omiten y se reportan
↓
Inserción en equipos (+ inventario_equipo si viene de un inventario)
↓
Resumen: equipos registrados, duplicados omitidos y detalle por fila
```

Columnas reconocidas (en minúsculas):

```text
nombre_equipo, area, subarea, marca, modelo, anio_adquisicion (o año_adquisicion / anio),
sn, nni, garantia, fecha_expgarantia, estatusfuncional, observaciones
```

Validaciones y limpieza:

- **Filas vacías:** se ignoran las filas sin nombre, sin SN y sin NNI.
- **Equipos sin código:** se aceptan equipos sin NNI ni SN (por ejemplo, camillas o mobiliario) siempre que tengan nombre.
- **Duplicados:** se omiten los NNI o SN ya registrados.
- **Leyendas vacías:** textos como "Sin NNI", "S/N", "N/A" o "null" se guardan como vacío.
- **Garantía:** se acepta `SI`, `TRUE` o `1`. Si dice que tiene garantía pero no trae fecha, se guarda como *sin garantía*.
- **Estatus funcional:**
  - `Funcional` para `SI`, `TRUE`, `funcional`, `activo` u `operativo`.
  - `Fuera de servicio/Inactivo` para `NO`, `FALSE`, `inactivo` o `fuera de servicio`.
  - Vacío equivale a *Sin información*.
- **Año de adquisición:** se acepta entre 1950 y 2100. Tolera formatos de Excel como `2024.0`.

> Si se cancela un inventario, la huella SHA-256 de sus CSV se libera para poder volver a importarlos.

---

# 5. Finalizar o cancelar el inventario

```text
Finalizar (ADMIN): PUT /inventarios/{id}/finalizar
   inventarios.estado = 'FINALIZADO'  → ya no admite equipos nuevos

Cancelar (ADMIN): DELETE /inventarios/{id}
   ├─ Elimina vínculos (inventario_equipo, inventario_usuario)
   ├─ Elimina sus documentos (registro y archivo físico)
   ├─ Opcional: da de baja los equipos capturados SOLO en ese inventario
   │   (con sus mantenimientos, transferencias y documentos)
   └─ Libera las huellas de CSV importados en ese inventario
```

Desde el listado de inventarios también se exporta cada inventario a Excel.

---

# 6. Registro de Proveedores

Empresas que dan servicio y mantenimiento a los equipos.

```text
Interfaz: Proveedores → "Agregar proveedor"
API:      POST /proveedores/
Tabla:    proveedor
```

Información almacenada:

- Nombre del proveedor
- Correo
- Teléfono
- Nombre de contacto

Al eliminar un proveedor (solo `ADMIN`), los equipos y mantenimientos conservan su historial.

---

# 7. Registro de Mantenimientos

```text
Interfaz: Mantenimientos → "Registrar mantenimiento"
   1. Ciudad
   2. Unidad médica / hospital
   3. Buscar equipo por NNI, SN o nombre
   4. Seleccionar equipo (se muestra una vista previa para confirmar)
API:      POST /mantenimientos/
Tabla:    mantenimientos
```

Tipos de mantenimiento:

```text
PREVENTIVO
CORRECTIVO
OTRO
```

Información almacenada:

- Equipo asociado
- Proveedor responsable (opcional)
- Fecha del mantenimiento
- Próxima fecha programada (alimenta las alertas)
- Observaciones

Cualquier usuario registra mantenimientos. Editarlos y eliminarlos es solo para `ADMIN`.

---

# 8. Transferencias entre hospitales

Cuando un equipo cambia de unidad médica (reubicación o préstamo):

```text
Interfaz: Equipos médicos → botón de transferencia, o expediente del equipo → "Transferir"
API:      POST /equipos/{id}/transferir   (solo ADMIN)

Validaciones:
   - El hospital destino existe y es distinto al actual
   - Motivo u oficio de al menos 5 caracteres
↓
transferencias_equipo  (origen, destino, usuario de la sesión, fecha y motivo)
↓
equipos.id_hospital = hospital destino
```

El historial completo se consulta en el expediente del equipo, pestaña **Transferencias**.

---

# 9. Registro de Documentos

Los documentos se asocian a **una sola** entidad:

```text
Documento → Inventario     (actas, minutas)
   o
Documento → Equipo         (manuales, garantías, certificados)
   o
Documento → Mantenimiento  (reportes técnicos)
```

```text
Interfaz: Documentos → "Subir documento" (o desde el expediente del equipo)
API:      POST /documentos/subir
Archivo:  archivos_subidos/<marca de tiempo>_<código>_<nombre original>
Tabla:    documentos (nombre y ruta del archivo)
```

- Formatos aceptados: PDF, imágenes (JPG, PNG, GIF, WEBP, BMP, TIFF) y documentos de Office (Word, Excel, LibreOffice, TXT y CSV).
- Tamaño máximo: 25 MB (configurable con `MAX_ARCHIVO_MB`).
- Los documentos se abren en el navegador con `GET /documentos/{id}/ver` y solo son accesibles con sesión iniciada.

---

# 10. Alertas de garantías y mantenimientos

```text
equipos.fecha_expgarantia  +  mantenimientos.prox_fecha
↓
GET /alertas/  (ventana de 30 días)
↓
├─ Campanita de notificaciones (barra superior)
├─ Agenda de alertas (panel de control)
└─ Detalle de alertas (tablas de garantías y mantenimientos)
```

- **Semáforo:**
  - Garantías: `POR_VENCER` o `VENCIDA`.
  - Mantenimientos: `PROXIMO` o `ATRASADO`.
- **Acceso directo:** al hacer clic en una alerta se abre el registro exacto. Una garantía lleva a *Equipos médicos* con ese equipo. Un mantenimiento lleva al historial del equipo con la orden resaltada. Detalle en `docs/alertas-acceso-directo.md`.
- **Correo único por hito:** un proceso en segundo plano revisa cada hora y manda un correo consolidado a los administradores solo en dos momentos:

```text
Faltan 7 días o menos  → correo preventivo → bandera *_7d_enviada = TRUE
Fecha vencida          → correo de vencimiento → bandera *_enviada = TRUE
```

Las banderas evitan que el mismo aviso se repita. El correo requiere SMTP configurado. Sin red, la campanita y la agenda siguen funcionando.

---

# 11. Consulta y reportes

- **Panel de control:** indicadores de equipos registrados, disponibilidad (solo sobre equipos con estatus conocido), fuera de servicio, garantías por vencer, mantenimientos próximos y unidades médicas, más el estado por hospital (`GET /dashboard/resumen`).
- **Catálogo de equipos:** filtros por texto, inventario, hospital, proveedor, área, marca, año, garantía y estatus.
- **Expediente del equipo:** datos generales, mantenimientos, transferencias y documentos en una sola ventana.
- **Exportar a Excel:** `GET /exportar/equipos-excel` con los mismos filtros de la tabla, y también por inventario.

---

# Permisos por acción

| Acción | EMPLEADO | ADMIN |
|---|:---:|:---:|
| Consultar panel, equipos, inventarios, mantenimientos, proveedores y documentos | ✅ | ✅ |
| Exportar a Excel | ✅ | ✅ |
| Registrar hospitales y proveedores | ✅ | ✅ |
| Capturar equipos (manual o CSV) en un inventario abierto | ✅ | ✅ |
| Registrar mantenimientos y subir documentos | ✅ | ✅ |
| Editar su propio perfil, foto y contraseña | ✅ | ✅ |
| Crear, finalizar o cancelar inventarios | — | ✅ |
| Alta individual de equipos e importación CSV directa | — | ✅ |
| Editar o eliminar equipos, hospitales, proveedores, mantenimientos y documentos | — | ✅ |
| Transferir equipos entre hospitales | — | ✅ |
| Aprobar cuentas, cambiar roles y eliminar usuarios | — | ✅ |

Todos los permisos se validan en el servidor con la sesión del usuario, no solo ocultando botones.

---

# Consultas de Validación

Consultas útiles en pgAdmin (**Query Tool**) para revisar un inventario. Cambia el número `1` por el id del inventario.

## Inventarios en proceso

```sql
SELECT i.id_inventario, h.nombre AS hospital, h.ciudad, i.fecha, i.estado
FROM inventarios i
JOIN hospital h ON h.id_hospital = i.id_hospital
WHERE i.estado = 'EN_PROCESO'
ORDER BY i.fecha DESC;
```

## Usuarios participantes de un inventario

```sql
SELECT u.id_usuario, u.primernombre, u.primerapellido, u.correo, u.rol
FROM inventario_usuario iu
JOIN usuarios u ON u.id_usuario = iu.id_usuario
WHERE iu.id_inventario = 1;
```

## Equipos registrados en un inventario

```sql
SELECT e.id_equipo, e.nombre_equipo, e.nni, e.sn, e.area, e.estatusfuncional
FROM inventario_equipo ie
JOIN equipos e ON e.id_equipo = ie.id_equipo
WHERE ie.id_inventario = 1
ORDER BY e.id_equipo;
```

## Asociación inventario – equipo – hospital

Verifica que cada equipo esté en el mismo hospital que su inventario. Si sale alguna fila, ese equipo se transfirió después de censarse.

```sql
SELECT i.id_inventario, e.id_equipo, e.nombre_equipo,
       hi.nombre AS hospital_del_inventario,
       he.nombre AS hospital_actual_del_equipo
FROM inventarios i
JOIN inventario_equipo ie ON ie.id_inventario = i.id_inventario
JOIN equipos e ON e.id_equipo = ie.id_equipo
JOIN hospital hi ON hi.id_hospital = i.id_hospital
LEFT JOIN hospital he ON he.id_hospital = e.id_hospital
WHERE e.id_hospital IS DISTINCT FROM i.id_hospital;
```

## Cuentas pendientes de aprobación o bloqueadas

```sql
SELECT id_usuario, primernombre, primerapellido, correo
FROM usuarios
WHERE rol = 'INACTIVO';
```

## Historial de transferencias de un equipo

```sql
SELECT t.fecha, ho.nombre AS origen, hd.nombre AS destino, t.motivo
FROM transferencias_equipo t
JOIN hospital ho ON ho.id_hospital = t.id_hospital_origen
JOIN hospital hd ON hd.id_hospital = t.id_hospital_destino
WHERE t.id_equipo = 1
ORDER BY t.fecha DESC;
```

---

# Funcionalidades Futuras

## Infraestructura
- Instalar la plataforma en un servidor dentro de la red institucional del IMSS, con arranque automático como servicio.
- HTTPS con certificado interno y `COOKIE_SEGURA=true`.
- Respaldos automáticos diarios de PostgreSQL y de `archivos_subidos/`.
- Correo con el servidor institucional en lugar de Gmail.

## Reportes
- Reportes en PDF (fichas de equipo y actas de inventario).

## Documentación
- Integración con almacenamiento externo (OneDrive).

## Operación sin conexión al servidor
- Captura de registros en el navegador cuando se pierda el enlace con el servidor, enviándolos al reconectarse.

---

# Estado Actual

✅ Base de datos implementada (10 tablas, restricciones e índices)

✅ Modelo relacional validado

✅ Lógica de asociación automática en el servidor (reemplaza a los triggers originales)

✅ API REST con FastAPI

✅ Interfaz web (panel de control y módulos completos, diseño institucional)

✅ Importación masiva desde CSV con protección contra duplicados

✅ Gestión de inventarios, equipos, mantenimientos, proveedores y documentos

✅ Transferencias de equipos entre hospitales con historial

✅ Alertas de garantías y mantenimientos (campanita, agenda con acceso directo y correo por hitos)

✅ Exportación a Excel

✅ Sesiones seguras, roles y registro con aprobación

✅ Pruebas automáticas de seguridad y validaciones (`tests/`)

🔜 Instalación en servidor de la red institucional

🔜 HTTPS y respaldos automáticos

🔜 Reportes en PDF
