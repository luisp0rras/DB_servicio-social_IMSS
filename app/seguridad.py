"""
Seguridad de sesiones de SIGEM.

Este módulo solo usa la biblioteca estándar de Python (más anyio, que ya viene con FastAPI),
por lo que no agrega dependencias nuevas al proyecto.

Cómo funciona
-------------
1. Al iniciar sesión, el servidor crea un "pase" (token) con el id del usuario, la hora de
   vencimiento y una huella de su contraseña, y lo firma con HMAC-SHA256 usando la clave
   secreta SIGEM_SECRET_KEY del archivo .env. Sin esa clave nadie puede fabricar ni alterar
   un pase.
2. El pase viaja en una cookie HttpOnly (el JavaScript de la página no puede leerla) y
   SameSite=Strict (otros sitios no pueden usarla).
3. `MiddlewareSesion` revisa la cookie en CADA petición. Si la ruta no es pública y el pase
   no es válido, responde 401 antes de llegar al código del endpoint.
4. El id del usuario autenticado queda disponible en `usuario_sesion_actual` (ContextVar),
   que usan `verificar_es_admin` y las demás validaciones de main.py.

Un pase deja de servir cuando:
- vence (SESION_HORAS, 12 h por defecto),
- el usuario cierra sesión (se revoca en memoria),
- cambia la contraseña (la huella ya no coincide),
- un administrador lo pasa a INACTIVO o lo elimina,
- o cambia SIGEM_SECRET_KEY.
"""
from __future__ import annotations

import base64
import contextvars
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from http.cookies import SimpleCookie
from typing import Callable, Dict, List, Optional, Tuple

import anyio

NOMBRE_COOKIE = "sigem_sesion"
ROLES_CON_ACCESO = {"ADMIN", "EMPLEADO"}

# Id del usuario dueño de la petición en curso (None si no hay sesión válida).
usuario_sesion_actual: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar(
    "usuario_sesion_actual", default=None
)

# ==========================================================
# CONFIGURACIÓN (se lee del .env la primera vez que se necesita)
# ==========================================================
_clave_cache: Optional[bytes] = None
_clave_es_temporal = False
_lock_clave = threading.Lock()


def obtener_clave_secreta() -> bytes:
    """
    Devuelve la clave para firmar sesiones.

    Si SIGEM_SECRET_KEY falta o es muy corta, se genera una clave aleatoria temporal: el
    sistema funciona, pero todas las sesiones se cierran cada vez que se reinicia el servidor.
    """
    global _clave_cache, _clave_es_temporal
    if _clave_cache is None:
        with _lock_clave:
            if _clave_cache is None:
                clave = (os.getenv("SIGEM_SECRET_KEY") or "").strip()
                if len(clave) >= 32:
                    _clave_cache = clave.encode("utf-8")
                else:
                    _clave_cache = secrets.token_bytes(32)
                    _clave_es_temporal = True
                    print(
                        "[Seguridad SIGEM] AVISO: falta SIGEM_SECRET_KEY (mínimo 32 caracteres) en .env. "
                        "Se usa una clave temporal y las sesiones se cerrarán al reiniciar el servidor."
                    )
    return _clave_cache


def clave_es_temporal() -> bool:
    obtener_clave_secreta()
    return _clave_es_temporal


def duracion_sesion_segundos() -> int:
    """Duración del pase. SESION_HORAS en .env (1 a 72); 12 horas por defecto, un turno."""
    try:
        horas = int(os.getenv("SESION_HORAS", "12"))
    except ValueError:
        horas = 12
    return max(1, min(horas, 72)) * 3600


def cookie_requiere_https() -> bool:
    """COOKIE_SEGURA=true solo cuando el servidor ya funciona con https://."""
    return (os.getenv("COOKIE_SEGURA") or "").strip().lower() in {"1", "true", "si", "sí", "yes"}


# ==========================================================
# PASES FIRMADOS
# ==========================================================
def _b64(datos: bytes) -> str:
    return base64.urlsafe_b64encode(datos).rstrip(b"=").decode("ascii")


def _b64_decodificar(texto: str) -> bytes:
    return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))


def _firmar(contenido: str) -> str:
    return _b64(hmac.new(obtener_clave_secreta(), contenido.encode("ascii"), hashlib.sha256).digest())


def huella_password(password_hash: str) -> str:
    """Resumen corto de la contraseña guardada: si la contraseña cambia, los pases viejos dejan de valer."""
    return hmac.new(obtener_clave_secreta(), b"pwd:" + (password_hash or "").encode("utf-8"), hashlib.sha256).hexdigest()[:24]


def crear_token_sesion(id_usuario: int, password_hash: str, ahora: Optional[float] = None) -> Tuple[str, int]:
    """Crea un pase firmado. Devuelve (token, segundos_de_vigencia)."""
    ahora = time.time() if ahora is None else ahora
    vigencia = duracion_sesion_segundos()
    carga = {
        "u": int(id_usuario),
        "exp": int(ahora) + vigencia,
        "h": huella_password(password_hash),
        "j": secrets.token_urlsafe(12),
    }
    contenido = _b64(json.dumps(carga, separators=(",", ":")).encode("utf-8"))
    return f"{contenido}.{_firmar(contenido)}", vigencia


