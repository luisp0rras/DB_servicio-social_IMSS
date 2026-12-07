"""
Pruebas del módulo de sesiones (app/seguridad.py).

Ejecutar desde la carpeta raíz del proyecto, con el entorno virtual activo:

    python -m unittest discover -s tests -v

No necesitan PostgreSQL ni que el servidor esté encendido.
"""
import importlib.util
import json
import os
import pathlib
import sys
import time
import unittest

import anyio

# Carga app/seguridad.py directamente (sin importar app/__init__ ni la base de datos).
RUTA = pathlib.Path(__file__).resolve().parents[1] / "app" / "seguridad.py"
os.environ["SIGEM_SECRET_KEY"] = "clave-de-prueba-" + "x" * 40
os.environ.pop("SESION_HORAS", None)
spec = importlib.util.spec_from_file_location("seguridad_sigem", RUTA)
seguridad = importlib.util.module_from_spec(spec)
sys.modules["seguridad_sigem"] = seguridad
spec.loader.exec_module(seguridad)

HASH_A = "$2b$12$hashdelusuario"


class PruebasToken(unittest.TestCase):
    def test_token_valido(self):
        token, vigencia = seguridad.crear_token_sesion(7, HASH_A)
        carga = seguridad.leer_token_sesion(token)
        self.assertEqual(carga["u"], 7)
        self.assertEqual(vigencia, 12 * 3600)

    def test_firma_alterada(self):
        token, _ = seguridad.crear_token_sesion(7, HASH_A)
        contenido, firma = token.split(".")
        falso = json.dumps({"u": 1, "exp": int(time.time()) + 999, "h": "x", "j": "y"}).encode()
        contenido_falso = seguridad._b64(falso)
        self.assertIsNone(seguridad.leer_token_sesion(f"{contenido_falso}.{firma}"))
        self.assertIsNone(seguridad.leer_token_sesion(token[:-2] + ("AA" if token[-2:] != "AA" else "BB")))

    def test_basura(self):
        for t in [None, "", "abc", "a.b.c", "x" * 600, "...."]:
            self.assertIsNone(seguridad.leer_token_sesion(t))

    def test_vencido(self):
        token, vigencia = seguridad.crear_token_sesion(7, HASH_A, ahora=time.time() - 13 * 3600)
        self.assertIsNone(seguridad.leer_token_sesion(token))

    def test_revocado(self):
        token, _ = seguridad.crear_token_sesion(7, HASH_A)
        seguridad.revocar_token(token)
        self.assertIsNone(seguridad.leer_token_sesion(token))
        otro, _ = seguridad.crear_token_sesion(7, HASH_A)
        self.assertIsNotNone(seguridad.leer_token_sesion(otro), "revocar uno no afecta a los demás")

    def test_huella_cambia_con_password(self):
        self.assertNotEqual(seguridad.huella_password(HASH_A), seguridad.huella_password("$2b$12$otro"))

    def test_duracion_configurable_y_acotada(self):
        os.environ["SESION_HORAS"] = "500"
        self.assertEqual(seguridad.duracion_sesion_segundos(), 72 * 3600)
        os.environ["SESION_HORAS"] = "abc"
        self.assertEqual(seguridad.duracion_sesion_segundos(), 12 * 3600)
        os.environ.pop("SESION_HORAS")


class PruebasLimitador(unittest.TestCase):
    def test_bloquea_tras_maximo(self):
        lim = seguridad.LimitadorIntentos(maximo=3, ventana_seg=60)
        t = 1000.0
        for _ in range(3):
            self.assertEqual(lim.segundos_bloqueo("k", t), 0)
            lim.registrar_fallo("k", t)
        self.assertGreater(lim.segundos_bloqueo("k", t + 1), 0)
        self.assertEqual(lim.segundos_bloqueo("otra", t + 1), 0)
        self.assertEqual(lim.segundos_bloqueo("k", t + 61), 0, "se libera al pasar la ventana")

    def test_limpiar(self):
        lim = seguridad.LimitadorIntentos(maximo=1, ventana_seg=60)
        lim.registrar_fallo("k")
        self.assertGreater(lim.segundos_bloqueo("k"), 0)
        lim.limpiar("k")
        self.assertEqual(lim.segundos_bloqueo("k"), 0)


class PruebasRutasPublicas(unittest.TestCase):
    def test_publicas(self):
        for m, r in [("GET", "/"), ("GET", "/app/login.html"), ("GET", "/app/css/styles.css"),
                     ("HEAD", "/app/dashboard.html"), ("POST", "/usuarios/login"), ("POST", "/usuarios/registro"),
                     ("POST", "/usuarios/logout"), ("GET", "/usuarios/sesion"), ("POST", "/usuarios/recuperar-password/solicitar"),
                     ("POST", "/usuarios/recuperar-password/confirmar")]:
            self.assertTrue(seguridad.es_ruta_publica(m, r), (m, r))

    def test_protegidas(self):
        for m, r in [("GET", "/equipos/"), ("GET", "/usuarios/"), ("GET", "/usuarios/yo"), ("DELETE", "/equipos/1"),
                     ("GET", "/archivos/manual.pdf"), ("GET", "/health-db"), ("POST", "/app/x"),
                     ("GET", "/docs"), ("GET", "/openapi.json"), ("GET", "/exportar/equipos-excel"),
                     ("GET", "/usuarios/login"), ("GET", "/appx/login.html")]:
            self.assertFalse(seguridad.es_ruta_publica(m, r), (m, r))

    def test_docs_solo_en_desarrollo(self):
        self.assertTrue(seguridad.es_ruta_publica("GET", "/docs", documentacion_activa=True))


