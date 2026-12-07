# Guía de Instalación y Uso — SIGEM

Esta guía explica paso a paso cómo descargar, configurar y arrancar la **web app** desde cero en una computadora con Windows, así como el flujo básico para usarlo en el día a día.

---

## Parte 1: Requisitos Previos

Antes de empezar, asegúrate de tener instalado lo siguiente:

1. **Git:** Para clonar el repositorio ([git-scm.com](https://git-scm.com/)).
2. **Python 3.10 o superior:** Al instalarlo en Windows, marca la casilla **"Add Python to PATH"** ([python.org](https://www.python.org/)).
3. **PostgreSQL (con pgAdmin 4):** Motor de base de datos ([postgresql.org](https://www.postgresql.org/)). Recuerda la contraseña que elijas para el usuario `postgres`.

Puedes comprobar que Python y Git están listos abriendo **PowerShell** y ejecutando:

```powershell
python --version
git --version
```

---

## Parte 2: Instalación Paso a Paso

### 1. Clonar el repositorio

Abre PowerShell en la carpeta donde quieras guardar el proyecto y ejecuta:

```powershell
git clone https://github.com/luisp0rras/DB_servicio-social_IMSS
cd backend_
```

### 2. Crear y activar el entorno virtual

Esto mantiene las librerías de Python aisladas del resto de tu computadora:

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
```

> **Nota si PowerShell bloquea el script:** Ejecuta una sola vez `Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned`, confirma con `S` y vuelve a correr `.\venv\Scripts\Activate.ps1`. Sabrás que está activo cuando veas `(venv)` al inicio de la línea.

### 3. Instalar las dependencias

Con el entorno virtual activo, instala los paquetes del proyecto:

```powershell
pip install -r requirements.txt
```

### 4. Crear la base de datos en PostgreSQL

1. Abre **pgAdmin 4** e inicia sesión con tu contraseña de `postgres`.
2. Da clic derecho en **Databases** -> **Create** -> **Database...**
3. Ponle un nombre claro, por ejemplo: `sigem_biomedica` (o el nombre que prefieras) y guarda.
4. Da clic derecho sobre la base de datos recién creada y selecciona **Query Tool**.
5. Abre el archivo `sql/01_tablas.sql` del proyecto (ícono de carpeta o copia y pega su contenido) y ejecútalo con **F5** (botón *Play*).
6. Verifica en **Schemas -> public -> Tables** que se hayan creado las **10 tablas**.

### 5. Configurar el archivo `.env`

En la carpeta raíz del proyecto (al mismo nivel que `README.md` y `requirements.txt`), crea un archivo llamado `.env` con el siguiente contenido y ajusta tus datos:

```env
# Conexión a PostgreSQL
DATABASE_URL=postgresql://postgres:TU_CONTRASENA_POSTGRES@localhost:5432/sigem_biomedica

# Seguridad de sesiones (obligatorio, ver la nota de abajo)
SIGEM_SECRET_KEY=PEGA_AQUI_LA_CLAVE_GENERADA
SESION_HORAS=12
COOKIE_SEGURA=false
SIGEM_MODO=desarrollo
MAX_ARCHIVO_MB=25

# Configuración de correo Gmail (opcional, solo para alertas y recuperación de contraseña)
SMTP_SERVER=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=tu_correo@gmail.com
SMTP_PASSWORD=tu_contrasena_de_aplicacion_de_16_letras
```

También puedes copiar el archivo `.env.example` del proyecto, renombrarlo a `.env` y llenar tus datos.

> **Clave secreta (`SIGEM_SECRET_KEY`):** firma las sesiones de los usuarios. Genera una propia con el entorno virtual activo:
> ```powershell
> python -c "import secrets; print(secrets.token_urlsafe(48))"
> ```
> Copia el resultado (una línea larga de letras y números) y pégalo después de `SIGEM_SECRET_KEY=`. No la compartas ni la subas a GitHub. Si no la configuras, el sistema funciona, pero todos tendrán que volver a iniciar sesión cada vez que reinicies el servidor.
>
> **Otras variables de seguridad:**
> - `SESION_HORAS`: cuánto dura una sesión antes de pedir contraseña otra vez (12 = un turno).
> - `COOKIE_SEGURA`: cámbialo a `true` solo cuando el servidor funcione con `https://`.
> - `SIGEM_MODO=desarrollo` muestra la documentación de la API en `/docs`. En el servidor que usen los hospitales bórralo o pon `produccion`.
> - `MAX_ARCHIVO_MB`: tamaño máximo de documentos y fotos.

> **Sobre Gmail (`SMTP_PASSWORD`):** Gmail no acepta tu contraseña normal para aplicaciones externas. Debes activar la *Verificación en dos pasos* en tu cuenta de Google, ir a **Contraseñas de aplicaciones**, generar una para "SIGEM" y pegar ese código de 16 caracteres (sin espacios) en `SMTP_PASSWORD`.
> **Operación sin internet:** Si usarás el sistema dentro de una intranet sin salida a internet, puedes dejar los campos `SMTP_*` vacíos; todos los módulos locales y la campanita de alertas funcionarán sin problema.

### 6. Arrancar el servidor

Con `(venv)` activo en PowerShell, ejecuta:

```powershell
uvicorn app.main:app --reload
```

Si quieres que otras computadoras conectadas a la **misma red local (Wi-Fi o Ethernet del hospital)** puedan entrar a SIGEM usando tu IP local:

```powershell
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

> **Nota:** Al arrancar, FastAPI verifica automáticamente que la tabla `usuarios` admita el rol `INACTIVO` (migración segura para bases de datos creadas con versiones anteriores).

Luego abre tu navegador en:
- **Aplicación web:** `http://127.0.0.1:8000`
- **Documentación API (Swagger):** `http://127.0.0.1:8000/docs` (solo con `SIGEM_MODO=desarrollo`)
- **Prueba rápida de conexión a BD:** `http://127.0.0.1:8000/health-db` (requiere haber iniciado sesión en ese navegador)

### 7. Crear tu primer usuario Administrador

Por seguridad, todas las cuentas nuevas creadas desde la pantalla de registro nacen **inactivas (pendientes de aprobación)** y no pueden entrar hasta que un administrador les asigna un rol. Como en una instalación nueva todavía no hay administrador, la primera cuenta se aprueba desde pgAdmin:

1. Entra a `http://127.0.0.1:8000`, haz clic en **Crear cuenta** y regístrate con tu correo.
2. Abre **pgAdmin 4** -> **Query Tool** sobre tu base de datos y ejecuta:

```sql
UPDATE usuarios
SET rol = 'ADMIN'
WHERE correo = 'tu_correo@ejemplo.com';
```

3. Inicia sesión en la web. Verás habilitados todos los botones de administración y el módulo **Usuarios** en el menú lateral. A partir de aquí aprobarás las cuentas nuevas y podrás dar rol `ADMIN`, cambiar a `EMPLEADO` o bloquear cuentas como `INACTIVO` directo desde la interfaz.

---

## Parte 3: Guía de Uso Diario

### 1. Panel de Control
- Al entrar verás **6 recuadros KPI** clicables:
  - **Equipos Registrados:** Conteo total con desglose de operando y sin estatus.
  - **Disponibilidad:** Porcentaje calculado únicamente sobre los equipos con estatus conocido (`Funcional` y `Fuera de servicio/Inactivo`).
  - **Fuera de Servicio:** Muestra en rojo los equipos confirmados como `Fuera de servicio/Inactivo` y en una etiqueta ámbar los que están en `Sin información` (pendientes de clasificación). Puedes hacer clic en el **recuadro** para ver ambos grupos juntos, en el **número rojo** para filtrar solo inactivos, o en la **etiqueta ámbar** para filtrar solo *Sin información*.
  - **Garantías (30d)**, **Mantenimientos** y **Unidades Médicas**.
- Debajo tienes **Estado por Unidad Médica** (clic en cualquier hospital para ver solo sus equipos) y la **Agenda de Alertas** ordenada por urgencia.
- **Clic en una alerta = ir directo al registro.** Funciona igual en la Agenda y en la campanita:
  - **Garantía:** se abre *Equipos médicos* mostrando solo ese equipo. Desde ahí puedes abrir su expediente, editarlo o exportarlo a Excel.
  - **Mantenimiento:** se abre *Mantenimientos* con el historial de ese equipo y la orden de la alerta **resaltada en dorado**.
  - Arriba de la tabla aparece un aviso **Desde alertas** con el equipo mostrado. Usa **Ver todos los equipos** o **Ver todos los mantenimientos** para regresar a la lista completa. El filtro también se quita solo si cambias cualquier filtro, usas la búsqueda superior o entras a la sección desde el menú lateral.
  - La alerta abierta queda marcada como vista en la campanita.
- En la barra superior puedes buscar cualquier equipo por nombre, `NNI` o `SN` sin importar en qué sección estés, y revisar la **campanita** de notificaciones.

### 2. Levantamiento de Inventarios, Hospitales e Importación CSV
1. Entra a **Inventarios** (puedes alternar entre vista de **Tarjetas** y **Lista**). Si necesitas ver, agregar, editar o eliminar unidades médicas, usa el botón **Hospitales**.
2. Haz clic en **Iniciar Nuevo Inventario**, escribe la **ciudad** para filtrar los hospitales de esa localidad, elige el hospital (o regístralo ahí mismo si es nuevo), la fecha y los participantes.
3. Se abrirá una pantalla enfocada únicamente en ese inventario con dos formas de captura:
   - **Registro Manual:** Captura equipo por equipo (incluyendo año de adquisición y estatus *Funcional*, *Fuera de servicio/Inactivo* o *Sin información*). Los campos `SN` y `NNI` son opcionales si el equipo no cuenta con ellos.
   - **Importación Masiva desde Excel / CSV:**
     1. Descarga la **Plantilla CSV de Ejemplo** desde la misma pestaña.
     2. Prepara tu archivo en Excel cuidando que la fila 1 tenga exactamente los encabezados esperados (`nombre_equipo`, `area`, `subarea`, `marca`, `modelo`, `anio_adquisicion`, `sn`, `nni`, `garantia`, `fecha_expgarantia`, `estatusfuncional`, `observaciones`).
     3. Deja las celdas vacías cuando no tengas el dato; SIGEM las guarda como `NULL` en la base de datos y las muestra automáticamente con su leyenda estandarizada en pantalla y Excel:
        - `area`, `subarea`, `anio_adquisicion` vacías -> **Sin información**
        - `nni` vacía -> **Sin NNI**
        - `sn` vacía -> **Sin número de serie**
        - `marca` / `modelo` vacías -> **Sin marca/modelo** (o **Sin marca** / **Sin modelo** si falta solo uno)
        - `garantia` vacía o `NO` -> **Sin garantía**
        - `estatusfuncional`: `SI` -> **Funcional**, `NO` -> **Fuera de servicio/Inactivo**, celda vacía -> **Sin información**
        - `observaciones` vacía -> **Sin observaciones**
     4. Guarda en Excel como **CSV UTF-8 (delimitado por comas) (*.csv)**.
     5. Arrastra el archivo a la zona punteada y presiona **Importar CSV**.
     - *Seguridad:* El sistema calcula la huella `SHA-256` del archivo para evitar que se suba dos veces el mismo CSV por error, y omite automáticamente equipos cuyo `SN` o `NNI` ya exista en la base de datos.
4. Cuando termines el censo, presiona **Finalizar Inventario** para bloquear nuevas ediciones. Puedes descargar su reporte en **Exportar (.xlsx)** en cualquier momento.

### 3. Catálogo de Equipos Médicos y Expediente Unificado
- Usa los filtros superiores para combinar búsqueda por texto, inventario, hospital, proveedor, área, marca, **año de adquisición**, garantía o estatus (*Funcional*, *Fuera de servicio/Inactivo*, *Sin información* o *Fuera de servicio y Sin info*), y exporta esa selección exacta a Excel.
- Haz clic en el **nombre de cualquier equipo** (o en el ícono de expediente) para abrir su **Ficha Unificada** con 4 pestañas: *General*, *Mantenimientos*, *Transferencias* y *Documentos*, más accesos rápidos para editarlo, transferirlo o cargarle un archivo.
- Para dar de alta equipos sin abrir un inventario, usa **+ Nuevo Equipo**, que cuenta con dos pestañas:
  - **Registro Individual / Varios:** Escribe la **ciudad** para filtrar el hospital, llena los datos del equipo y, si vas a capturar varios seguidos, activa **Añadir varios equipos** (o usa **Guardar y añadir otro**) para mantener la ventana abierta conservando Ciudad, Hospital, Proveedor y Área.
  - **Importación Masiva desde CSV:** Elige ciudad, hospital (y proveedor opcional), revisa el recordatorio de columnas y arrastra tu archivo `.csv`.
- Para mover un equipo a otra unidad médica, usa el botón de **Transferir** (flechas encontradas); el cambio actualiza el hospital actual y guarda el registro con fecha y motivo/oficio en la bitácora.

### 4. Mantenimientos
- Al hacer clic en **Registrar Mantenimiento**, escribe primero la **Ciudad** (opcional) para filtrar la lista de hospitales, elige el **Hospital** y usa el buscador por `NNI`, `SN` o nombre para ubicar el equipo rápidamente.
- Selecciona el equipo de la lista y confirma sus datos en el recuadro de vista previa (nombre, área, marca, modelo, `NNI` y `SN`) antes de guardar.
- Si capturas una **Próxima Fecha Programada**, el sistema comenzará a monitorearla automáticamente en la campanita (30 días) y enviará el aviso por correo cuando falten 7 días o si llega a vencerse.

### 5. Proveedores y Documentos
- En **Proveedores** puedes alternar entre **Tarjetas** (con enlaces rápidos a correo y teléfono) y **Lista**. Si eliminas un proveedor, los equipos y mantenimientos anteriores conservan su historial sin borrarse.
- En **Documentos**, al presionar **Subir Documento**, elige si el archivo pertenece a un **Inventario**, **Mantenimiento** o **Equipo Médico**. Usa los filtros dinámicos (ciudad, hospital, fecha, proveedor o `NNI`/`SN`), elige el registro en la lista, confirma los datos en la tarjeta de vista previa y arrastra tu PDF o imagen a la zona punteada.

### 6. Mi Perfil y Usuarios
- En **Mi Perfil** cada usuario puede subir su foto (JPG, PNG, GIF, WEBP o BMP), cambiar su `username` y actualizar su contraseña (mínimo 8 caracteres). Al cambiar la contraseña, las sesiones abiertas en otras computadoras se cierran solas.
- En **Usuarios** (solo `ADMIN`):
  - **Aprobar cuentas nuevas:** cuando alguien se registra, aparece un número junto a **Usuarios** en el menú y un aviso **Por aprobar**. Las cuentas pendientes salen primero y resaltadas. Para aprobar una, cambia su rol de *Inactivo / pendiente* a **Empleado** o **Administrador**. Avísale a la persona que ya puede entrar.
  - Cambiar roles entre `EMPLEADO` y `ADMIN`, bloquear cuentas dejándolas como `INACTIVO` (la persona queda fuera en su siguiente clic) o eliminar usuarios.

### 7. Sesión y seguridad
- La sesión dura **12 horas** (configurable con `SESION_HORAS`). Al vencer, el sistema te lleva al login con un aviso y solo tienes que volver a entrar.
- **Cerrar sesión** la invalida también en el servidor. Úsalo siempre en computadoras compartidas.
- Tras **5 intentos fallidos** de contraseña, ese correo queda bloqueado 15 minutos en esa computadora.
- En **Documentos** se aceptan PDF, imágenes y documentos de Office (Word, Excel, LibreOffice, texto y CSV), de hasta 25 MB (configurable con `MAX_ARCHIVO_MB`).
- El detalle técnico de cómo funciona está en [`docs/seguridad-y-rendimiento.md`](docs/seguridad-y-rendimiento.md).

---

## Solución Rápida de Problemas

| Problema | Causa probable | Solución |
| :--- | :--- | :--- |
| Error al activar `venv` en PowerShell | Política de ejecución de scripts en Windows | Ejecuta `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` y vuelve a activar `.\venv\Scripts\Activate.ps1`. |
| `Error al conectar con la base de datos` en `/health-db` | Servicio de PostgreSQL detenido o datos erróneos en `.env` | Verifica que PostgreSQL esté corriendo y que usuario, contraseña, puerto (`5432`) y nombre de BD coincidan en `.env`. |
| No se ven los cambios visuales tras actualizar el código | Caché del navegador | Recarga la página con **`Ctrl + F5`** (recarga forzada). |
| No salen los correos de alertas o recuperación | Sin internet o contraseña normal de Gmail en `.env` | Verifica tu conexión y asegúrate de usar una **Contraseña de aplicación** de 16 caracteres de Google en `SMTP_PASSWORD`. |
| Error `Este archivo CSV ya fue importado` | Protección anti-duplicados `SHA-256` | Si cancelas un inventario, la huella se libera sola. Si borraste equipos cargados por **Catálogo Directo** y necesitas resubir exactamente el mismo CSV, elimina esa entrada (o el archivo) en `archivos_subidos/.csv_importados.json`. |
| Error al cambiar un usuario a `INACTIVO` en una BD antigua | Restricción `CHECK` antigua en `usuarios.rol` | Reinicia `uvicorn` (aplica la migración automática) o ejecuta la sección 16 de `sql/01_tablas.sql` en pgAdmin 4. |
| Todos tienen que volver a entrar cada vez que reinicio el servidor | Falta `SIGEM_SECRET_KEY` en `.env` (la consola muestra un **AVISO**) | Genera la clave como se explica en el paso 5, pégala en `.env` y reinicia `uvicorn`. |
| `/docs` muestra "Not Found" | La documentación está oculta en producción | Agrega `SIGEM_MODO=desarrollo` al `.env` y reinicia (solo en tu computadora de desarrollo). |
| Una persona se registró y no puede entrar | Las cuentas nuevas quedan pendientes | Un administrador debe aprobarla en **Usuarios** cambiando su rol a **Empleado**. |
| "Demasiados intentos fallidos" | 5 contraseñas incorrectas seguidas | Espera 15 minutos o reinicia el servidor para liberar el bloqueo. |
| "Tipo de archivo no permitido" | Se intentó subir un formato no aceptado (por ejemplo `.svg` o `.html`) | Convierte el archivo a PDF o a una imagen JPG/PNG. |
| Al abrir el sistema regresa al login con "Tu sesión venció" | La sesión de 12 h terminó, se cerró, se cambió la contraseña o un administrador desactivó la cuenta | Vuelve a iniciar sesión. |

---

## Pruebas automáticas

Con el entorno virtual activo y desde la carpeta del proyecto:

```powershell
python -m unittest discover -s tests -v
```

Deben salir todas en `ok`. No necesitan la base de datos ni el servidor encendido.