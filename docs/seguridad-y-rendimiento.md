# Seguridad, sesiones y rendimiento (v1.5)

Este documento explica qué cambió en la versión 1.5 de SIGEM, por qué cambió y cómo funciona ahora. Está pensado para quien mantenga el sistema y para revisiones del área de informática.

## Resumen: antes y después

| Tema | Antes (v1.4) | Ahora (v1.5) |
|---|---|---|
| **Quién eres para el servidor** | El navegador guardaba tus datos en `localStorage` y mandaba `?id_admin=1`. El servidor creía ese número. | El servidor entrega un **pase firmado** en una cookie protegida y lo revisa en cada petición. El número que manda el navegador ya no sirve para hacerse pasar por otro. |
| **Uso de la API sin iniciar sesión** | Posible: cualquiera en la red podía consultar, crear o borrar datos llamando a la API directamente. | Imposible: toda ruta de datos responde **401** sin sesión válida. |
| **Archivos subidos (`/archivos`)** | Públicos para cualquiera que conociera la dirección. | Requieren sesión. Si se abren en una pestaña sin sesión, llevan al login. |
| **Documentación `/docs`** | Siempre visible, con todas las rutas de la API. | Solo con `SIGEM_MODO=desarrollo` en `.env`. |
| **Cuentas nuevas** | Nacían como `EMPLEADO` y podían entrar de inmediato. | Nacen **inactivas (pendientes)**. Un administrador las aprueba desde *Usuarios y permisos*. |
| **Cerrar sesión** | Solo borraba los datos del navegador. | Invalida el pase en el servidor y borra la cookie. |
| **Desactivar una cuenta** | La persona seguía usando el sistema mientras no recargara la página. | Queda fuera en su siguiente clic. |
| **Cambiar contraseña** | Las sesiones abiertas en otras computadoras seguían activas. | Se cierran solas: el pase lleva una huella de la contraseña. |
| **Intentos de login** | Ilimitados. | 5 fallos por equipo y correo → espera de 15 minutos. |
| **Código de recuperación (6 dígitos)** | Intentos ilimitados; generado con `random`. | Máximo 5 intentos por código y 3 códigos por correo cada 15 minutos; generado con `secrets`. |
| **Editar perfil, foto o contraseña** | Se podía modificar la cuenta de otra persona cambiando el número en la dirección. | Solo el dueño de la cuenta, verificado por la sesión. |
| **Tipos de archivo** | Se aceptaba cualquier archivo (incluso páginas HTML con código). | Solo imágenes en fotos de perfil. En documentos: PDF, imágenes y documentos de Office. Máximo 25 MB (configurable). |
| **Datos de registro** | Sin validar: un "nombre" podía contener código que se ejecutaba al verlo un administrador. | Nombres solo con letras; nombre de usuario con caracteres seguros; contraseña nueva de 8 caracteres o más. La tabla de usuarios además escapa el texto. |
| **Contraseñas antiguas en texto plano** | Se seguían aceptando tal cual. | Se convierten automáticamente a `bcrypt` la próxima vez que la persona entra. |
| **Cabeceras de seguridad** | Ninguna. | `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` y `Referrer-Policy: same-origin` en todas las respuestas. |
| **Catálogos del panel** | Cada cambio de pantalla descargaba de nuevo **todos** los equipos, hospitales, proveedores e inventarios (25 lugares del código). | Se reutilizan mientras no haya cambios (máximo 60 s). Si varias partes los piden al mismo tiempo, se descargan una sola vez. El botón *Actualizar* siempre trae datos nuevos. |
| **Listas desplegables** | Se reconstruían una opción a la vez, lo que se volvía lento con catálogos grandes. | Se arman de una sola vez y conservan la opción que tenías elegida. |
| **Índices en la base de datos** | Faltaban en documentos, inventarios, transferencias y proveedor de mantenimientos. | El servidor los crea solo al arrancar (también están en `sql/01_tablas.sql`). |

## Cómo funciona la sesión

1. **Inicio de sesión** (`POST /usuarios/login`): si el correo y la contraseña son correctos y la cuenta está activa, el servidor genera un pase con:
   - el id del usuario,
   - la hora de vencimiento (`SESION_HORAS`, 12 por defecto),
   - una huella de su contraseña,
   - un identificador único.

   El pase se firma con HMAC-SHA256 usando `SIGEM_SECRET_KEY` y se entrega en la cookie `sigem_sesion` con `HttpOnly` (el JavaScript no puede leerla), `SameSite=Strict` (otros sitios no pueden usarla) y, si `COOKIE_SEGURA=true`, `Secure` (solo por HTTPS).
2. **Cada petición** pasa primero por `MiddlewareSesion` (`app/seguridad.py`), que valida firma, vencimiento, revocación, rol actual (`ADMIN` o `EMPLEADO`) y que la contraseña no haya cambiado. Si algo falla en una ruta protegida, responde 401.
3. **Dentro de los endpoints**, `obtener_usuario_sesion(db)` devuelve al usuario autenticado, y `verificar_es_admin(db, id_admin)` exige que sea `ADMIN`. El parámetro `id_admin` que manda el frontend se conserva por compatibilidad, pero si no coincide con el usuario de la sesión la petición se rechaza con 403.
4. **Cerrar sesión** (`POST /usuarios/logout`) revoca el pase y borra la cookie.