class PruebasMiddleware(unittest.TestCase):
    """Simula peticiones ASGI reales contra el middleware, sin FastAPI."""

    def setUp(self):
        self.usuarios = {1: ("ADMIN", HASH_A), 2: ("EMPLEADO", "$2b$h2"), 3: ("INACTIVO", "$2b$h3")}
        self.visto = {}

        async def app(scope, receive, send):
            self.visto["id_ctx"] = seguridad.usuario_sesion_actual.get()
            self.visto["id_state"] = scope["state"]["id_usuario"]
            # El valor también debe llegar a código síncrono en un hilo (así ejecuta FastAPI los endpoints def)
            self.visto["id_hilo"] = await anyio.to_thread.run_sync(seguridad.usuario_sesion_actual.get)
            await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
            await send({"type": "http.response.body", "body": b"ok"})

        self.mw = seguridad.MiddlewareSesion(app, obtener_usuario=lambda i: self.usuarios.get(i))

    def pedir(self, metodo, ruta, token=None, accept=b"application/json"):
        headers = [(b"accept", accept)]
        if token:
            headers.append((b"cookie", f"otra=1; {seguridad.NOMBRE_COOKIE}={token}".encode()))
        enviados = []

        async def receive():
            return {"type": "http.request", "body": b""}

        async def send(m):
            enviados.append(m)

        self.visto.clear()
        anyio.run(self.mw, {"type": "http", "method": metodo, "path": ruta, "headers": headers}, receive, send)
        inicio = enviados[0]
        cuerpo = b"".join(m.get("body", b"") for m in enviados[1:])
        return inicio["status"], dict(inicio["headers"]), cuerpo

    def token(self, id_usuario):
        return seguridad.crear_token_sesion(id_usuario, self.usuarios[id_usuario][1])[0]

    def test_sin_sesion_api_401(self):
        status, headers, cuerpo = self.pedir("GET", "/equipos/")
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(cuerpo)["codigo"], "SESION_REQUERIDA")
        self.assertEqual(self.visto, {}, "el endpoint no debe ejecutarse")

    def test_sin_sesion_archivo_en_pestana_redirige(self):
        status, headers, _ = self.pedir("GET", "/archivos/manual.pdf", accept=b"text/html,*/*")
        self.assertEqual(status, 303)
        self.assertEqual(headers[b"location"], b"/app/login.html")

    def test_publica_sin_sesion(self):
        status, headers, _ = self.pedir("GET", "/app/login.html")
        self.assertEqual(status, 200)
        self.assertIsNone(self.visto["id_ctx"])

    def test_con_sesion_pasa_id(self):
        status, _, _ = self.pedir("DELETE", "/equipos/5", token=self.token(2))
        self.assertEqual(status, 200)
        self.assertEqual(self.visto, {"id_ctx": 2, "id_state": 2, "id_hilo": 2})

    def test_inactivo_rechazado(self):
        self.assertEqual(self.pedir("GET", "/equipos/", token=self.token(3))[0], 401)

    def test_usuario_borrado_rechazado(self):
        t = self.token(2)
        del self.usuarios[2]
        self.assertEqual(self.pedir("GET", "/equipos/", token=t)[0], 401)

    def test_password_cambiada_invalida_sesion(self):
        t = self.token(1)
        self.usuarios[1] = ("ADMIN", "$2b$12$nueva")
        self.assertEqual(self.pedir("GET", "/equipos/", token=t)[0], 401)

    def test_cabeceras_de_seguridad(self):
        _, headers, _ = self.pedir("GET", "/app/login.html")
        self.assertEqual(headers[b"x-content-type-options"], b"nosniff")
        self.assertEqual(headers[b"x-frame-options"], b"DENY")
        _, headers, _ = self.pedir("GET", "/equipos/")
        self.assertIn(b"x-content-type-options", headers, "también en respuestas 401")

    def test_contexto_se_limpia(self):
        self.pedir("GET", "/equipos/", token=self.token(1))
        self.assertIsNone(seguridad.usuario_sesion_actual.get())


class PruebasCache(unittest.TestCase):
    def test_cache_y_olvidar(self):
        llamadas = []
        cache = seguridad.CacheUsuarios(lambda i: llamadas.append(i) or ("ADMIN", "h"), segundos=60)
        cache(1); cache(1)
        self.assertEqual(llamadas, [1])
        cache.olvidar(1); cache(1)
        self.assertEqual(llamadas, [1, 1])


if __name__ == "__main__":
    unittest.main()