def leer_token_sesion(token: Optional[str], ahora: Optional[float] = None) -> Optional[dict]:
    """Valida firma, formato, vencimiento y revocación. Devuelve la carga o None."""
    if not token or token.count(".") != 1 or len(token) > 512:
        return None
    contenido, firma = token.split(".", 1)
    if not hmac.compare_digest(firma, _firmar(contenido)):
        return None
    try:
        carga = json.loads(_b64_decodificar(contenido))
        id_usuario = int(carga["u"])
        expira = int(carga["exp"])
        huella = str(carga["h"])
        jti = str(carga["j"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None
    if (time.time() if ahora is None else ahora) >= expira:
        return None
    if token_revocado(jti):
        return None
    return {"u": id_usuario, "exp": expira, "h": huella, "j": jti}


# Pases cerrados con "Cerrar sesión" (jti -> vencimiento). Viven en memoria: si el servidor se
# reinicia se pierde la lista, pero esos pases igual vencen solos en SESION_HORAS.
_revocados: Dict[str, int] = {}
_lock_revocados = threading.Lock()


def revocar_token(token: Optional[str]) -> None:
    carga = leer_token_sesion(token)
    if not carga:
        return
    with _lock_revocados:
        ahora = int(time.time())
        for jti in [j for j, exp in _revocados.items() if exp <= ahora]:
            del _revocados[jti]
        _revocados[carga["j"]] = carga["exp"]


def token_revocado(jti: str) -> bool:
    with _lock_revocados:
        return jti in _revocados


# ==========================================================
# LÍMITE DE INTENTOS (login y código de recuperación)
# ==========================================================
class LimitadorIntentos:
    """Bloquea una clave (p. ej. un correo) tras `maximo` fallos dentro de `ventana_seg` segundos."""

    def __init__(self, maximo: int = 5, ventana_seg: int = 900):
        self.maximo = maximo
        self.ventana = ventana_seg
        self._fallos: Dict[str, List[float]] = {}
        self._lock = threading.Lock()

    def _vigentes(self, clave: str, ahora: float) -> List[float]:
        lista = [t for t in self._fallos.get(clave, []) if ahora - t < self.ventana]
        if lista:
            self._fallos[clave] = lista
        else:
            self._fallos.pop(clave, None)
        return lista

    def segundos_bloqueo(self, clave: str, ahora: Optional[float] = None) -> int:
        """0 si puede intentar; si no, cuántos segundos faltan para el desbloqueo."""
        ahora = time.time() if ahora is None else ahora
        with self._lock:
            lista = self._vigentes(clave, ahora)
            if len(lista) < self.maximo:
                return 0
            return max(1, int(self.ventana - (ahora - lista[0])))

    def registrar_fallo(self, clave: str, ahora: Optional[float] = None) -> None:
        ahora = time.time() if ahora is None else ahora
        with self._lock:
            self._vigentes(clave, ahora)
            self._fallos.setdefault(clave, []).append(ahora)

    def limpiar(self, clave: str) -> None:
        with self._lock:
            self._fallos.pop(clave, None)


# ==========================================================
# RUTAS PÚBLICAS
# ==========================================================
RUTAS_PUBLICAS_EXACTAS = {
    ("GET", "/"),
    ("GET", "/favicon.ico"),
    ("GET", "/usuarios/sesion"),
    ("POST", "/usuarios/login"),
    ("POST", "/usuarios/logout"),
    ("POST", "/usuarios/registro"),
    ("POST", "/usuarios/recuperar-password/solicitar"),
    ("POST", "/usuarios/recuperar-password/confirmar"),
}
RUTAS_DOCUMENTACION = {"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"}


def es_ruta_publica(metodo: str, ruta: str, documentacion_activa: bool = False) -> bool:
    """
    Rutas que no requieren sesión: la página de login y los archivos de la interfaz (/app/...),
    más el login, registro, cierre de sesión y recuperación de contraseña.
    Todo lo demás (datos, archivos subidos en /archivos, reportes) requiere sesión.
    """
    metodo = metodo.upper()
    if metodo == "HEAD":
        metodo = "GET"
    if ruta.startswith("/app/") and metodo == "GET":
        return True
    if (metodo, ruta) in RUTAS_PUBLICAS_EXACTAS:
        return True
    if documentacion_activa and ruta in RUTAS_DOCUMENTACION:
        return True
    return False


# ==========================================================
# MIDDLEWARE ASGI
# ==========================================================
CABECERAS_SEGURIDAD = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"same-origin"),
]


