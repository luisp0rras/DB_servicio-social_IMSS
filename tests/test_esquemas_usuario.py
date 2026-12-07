"""
Pruebas de las reglas de captura de usuarios (app/schemas.py).

    python -m unittest discover -s tests -v
"""
import importlib.util
import pathlib
import sys
import unittest

from pydantic import ValidationError

try:
    import email_validator  # noqa: F401  (lo requiere EmailStr; viene en requirements.txt)
    HAY_EMAIL_VALIDATOR = True
except ImportError:
    HAY_EMAIL_VALIDATOR = False

if HAY_EMAIL_VALIDATOR:
    RUTA = pathlib.Path(__file__).resolve().parents[1] / "app" / "schemas.py"
    spec = importlib.util.spec_from_file_location("schemas_sigem", RUTA)
    schemas = importlib.util.module_from_spec(spec)
    sys.modules["schemas_sigem"] = schemas
    spec.loader.exec_module(schemas)

BASE = dict(primernombre="Luis", primerapellido="Porras", correo="luis@imss.gob.mx", password="segura123")


@unittest.skipUnless(HAY_EMAIL_VALIDATOR, "Instala requirements.txt (falta email-validator)")
class PruebasRegistro(unittest.TestCase):
    def test_valido(self):
        u = schemas.UsuarioRegistro(**{**BASE, "segundonombre": "  José  María ", "segundoapellido": "De la Cruz",
                                       "username": "luis_biomedica"})
        self.assertEqual(u.segundonombre, "José María")

    def test_acentos_y_enie(self):
        schemas.UsuarioRegistro(**{**BASE, "primernombre": "Íñigo", "primerapellido": "Núñez-Ávila"})

    def test_rechaza_html_en_nombre(self):
        for malo in ['<img src=x onerror=alert(1)>', "Luis<script>", 'Ana"', "Juan'", "Pe(dro)", "123"]:
            with self.assertRaises(ValidationError, msg=malo):
                schemas.UsuarioRegistro(**{**BASE, "primernombre": malo})

    def test_opcionales_vacios_a_none(self):
        u = schemas.UsuarioRegistro(**{**BASE, "segundonombre": "", "username": "   "})
        self.assertIsNone(u.segundonombre)
        self.assertIsNone(u.username)

    def test_username(self):
        for malo in ["ab", "luis biomedica", "luis<b>", "ñandú"]:
            with self.assertRaises(ValidationError, msg=malo):
                schemas.UsuarioRegistro(**{**BASE, "username": malo})

    def test_password_minima(self):
        with self.assertRaises(ValidationError):
            schemas.UsuarioRegistro(**{**BASE, "password": "1234"})

    def test_longitud_nombre(self):
        with self.assertRaises(ValidationError):
            schemas.UsuarioRegistro(**{**BASE, "primernombre": "A" * 21})


@unittest.skipUnless(HAY_EMAIL_VALIDATOR, "Instala requirements.txt (falta email-validator)")
class PruebasPerfil(unittest.TestCase):
    def test_foto_valida_y_limpia_cache(self):
        p = schemas.UsuarioActualizarPerfil(foto_perfil="/archivos/perfiles/avatar_usuario_3.png?t=123")
        self.assertEqual(p.foto_perfil, "/archivos/perfiles/avatar_usuario_3.png")

    def test_foto_rechaza_rutas_externas(self):
        for mala in ['javascript:alert(1)', 'https://otro.com/a.png', '/archivos/perfiles/x.png" onerror="a',
                     '/archivos/../app/login.html']:
            with self.assertRaises(ValidationError, msg=mala):
                schemas.UsuarioActualizarPerfil(foto_perfil=mala)

    def test_foto_vacia_permitida(self):
        self.assertIsNone(schemas.UsuarioActualizarPerfil(foto_perfil=None).foto_perfil)

    def test_cambio_password(self):
        with self.assertRaises(ValidationError):
            schemas.UsuarioCambiarPassword(password_actual="x", password_nueva="corta")
        schemas.UsuarioCambiarPassword(password_actual="x", password_nueva="suficiente")


if __name__ == "__main__":
    unittest.main()