### Rutas públicas (no requieren sesión)

`GET /`, `GET /app/...` (archivos de la interfaz), `GET /favicon.ico`, `GET /usuarios/sesion`, `POST /usuarios/login`, `POST /usuarios/logout`, `POST /usuarios/registro`, `POST /usuarios/recuperar-password/solicitar` y `POST /usuarios/recuperar-password/confirmar`. Con `SIGEM_MODO=desarrollo` también `/docs`, `/redoc` y `/openapi.json`.

### Rutas nuevas

| Ruta | Para qué sirve |
|---|---|
| `GET /usuarios/yo` | Datos actuales del usuario de la sesión. El panel la llama al abrir para confirmar la sesión y actualizar el rol. |
| `GET /usuarios/sesion` | Pública. Responde `{"activa": true/false}`. La usa el login para saltar al panel si ya hay sesión. |
| `POST /usuarios/logout` | Cierra la sesión en el servidor. |

### Limitaciones conocidas

- **HTTP sin cifrar:** mientras el servidor funcione con `http://`, alguien que espíe la red podría copiar la cookie. Para cerrar ese hueco hay que poner HTTPS (por ejemplo con un proxy nginx o IIS y un certificado interno) y activar `COOKIE_SEGURA=true`.
- **Datos en memoria:** la lista de sesiones cerradas y los contadores de intentos viven en la memoria del servidor. Si se reinicia, se pierden. Los pases cerrados igual vencen solos en `SESION_HORAS`.
- **Sin `SIGEM_SECRET_KEY`:** el servidor funciona con una clave temporal, pero todas las sesiones se cierran cada vez que se reinicia. Se muestra un aviso en la consola.
- **Un solo proceso:** lo anterior supone un solo proceso de uvicorn, que es lo recomendado para este volumen. Con varios procesos (`--workers`), cada uno tendría su propia lista de sesiones cerradas y de intentos.

## Cuentas pendientes de aprobación

- El registro (`POST /usuarios/registro`) crea la cuenta con rol `INACTIVO`.
- Al intentar entrar, la persona ve: *"Tu cuenta está inactiva. Si te acabas de registrar, un Administrador debe aprobarla…"*.
- El administrador ve un contador junto a **Usuarios** en el menú y un aviso **Por aprobar** en *Usuarios y permisos*. Las cuentas pendientes aparecen primero y resaltadas. Para aprobar, se cambia su rol a **Empleado** o **Administrador**.
- No se usó un estado nuevo `PENDIENTE` para no tener que modificar la base de datos: `INACTIVO` cubre tanto las cuentas nuevas como las bloqueadas.

## Archivos modificados

| Archivo | Cambio |
|---|---|
| `app/seguridad.py` | **Nuevo.** Pases firmados, middleware, límite de intentos, caché de usuarios. Solo usa la biblioteca estándar y `anyio` (que ya viene con FastAPI). |
| `app/main.py` | Middleware y configuración de `/docs`; login, logout y rutas `/usuarios/yo` y `/usuarios/sesion`; validación por sesión en las rutas de administrador y de perfil; registro pendiente; tipos y tamaño de archivos; límites de intentos; índices al arrancar. |
| `app/schemas.py` | Reglas de captura para nombres, nombre de usuario, contraseña nueva y foto de perfil. |
| `frontend/dashboard.html` | Confirmación de sesión al abrir, manejo de 401, cierre de sesión real, caché de catálogos, aviso y contador de cuentas pendientes, escape de texto en la tabla de usuarios, errores de validación legibles. |
| `frontend/login.html` | Detección de sesión con el servidor, mensajes de sesión vencida o cerrada, aviso de cuenta pendiente, contraseña mínima de 8. |
| `frontend/css/styles.css` | Contador del menú lateral. |
| `sql/01_tablas.sql` | Sección 17: índices de rendimiento. |
| `tests/` | **Nuevo.** Pruebas automáticas de sesiones y validaciones. |
| `.env.example` | **Nuevo.** Plantilla con todas las variables. |

## Pruebas automáticas

```powershell
python -m unittest discover -s tests -v
```

- `tests/test_seguridad.py` (22 pruebas): firma y alteración de pases, vencimiento, revocación, huella de contraseña, límite de intentos, rutas públicas y protegidas, y comportamiento del middleware con peticiones simuladas: 401, redirección al login, cuentas inactivas o eliminadas, cabeceras y propagación del usuario a código en hilos.
- `tests/test_esquemas_usuario.py` (11 pruebas): reglas de nombres, nombre de usuario, contraseña y foto. Necesitan `email-validator`, que viene en `requirements.txt`. Si falta, se omiten con un aviso.

No necesitan PostgreSQL ni el servidor encendido.