def leer_cookie(headers: List[Tuple[bytes, bytes]], nombre: str = NOMBRE_COOKIE) -> Optional[str]:
    for clave, valor in headers:
        if clave.lower() == b"cookie":
            galleta = SimpleCookie()
            try:
                galleta.load(valor.decode("latin-1"))
            except Exception:
                continue
            if nombre in galleta:
                return galleta[nombre].value
    return None


class MiddlewareSesion:
    """
    Middleware ASGI puro (sin dependencias de FastAPI) que:
    - valida la cookie de sesión en cada petición HTTP,
    - rechaza con 401 las rutas protegidas sin sesión válida (o redirige al login si es una
      página/archivo abierto directamente en el navegador),
    - deja el id del usuario en `usuario_sesion_actual` y en request.state.id_usuario,
    - agrega cabeceras de seguridad a todas las respuestas.

    `obtener_usuario(id)` debe devolver (rol, password_hash) o None. Es síncrona (consulta a la
    base de datos) y se ejecuta en un hilo aparte para no bloquear al servidor.
    """

    def __init__(
        self,
        app,
        obtener_usuario: Callable[[int], Optional[Tuple[str, str]]],
        documentacion_activa: bool = False,
    ):
        self.app = app
        self.obtener_usuario = obtener_usuario
        self.documentacion_activa = documentacion_activa

    async def _usuario_de_peticion(self, scope) -> Optional[int]:
        carga = leer_token_sesion(leer_cookie(scope.get("headers") or []))
        if not carga:
            return None
        datos = await anyio.to_thread.run_sync(self.obtener_usuario, carga["u"])
        if not datos:
            return None
        rol, password_hash = datos
        if rol not in ROLES_CON_ACCESO:
            return None
        if not hmac.compare_digest(huella_password(password_hash), carga["h"]):
            return None
        return carga["u"]

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        id_usuario = await self._usuario_de_peticion(scope)

        async def enviar_con_cabeceras(mensaje):
            if mensaje["type"] == "http.response.start":
                existentes = {k.lower() for k, _ in mensaje.get("headers", [])}
                mensaje.setdefault("headers", [])
                mensaje["headers"] = list(mensaje["headers"]) + [
                    (k, v) for k, v in CABECERAS_SEGURIDAD if k not in existentes
                ]
            await send(mensaje)

        if id_usuario is None and not es_ruta_publica(scope["method"], scope["path"], self.documentacion_activa):
            await self._rechazar(scope, enviar_con_cabeceras)
            return

        ficha = usuario_sesion_actual.set(id_usuario)
        scope.setdefault("state", {})["id_usuario"] = id_usuario
        try:
            await self.app(scope, receive, enviar_con_cabeceras)
        finally:
            usuario_sesion_actual.reset(ficha)

    @staticmethod
    async def _rechazar(scope, send):
        acepta = b""
        for clave, valor in scope.get("headers") or []:
            if clave.lower() == b"accept":
                acepta = valor
        # Un documento o archivo abierto directamente en una pestaña: llevar al login.
        if scope["method"] == "GET" and b"text/html" in acepta:
            await send({"type": "http.response.start", "status": 303,
                        "headers": [(b"location", b"/app/login.html"), (b"content-length", b"0")]})
            await send({"type": "http.response.body", "body": b""})
            return
        cuerpo = json.dumps(
            {"detail": "Tu sesión no es válida o ya venció. Inicia sesión de nuevo.", "codigo": "SESION_REQUERIDA"},
            ensure_ascii=False,
        ).encode("utf-8")
        await send({"type": "http.response.start", "status": 401,
                    "headers": [(b"content-type", b"application/json; charset=utf-8"),
                                (b"content-length", str(len(cuerpo)).encode())]})
        await send({"type": "http.response.body", "body": cuerpo})


# ==========================================================
# CACHÉ BREVE DE USUARIOS (evita una consulta por cada petición simultánea)
# ==========================================================
class CacheUsuarios:
    """
    Guarda (rol, password_hash) unos segundos. Las acciones que cambian rol, contraseña o
    eliminan usuarios llaman a `olvidar(id)` para que el cambio aplique de inmediato.
    """

    def __init__(self, consultar: Callable[[int], Optional[Tuple[str, str]]], segundos: float = 5.0):
        self.consultar = consultar
        self.segundos = segundos
        self._datos: Dict[int, Tuple[float, Optional[Tuple[str, str]]]] = {}
        self._lock = threading.Lock()

    def __call__(self, id_usuario: int) -> Optional[Tuple[str, str]]:
        ahora = time.monotonic()
        with self._lock:
            guardado = self._datos.get(id_usuario)
            if guardado and ahora - guardado[0] < self.segundos:
                return guardado[1]
        valor = self.consultar(id_usuario)
        with self._lock:
            self._datos[id_usuario] = (ahora, valor)
        return valor

    def olvidar(self, id_usuario: Optional[int] = None) -> None:
        with self._lock:
            if id_usuario is None:
                self._datos.clear()
            else:
                self._datos.pop(id_usuario, None)
