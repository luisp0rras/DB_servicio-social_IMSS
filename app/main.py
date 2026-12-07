import os
import io
import csv
import json
import hashlib
import secrets
import smtplib
import asyncio
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from typing import List, Optional
import bcrypt
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from dotenv import load_dotenv
from fastapi import FastAPI, Depends, HTTPException, status, Query, UploadFile, File, Form, Request, Response
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from sqlalchemy.orm import Session
from sqlalchemy import text, or_, cast, String
from sqlalchemy.exc import IntegrityError
from .database import get_db, SessionLocal, engine
from . import models, schemas, seguridad

# Cargar variables de entorno desde el archivo .env (credenciales DB y SMTP)
load_dotenv()

# Verifica y crea tablas nuevas si aún no existen en PostgreSQL.
models.Base.metadata.create_all(bind=engine)

def asegurar_restriccion_rol_usuarios() -> None:
    """
    Migración segura e idempotente al arranque: si la base de datos en PostgreSQL
    fue creada con una versión anterior donde usuarios.rol solo permitía ADMIN y EMPLEADO,
    actualiza automáticamente la restricción CHECK para admitir también INACTIVO.
    """
    sql_migracion_rol = text("""
        DO $$
        DECLARE
            r RECORD;
        BEGIN
            FOR r IN (
                SELECT c.conname
                FROM pg_constraint c
                JOIN pg_class t ON c.conrelid = t.oid
                JOIN pg_namespace n ON n.oid = t.relnamespace
                WHERE t.relname = 'usuarios'
                  AND n.nspname = current_schema()
                  AND c.contype = 'c'
                  AND pg_get_constraintdef(c.oid) ILIKE '%rol%'
                  AND pg_get_constraintdef(c.oid) NOT ILIKE '%INACTIVO%'
            ) LOOP
                EXECUTE format('ALTER TABLE usuarios DROP CONSTRAINT %I', r.conname);
            END LOOP;

            IF NOT EXISTS (
                SELECT 1
                FROM pg_constraint c
                JOIN pg_class t ON c.conrelid = t.oid
                JOIN pg_namespace n ON n.oid = t.relnamespace
                WHERE t.relname = 'usuarios'
                  AND n.nspname = current_schema()
                  AND c.contype = 'c'
                  AND pg_get_constraintdef(c.oid) ILIKE '%rol%'
                  AND pg_get_constraintdef(c.oid) ILIKE '%INACTIVO%'
            ) THEN
                ALTER TABLE usuarios
                ADD CONSTRAINT chk_usuarios_rol
                CHECK (rol IN ('ADMIN', 'EMPLEADO', 'INACTIVO'));
            END IF;
        END $$;
    """)
    try:
        with engine.begin() as conn:
            conn.execute(sql_migracion_rol)
    except Exception as e:
        print(f"[Migración SIGEM] Aviso al verificar restricción de usuarios.rol: {e}")

asegurar_restriccion_rol_usuarios()

def asegurar_indices_rendimiento() -> None:
    """
    Crea (si faltan) índices para las columnas que más se consultan al filtrar documentos,
    mantenimientos, inventarios y transferencias. Es idempotente: si ya existen no hace nada,
    y si una tabla aún no existe solo muestra un aviso.
    """
    sentencias = [
        "CREATE INDEX IF NOT EXISTS idx_mant_proveedor ON mantenimientos(id_proveedor)",
        "CREATE INDEX IF NOT EXISTS idx_doc_equipo ON documentos(id_equipo)",
        "CREATE INDEX IF NOT EXISTS idx_doc_mantenimiento ON documentos(id_mantenimiento)",
        "CREATE INDEX IF NOT EXISTS idx_doc_inventario ON documentos(id_inventario)",
        "CREATE INDEX IF NOT EXISTS idx_inv_equipo_equipo ON inventario_equipo(id_equipo)",
        "CREATE INDEX IF NOT EXISTS idx_inv_usuario_usuario ON inventario_usuario(id_usuario)",
        "CREATE INDEX IF NOT EXISTS idx_transf_usuario ON transferencias_equipo(id_usuario)",
    ]
    for sentencia in sentencias:
        try:
            with engine.begin() as conn:
                conn.execute(text(sentencia))
        except Exception as e:
            print(f"[Migración SIGEM] Aviso al crear índice ({sentencia}): {e}")

asegurar_indices_rendimiento()

# ==========================================================
# CONFIGURACIÓN DE CARPETAS Y DIRECTORIOS ESTÁTICOS
# ==========================================================
CARPETA_DOCUMENTOS = "archivos_subidos"
os.makedirs(os.path.join(CARPETA_DOCUMENTOS, "perfiles"), exist_ok=True)
os.makedirs("frontend", exist_ok=True)

# Archivo local de control de huellas SHA-256 para impedir la subida duplicada de un mismo CSV
ARCHIVO_CONTROL_CSV = os.path.join(CARPETA_DOCUMENTOS, ".csv_importados.json")

def leer_hashes_csv_importados() -> dict:
    """Lee el registro persistente de archivos CSV ya importados (clave: hash SHA-256)."""
    if os.path.exists(ARCHIVO_CONTROL_CSV):
        try:
            with open(ARCHIVO_CONTROL_CSV, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    return {}

def guardar_hash_csv_importado(
    hash_csv: str,
    id_inventario: Optional[int],
    nombre_archivo: str,
    id_hospital: Optional[int] = None
) -> None:
    """Registra la huella digital SHA-256 de un CSV importado exitosamente (desde inventario o catálogo directo)."""
    registros = leer_hashes_csv_importados()
    registros[hash_csv] = {
        "id_inventario": id_inventario,
        "id_hospital": id_hospital,
        "archivo": nombre_archivo,
        "fecha": datetime.now().isoformat(timespec="seconds")
    }
    try:
        with open(ARCHIVO_CONTROL_CSV, "w", encoding="utf-8") as f:
            json.dump(registros, f, indent=2, ensure_ascii=False)
    except Exception:
        pass

def eliminar_hashes_csv_de_inventario(id_inventario: int) -> None:
    """Libera las huellas SHA-256 asociadas a un inventario si este es cancelado/eliminado."""
    registros = leer_hashes_csv_importados()
    nuevos_registros = {
        h: meta for h, meta in registros.items()
        if meta.get("id_inventario") != id_inventario
    }
    if len(nuevos_registros) != len(registros):
        try:
            with open(ARCHIVO_CONTROL_CSV, "w", encoding="utf-8") as f:
                json.dump(nuevos_registros, f, indent=2, ensure_ascii=False)
        except Exception:
            pass

# ==========================================================
# TAREA EN SEGUNDO PLANO (CORREO ÚNICO: 7 DÍAS ANTES Y AL VENCER)
# ==========================================================
async def tarea_vigilante_alertas():
    """
    Corrutina que se ejecuta en segundo plano mientras el servidor FastAPI esté encendido.
    Verifica cada hora si existen garantías o mantenimientos en ventana preventiva de <= 7 días
    (sin enviar aún su correo de 7 días) o recién vencidos (fecha < hoy, sin enviar aún su correo
    de vencimiento), enviando un único correo consolidado por hito y marcando las banderas.
    """
    await asyncio.sleep(5)
    while True:
        try:
            db = SessionLocal()
            try:
                exito, detalle = procesar_envio_correo_alertas_hitos(db)
                if exito:
                    print(f"[Auto-Alertas SIGEM] {detalle}")
            finally:
                db.close()
        except Exception as e:
            print(f"[Auto-Alertas SIGEM] Aviso en monitoreo automático: {e}")
        await asyncio.sleep(3600)

@asynccontextmanager
async def lifespan(app: FastAPI):
    """Administra el ciclo de vida de FastAPI iniciando y cerrando el vigilante de alertas."""
    tarea_bg = asyncio.create_task(tarea_vigilante_alertas())
    yield
    tarea_bg.cancel()

# La documentación interactiva (/docs) solo se publica con SIGEM_MODO=desarrollo en el .env.
# En producción queda oculta para no mostrar el mapa completo de la API a toda la red.
DOCUMENTACION_API_ACTIVA = (os.getenv("SIGEM_MODO") or "").strip().lower() == "desarrollo"

app = FastAPI(
    title="API - SIGEM (Sistema Integral de Gestión de Equipo Médico)",
    description="Backend para el control de inventarios, mantenimientos, transferencias, usuarios y equipos médicos hospitalarios.",
    version="1.5.0",
    lifespan=lifespan,
    docs_url="/docs" if DOCUMENTACION_API_ACTIVA else None,
    redoc_url="/redoc" if DOCUMENTACION_API_ACTIVA else None,
    openapi_url="/openapi.json" if DOCUMENTACION_API_ACTIVA else None,
)

app.mount("/app", StaticFiles(directory="frontend"), name="frontend")
app.mount("/archivos", StaticFiles(directory=CARPETA_DOCUMENTOS), name="archivos")

# ==========================================================
# SESIONES: TODA PETICIÓN PASA POR EL MIDDLEWARE DE app/seguridad.py
# ==========================================================
def consultar_usuario_para_sesion(id_usuario: int):
    """Devuelve (rol, password_hash) del usuario o None. La usa el middleware en cada petición."""
    db = SessionLocal()
    try:
        fila = db.query(models.Usuario.rol, models.Usuario.password_hash).filter(
            models.Usuario.id_usuario == id_usuario
        ).first()
        return (fila[0], fila[1]) if fila else None
    finally:
        db.close()

# Caché de 5 s para no consultar la BD varias veces cuando el panel hace peticiones simultáneas.
cache_usuarios_sesion = seguridad.CacheUsuarios(consultar_usuario_para_sesion, segundos=5.0)
app.add_middleware(
    seguridad.MiddlewareSesion,
    obtener_usuario=cache_usuarios_sesion,
    documentacion_activa=DOCUMENTACION_API_ACTIVA,
)

# Límites de intentos (en memoria): 5 fallos de login en 15 min por equipo+correo,
# y 3 solicitudes de código de recuperación por correo cada 15 min.
limitador_login = seguridad.LimitadorIntentos(maximo=5, ventana_seg=900)
limitador_codigos = seguridad.LimitadorIntentos(maximo=3, ventana_seg=900)

@app.get("/", include_in_schema=False)
def pagina_principal():
    """Redirige automáticamente la raíz del servidor hacia la pantalla de Login."""
    return RedirectResponse(url="/app/login.html")

# ==========================================================
# FUNCIONES AUXILIARES DE SEGURIDAD Y VALIDACIÓN
# ==========================================================
def encriptar_password(password_plana: str) -> str:
    """Genera un hash seguro con bcrypt para no guardar contraseñas en texto plano."""
    sal = bcrypt.gensalt()
    encriptada = bcrypt.hashpw(password_plana.encode("utf-8"), sal)
    return encriptada.decode("utf-8")

def verificar_password(password_plana: str, password_guardada: str) -> bool:
    """Compara la contraseña ingresada contra el hash guardado (soporta texto plano legado)."""
    try:
        if password_guardada.startswith("$2b$"):
            return bcrypt.checkpw(password_plana.encode("utf-8"), password_guardada.encode("utf-8"))
        return password_plana == password_guardada
    except Exception:
        return False

def obtener_usuario_sesion(db: Session) -> models.Usuario:
    """
    Devuelve el usuario dueño de la sesión actual (lo identifica el middleware de seguridad
    a partir de la cookie firmada). Lanza 401 si no hay sesión válida.
    """
    id_sesion = seguridad.usuario_sesion_actual.get()
    usuario = None
    if id_sesion is not None:
        usuario = db.query(models.Usuario).filter(models.Usuario.id_usuario == id_sesion).first()
    if not usuario or usuario.rol not in seguridad.ROLES_CON_ACCESO:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Inicia sesión para continuar.")
    return usuario

def verificar_es_admin(db: Session, id_admin: Optional[int] = None) -> models.Usuario:
    """
    Verifica que quien hace la petición sea un ADMIN con sesión válida.

    Antes se confiaba en el número `id_admin` que mandaba el navegador. Ahora la identidad sale
    de la sesión firmada; `id_admin` se conserva por compatibilidad con el frontend y, si viene,
    debe coincidir con el usuario de la sesión (si no, se rechaza: alguien intentó suplantar).
    """
    admin = obtener_usuario_sesion(db)
    if admin.rol != "ADMIN":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acción restringida: Solo un Administrador puede realizar esta operación."
        )
    if id_admin is not None and int(id_admin) != admin.id_usuario:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="La petición no corresponde al usuario de la sesión actual."
        )
    return admin

def verificar_mismo_usuario(db: Session, id_usuario: int) -> models.Usuario:
    """Permite la acción solo si el usuario de la sesión es el mismo dueño de la cuenta."""
    usuario = obtener_usuario_sesion(db)
    if usuario.id_usuario != id_usuario:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Solo puedes modificar tu propia cuenta.")
    return usuario

# Tipos de archivo aceptados. Se excluyen HTML, SVG, JS y similares porque el navegador
# podría ejecutarlos al abrirlos desde /archivos.
EXTENSIONES_IMAGEN = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
EXTENSIONES_DOCUMENTO = EXTENSIONES_IMAGEN | {".pdf", ".tif", ".tiff", ".doc", ".docx", ".xls", ".xlsx", ".odt", ".ods", ".txt", ".csv"}

def tamano_maximo_archivo() -> int:
    """MAX_ARCHIVO_MB en .env (25 MB por defecto)."""
    try:
        return max(1, int(os.getenv("MAX_ARCHIVO_MB", "25"))) * 1024 * 1024
    except ValueError:
        return 25 * 1024 * 1024

def validar_extension_archivo(nombre: Optional[str], permitidas: set) -> str:
    """Devuelve la extensión en minúsculas o lanza 400 si el tipo no está permitido."""
    extension = os.path.splitext(nombre or "")[1].lower()
    if extension not in permitidas:
        lista = ", ".join(sorted(permitidas))
        raise HTTPException(
            status_code=400,
            detail=f"Tipo de archivo no permitido ({extension or 'sin extensión'}). Formatos aceptados: {lista}."
        )
    return extension

def guardar_archivo_con_limite(archivo: UploadFile, ruta_destino: str) -> None:
    """Guarda el archivo por partes y lo descarta si supera el tamaño máximo."""
    limite = tamano_maximo_archivo()
    escrito = 0
    with open(ruta_destino, "wb") as buffer:
        while True:
            bloque = archivo.file.read(1024 * 1024)
            if not bloque:
                break
            escrito += len(bloque)
            if escrito > limite:
                buffer.close()
                eliminar_archivo_fisico_seguro(ruta_destino)
                raise HTTPException(
                    status_code=413,
                    detail=f"El archivo supera el tamaño máximo permitido ({limite // (1024 * 1024)} MB)."
                )
            buffer.write(bloque)

def buscar_equipo_duplicado(
    db: Session,
    sn: Optional[str],
    nni: Optional[str],
    excluir_id_equipo: Optional[int] = None
):
    """
    Verifica si ya existe un equipo con el mismo SN o NNI en la base de datos,
    comparando únicamente los valores que no estén vacíos (evita falsos positivos con NULL).
    """
    condiciones = []
    if sn and sn.strip():
        condiciones.append(models.Equipo.sn == sn.strip())
    if nni and nni.strip():
        condiciones.append(models.Equipo.nni == nni.strip())
    if not condiciones:
        return None
    consulta = db.query(models.Equipo).filter(or_(*condiciones))
    if excluir_id_equipo is not None:
        consulta = consulta.filter(models.Equipo.id_equipo != excluir_id_equipo)
    return consulta.first()

def eliminar_archivo_fisico_seguro(ruta_archivo: Optional[str]) -> None:
    """Borra un archivo físico del disco sin lanzar error si ya no existe."""
    if ruta_archivo and os.path.exists(ruta_archivo):
        try:
            os.remove(ruta_archivo)
        except OSError:
            pass

def normalizar_codigo_opcional(valor: Optional[str]) -> Optional[str]:
    """
    Convierte cadenas vacías, espacios en blanco o leyendas de ausencia ('Sin NNI',
    'Sin número de serie', 'S/N', 'N/A', 'null', etc.) en None (NULL en SQL),
    evitando falsos choques con las restricciones UNIQUE de sn y nni en PostgreSQL.
    """
    if valor is None:
        return None
    limpio = str(valor).strip()
    if not limpio or limpio.lower() in {
        "null", "none", "n/a", "s/d", "s/n", "-", "sin nni", "sin sn",
        "sin serie", "sin numero de serie", "sin número de serie",
        "sin informacion", "sin información"
    }:
        return None
    return limpio

def normalizar_texto_opcional(valor: Optional[str]) -> Optional[str]:
    """
    Normaliza campos de texto provenientes de CSV o formularios (área, subárea,
    marca, modelo, observaciones) convirtiendo celdas vacías o leyendas genéricas
    en None (NULL en PostgreSQL) para que SIGEM muestre la leyenda estandarizada.
    """
    if valor is None:
        return None
    limpio = str(valor).strip()
    if not limpio or limpio.lower() in {
        "null", "none", "n/a", "s/d", "-",
        "sin informacion", "sin información",
        "sin marca", "sin modelo", "sin marca/modelo", "sin marca / modelo",
        "sin observaciones"
    }:
        return None
    return limpio

def parsear_anio_adquisicion(valor: Optional[str]) -> Optional[int]:
    """
    Convierte el año de adquisición de un CSV/formulario en un entero válido (1950–2100).
    Tolera valores vacíos, 'null', 'S/D' o decimales exportados por Excel como '2024.0'.
    """
    if valor is None:
        return None
    limpio = str(valor).strip()
    if not limpio or limpio.lower() in {"null", "none", "n/a", "s/d", "sin informacion", "sin información", "-"}:
        return None
    try:
        anio = int(float(limpio))
        if 1950 <= anio <= 2100:
            return anio
    except (ValueError, TypeError):
        pass
    return None

def parsear_estatus_funcional(valor: Optional[str]) -> Optional[bool]:
    """
    Interpreta el estatus funcional de un equipo desde CSV o filtro:
    - Vacío, 'null', 'sin información', 's/d', 'n/a' -> None (Sin información)
    - 'SI', 'TRUE', '1', 'FUNCIONAL', 'ACTIVO', 'OPERATIVO' -> True (Funcional)
    - 'NO', 'FALSE', '0', 'INACTIVO', 'FUERA DE SERVICIO', 'FUERA DE SERVICIO/INACTIVO' -> False (Fuera de servicio/Inactivo)
    """
    if valor is None:
        return None
    if isinstance(valor, bool):
        return valor
    limpio = str(valor).strip().lower()
    if not limpio or limpio in {"null", "none", "n/a", "s/d", "sin_info", "sin info", "sin informacion", "sin información", "-"}:
        return None
    if limpio in {"true", "1", "si", "sí", "t", "yes", "funcional", "activo", "operativo"}:
        return True
    if limpio in {
        "false", "0", "no", "f", "inactivo", "fuera de servicio",
        "fuera de servicio/inactivo", "fuera de servicio / inactivo",
        "no funcional", "dañado", "danado", "baja"
    }:
        return False
    return None

def formatear_identificador_equipo(nni: Optional[str], sn: Optional[str]) -> str:
    """
    Devuelve el NNI si existe; si está vacío o nulo, recurre al SN (SN: ...);
    si ninguno existe, devuelve 'Sin NNI / Sin número de serie'.
    """
    if nni and str(nni).strip() and str(nni).strip().lower() != "null":
        return str(nni).strip()
    if sn and str(sn).strip() and str(sn).strip().lower() != "null":
        return f"SN: {str(sn).strip()}"
    return "Sin NNI / Sin número de serie"

def formatear_fecha_es(fecha_val: Optional[date], corta: bool = False) -> str:
    """Formatea una fecha a español natural (ej. '21 de noviembre de 2026' o '21 nov 2026')."""
    if not fecha_val:
        return "Sin fecha"
    meses_largos = [
        "enero", "febrero", "marzo", "abril", "mayo", "junio",
        "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"
    ]
    meses_cortos = [
        "ene", "feb", "mar", "abr", "may", "jun",
        "jul", "ago", "sep", "oct", "nov", "dic"
    ]
    if corta:
        return f"{fecha_val.day} {meses_cortos[fecha_val.month - 1]} {fecha_val.year}"
    return f"{fecha_val.day} de {meses_largos[fecha_val.month - 1]} de {fecha_val.year}"

# ==========================================================
# 1. RUTAS GENERALES (DIAGNÓSTICO DE BASE DE DATOS)
# ==========================================================
@app.get("/health-db", tags=["General"])
def probar_conexion_bd(db: Session = Depends(get_db)):
    """Verifica que FastAPI tenga conexión activa con PostgreSQL."""
    try:
        resultado = db.execute(text("SELECT current_database(), current_user;")).fetchone()
        return {
            "estatus": "Conectado exitosamente a PostgreSQL",
            "base_de_datos": resultado[0],
            "usuario_db": resultado[1]
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error al conectar con la base de datos: {str(e)}")

# ==========================================================
# 2. REGISTRO, LOGIN, RECUPERACIÓN Y ADMINISTRACIÓN DE USUARIOS
# ==========================================================
@app.post("/usuarios/registro", response_model=schemas.UsuarioRespuesta, status_code=status.HTTP_201_CREATED, tags=["Usuarios y Login"])
def registrar_usuario(datos: schemas.UsuarioRegistro, db: Session = Depends(get_db)):
    """
    Crea una cuenta nueva en estado INACTIVO (pendiente de aprobación).
    Un Administrador debe asignarle el rol EMPLEADO o ADMIN desde "Usuarios y permisos"
    antes de que pueda iniciar sesión.
    """
    correo_ocupado = db.query(models.Usuario).filter(models.Usuario.correo == datos.correo).first()
    if correo_ocupado:
        raise HTTPException(status_code=400, detail="Ese correo electrónico ya está registrado.")
    
    if datos.username:
        username_ocupado = db.query(models.Usuario).filter(models.Usuario.username == datos.username).first()
        if username_ocupado:
            raise HTTPException(status_code=400, detail="Ese nombre de usuario ya está en uso.")

    nuevo_usuario = models.Usuario(
        primernombre=datos.primernombre,
        segundonombre=datos.segundonombre,
        primerapellido=datos.primerapellido,
        segundoapellido=datos.segundoapellido,
        username=datos.username,
        correo=datos.correo,
        password_hash=encriptar_password(datos.password),
        rol="INACTIVO"
    )
    db.add(nuevo_usuario)
    db.commit()
    db.refresh(nuevo_usuario)
    return nuevo_usuario

@app.post("/usuarios/login", tags=["Usuarios y Login"])
def iniciar_sesion(
    credenciales: schemas.UsuarioLogin,
    request: Request,
    response: Response,
    db: Session = Depends(get_db)
):
    """
    Valida credenciales y, si son correctas, entrega la sesión en una cookie firmada
    (HttpOnly, SameSite=Strict). Bloquea 15 minutos tras 5 intentos fallidos.
    """
    ip_cliente = request.client.host if request.client else "desconocida"
    clave_intentos = f"{ip_cliente}|{str(credenciales.correo).strip().lower()}"
    espera = limitador_login.segundos_bloqueo(clave_intentos)
    if espera:
        raise HTTPException(
            status_code=429,
            detail=f"Demasiados intentos fallidos. Espera {max(1, espera // 60)} minuto(s) e intenta de nuevo."
        )

    usuario = db.query(models.Usuario).filter(models.Usuario.correo == credenciales.correo).first()
    if not usuario or not verificar_password(credenciales.password, usuario.password_hash):
        limitador_login.registrar_fallo(clave_intentos)
        raise HTTPException(status_code=401, detail="Correo o contraseña incorrectos.")
    limitador_login.limpiar(clave_intentos)

    if usuario.rol == "INACTIVO":
        raise HTTPException(
            status_code=403,
            detail="Tu cuenta está inactiva. Si te acabas de registrar, un Administrador debe aprobarla y asignarte un rol."
        )

    # Contraseñas antiguas guardadas en texto plano se convierten a bcrypt al entrar.
    if not (usuario.password_hash or "").startswith("$2b$"):
        usuario.password_hash = encriptar_password(credenciales.password)
        db.commit()
        db.refresh(usuario)
        cache_usuarios_sesion.olvidar(usuario.id_usuario)

    token, vigencia = seguridad.crear_token_sesion(usuario.id_usuario, usuario.password_hash)
    response.set_cookie(
        key=seguridad.NOMBRE_COOKIE,
        value=token,
        max_age=vigencia,
        httponly=True,
        samesite="strict",
        secure=seguridad.cookie_requiere_https(),
        path="/",
    )
    return {
        "mensaje": f"Bienvenido, {usuario.primernombre}",
        "usuario": schemas.UsuarioRespuesta.model_validate(usuario)
    }

@app.post("/usuarios/logout", tags=["Usuarios y Login"])
def cerrar_sesion_usuario(request: Request, response: Response):
    """Invalida el pase de la sesión actual y borra la cookie del navegador."""
    seguridad.revocar_token(request.cookies.get(seguridad.NOMBRE_COOKIE))
    response.delete_cookie(
        key=seguridad.NOMBRE_COOKIE,
        path="/",
        httponly=True,
        samesite="strict",
        secure=seguridad.cookie_requiere_https(),
    )
    return {"mensaje": "Sesión cerrada."}

@app.get("/usuarios/sesion", tags=["Usuarios y Login"])
def estado_de_sesion(db: Session = Depends(get_db)):
    """
    Ruta pública que siempre responde 200: indica si el navegador ya tiene una sesión válida.
    La usa la pantalla de login para saltar directo al panel sin generar errores en consola.
    """
    id_sesion = seguridad.usuario_sesion_actual.get()
    if id_sesion is None:
        return {"activa": False}
    usuario = db.query(models.Usuario).filter(models.Usuario.id_usuario == id_sesion).first()
    if not usuario or usuario.rol not in seguridad.ROLES_CON_ACCESO:
        return {"activa": False}
    return {"activa": True, "usuario": schemas.UsuarioRespuesta.model_validate(usuario)}

@app.get("/usuarios/yo", response_model=schemas.UsuarioRespuesta, tags=["Usuarios y Login"])
def usuario_de_la_sesion(db: Session = Depends(get_db)):
    """Devuelve los datos actuales del usuario de la sesión (el frontend lo usa al abrir el panel)."""
    return obtener_usuario_sesion(db)

@app.get("/usuarios/", response_model=List[schemas.UsuarioRespuesta], tags=["Usuarios y Login"])
def listar_usuarios(db: Session = Depends(get_db)):
    """Devuelve la lista completa de usuarios ordenada por su ID."""
    return db.query(models.Usuario).order_by(models.Usuario.id_usuario).all()

@app.put("/usuarios/{id_usuario}/perfil", response_model=schemas.UsuarioRespuesta, tags=["Usuarios y Login"])
def actualizar_perfil(id_usuario: int, datos: schemas.UsuarioActualizarPerfil, db: Session = Depends(get_db)):
    """Permite al usuario cambiar su nombre de usuario (username) o ruta de foto."""
    usuario = verificar_mismo_usuario(db, id_usuario)
    if datos.username is not None:
        otro = db.query(models.Usuario).filter(
            models.Usuario.id_usuario != id_usuario,
            models.Usuario.username == datos.username
        ).first()
        if otro:
            raise HTTPException(status_code=400, detail="Ese nombre de usuario ya está ocupado.")
        usuario.username = datos.username
    if datos.foto_perfil is not None:
        usuario.foto_perfil = datos.foto_perfil
    db.commit()
    db.refresh(usuario)
    return usuario

@app.post("/usuarios/{id_usuario}/foto", response_model=schemas.UsuarioRespuesta, tags=["Usuarios y Login"])
def subir_foto_perfil(
    id_usuario: int,
    foto: UploadFile = File(..., description="Imagen JPG o PNG desde la computadora"),
    db: Session = Depends(get_db)
):
    """Guarda físicamente la foto de perfil en archivos_subidos/perfiles/ y actualiza el usuario."""
    usuario = verificar_mismo_usuario(db, id_usuario)
    extension = validar_extension_archivo(foto.filename, EXTENSIONES_IMAGEN)
    nombre_archivo = f"avatar_usuario_{id_usuario}{extension}"
    ruta_fisica = os.path.join(CARPETA_DOCUMENTOS, "perfiles", nombre_archivo)
    # Si antes tenía una foto con otra extensión, se borra para no dejar archivos huérfanos.
    if usuario.foto_perfil and usuario.foto_perfil.startswith("/archivos/perfiles/"):
        ruta_anterior = usuario.foto_perfil.replace("/archivos/", f"{CARPETA_DOCUMENTOS}/").split("?")[0]
        if os.path.normpath(ruta_anterior) != os.path.normpath(ruta_fisica):
            eliminar_archivo_fisico_seguro(ruta_anterior)
    guardar_archivo_con_limite(foto, ruta_fisica)
    usuario.foto_perfil = f"/archivos/perfiles/{nombre_archivo}"
    db.commit()
    db.refresh(usuario)
    return usuario

@app.put("/usuarios/{id_usuario}/cambiar-password", tags=["Usuarios y Login"])
def cambiar_password(id_usuario: int, datos: schemas.UsuarioCambiarPassword, response: Response, db: Session = Depends(get_db)):
    """
    Actualiza la contraseña desde el perfil tras verificar la contraseña actual.
    Las demás sesiones abiertas de esa cuenta (otras computadoras) se cierran solas porque
    su pase lleva la huella de la contraseña anterior; aquí se entrega un pase nuevo.
    """
    usuario = verificar_mismo_usuario(db, id_usuario)
    if not verificar_password(datos.password_actual, usuario.password_hash):
        raise HTTPException(status_code=400, detail="La contraseña actual es incorrecta.")
    usuario.password_hash = encriptar_password(datos.password_nueva)
    db.commit()
    cache_usuarios_sesion.olvidar(usuario.id_usuario)
    token, vigencia = seguridad.crear_token_sesion(usuario.id_usuario, usuario.password_hash)
    response.set_cookie(
        key=seguridad.NOMBRE_COOKIE, value=token, max_age=vigencia, httponly=True,
        samesite="strict", secure=seguridad.cookie_requiere_https(), path="/",
    )
    return {"mensaje": "Contraseña actualizada exitosamente."}

@app.put("/usuarios/{id_usuario_objetivo}/hacer-admin", response_model=schemas.UsuarioRespuesta, tags=["Usuarios y Login"])
def convertir_en_administrador(
    id_usuario_objetivo: int, 
    id_admin_que_autoriza: int = Query(...), 
    db: Session = Depends(get_db)
):
    """Otorga el rol ADMIN a otro usuario (exclusivo para Administradores)."""
    verificar_es_admin(db, id_admin_que_autoriza)
    
    usuario_objetivo = db.query(models.Usuario).filter(models.Usuario.id_usuario == id_usuario_objetivo).first()
    if not usuario_objetivo:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")
    
    usuario_objetivo.rol = "ADMIN"
    db.commit()
    db.refresh(usuario_objetivo)
    cache_usuarios_sesion.olvidar(id_usuario_objetivo)
    return usuario_objetivo

@app.put("/usuarios/{id_usuario_objetivo}/cambiar-rol", response_model=schemas.UsuarioRespuesta, tags=["Usuarios y Login"])
def cambiar_rol_o_estado_usuario(
    id_usuario_objetivo: int,
    nuevo_rol: str = Query(..., description="Valores permitidos: ADMIN, EMPLEADO, INACTIVO"),
    id_admin_que_autoriza: int = Query(...),
    db: Session = Depends(get_db)
):
    """Permite a un Administrador cambiar el rol de un usuario o bloquear su acceso (INACTIVO)."""
    verificar_es_admin(db, id_admin_que_autoriza)
    nuevo_rol = nuevo_rol.upper().strip()
    if nuevo_rol not in ["ADMIN", "EMPLEADO", "INACTIVO"]:
        raise HTTPException(status_code=400, detail="Rol no válido. Usa ADMIN, EMPLEADO o INACTIVO.")
    if id_usuario_objetivo == id_admin_que_autoriza and nuevo_rol != "ADMIN":
        raise HTTPException(status_code=400, detail="No puedes quitarte el rol de Administrador ni desactivar tu propia cuenta.")
    usuario_objetivo = db.query(models.Usuario).filter(models.Usuario.id_usuario == id_usuario_objetivo).first()
    if not usuario_objetivo:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")
    usuario_objetivo.rol = nuevo_rol
    try:
        db.commit()
    except IntegrityError as e:
        db.rollback()
        raise HTTPException(
            status_code=400,
            detail=f"PostgreSQL rechazó el cambio de rol a '{nuevo_rol}'. Verifica la restricción CHECK de la columna usuarios.rol ({str(e.orig)})."
        )
    db.refresh(usuario_objetivo)
    # Si se desactivó, su sesión se corta en su siguiente clic (sin esperar a que venza).
    cache_usuarios_sesion.olvidar(id_usuario_objetivo)
    return usuario_objetivo

@app.delete("/usuarios/{id_usuario_objetivo}", tags=["Usuarios y Login"])
def eliminar_usuario(
    id_usuario_objetivo: int,
    id_admin_que_autoriza: int = Query(...),
    db: Session = Depends(get_db)
):
    """Elimina permanentemente a un usuario limpiando antes sus vínculos en inventario_usuario."""
    verificar_es_admin(db, id_admin_que_autoriza)
    if id_usuario_objetivo == id_admin_que_autoriza:
        raise HTTPException(status_code=400, detail="Por seguridad, no puedes eliminar tu propia cuenta de Administrador.")
    usuario_objetivo = db.query(models.Usuario).filter(models.Usuario.id_usuario == id_usuario_objetivo).first()
    if not usuario_objetivo:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")
    
    # Desvincular de inventarios y transferencias antes de eliminar
    db.query(models.InventarioUsuario).filter(
        models.InventarioUsuario.id_usuario == id_usuario_objetivo
    ).delete()
    db.query(models.TransferenciaEquipo).filter(
        models.TransferenciaEquipo.id_usuario == id_usuario_objetivo
    ).update({"id_usuario": None})

    if usuario_objetivo.foto_perfil and usuario_objetivo.foto_perfil.startswith("/archivos/perfiles/"):
        ruta_foto = usuario_objetivo.foto_perfil.replace("/archivos/", f"{CARPETA_DOCUMENTOS}/")
        eliminar_archivo_fisico_seguro(ruta_foto)
    nombre_borrado = f"{usuario_objetivo.primernombre} {usuario_objetivo.primerapellido}"
    db.delete(usuario_objetivo)
    db.commit()
    cache_usuarios_sesion.olvidar(id_usuario_objetivo)
    return {"mensaje": f"El usuario '{nombre_borrado}' fue eliminado permanentemente del sistema."}

codigos_recuperacion = {}

@app.post("/usuarios/recuperar-password/solicitar", tags=["Usuarios y Login"])
def solicitar_codigo_recuperacion(datos: schemas.RecuperarPasswordSolicitud, db: Session = Depends(get_db)):
    """Envía un código OTP de 6 dígitos con vigencia de 15 minutos al correo del usuario."""
    usuario = db.query(models.Usuario).filter(models.Usuario.correo == datos.correo).first()
    if not usuario:
        raise HTTPException(status_code=404, detail="No existe ninguna cuenta registrada con ese correo electrónico.")
    
    if usuario.rol == "INACTIVO":
        raise HTTPException(status_code=403, detail="Esta cuenta está inactiva o pendiente de aprobación. Contacta a un Administrador.")
    clave_envios = str(usuario.correo).lower()
    if limitador_codigos.segundos_bloqueo(clave_envios):
        raise HTTPException(status_code=429, detail="Ya se enviaron varios códigos a este correo. Espera 15 minutos antes de pedir otro.")
    limitador_codigos.registrar_fallo(clave_envios)
    smtp_server = os.getenv("SMTP_SERVER", "smtp.gmail.com")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = os.getenv("SMTP_USER")
    smtp_password = os.getenv("SMTP_PASSWORD")
    if not smtp_user or not smtp_password or "tu_correo" in smtp_user:
        raise HTTPException(status_code=400, detail="El servidor aún no tiene configurado SMTP_USER y SMTP_PASSWORD en .env.")
    # secrets (no random): el código debe ser impredecible.
    codigo = f"{secrets.randbelow(900000) + 100000}"
    codigos_recuperacion[usuario.correo] = {
        "codigo": codigo,
        "expira": datetime.now() + timedelta(minutes=15),
        "intentos": 0
    }
    cuerpo_html = f"""
    <html>
    <body style="margin:0; padding:24px 12px; background-color:#F3F5F7; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Arial, sans-serif; color:#1E293B;">
        <div style="max-width:560px; margin:0 auto; background-color:#FFFFFF; border:1px solid #E2E8F0; border-radius:12px; overflow:hidden;">
            <div style="background-color:#13322B; color:#FFFFFF; padding:20px 24px; border-bottom:3px solid #A68250;">
                <div style="font-size:16px; font-weight:700; letter-spacing:0.3px;">SIGEM · Ingeniería Biomédica</div>
                <div style="font-size:12px; color:#CBD5E1; margin-top:2px;">Restablecimiento de acceso</div>
            </div>
            <div style="padding:24px; line-height:1.6; font-size:14px;">
                <p style="margin-top:0;">Hola, <strong>{usuario.primernombre}</strong>:</p>
                <p>Nos llegó una solicitud para cambiar la contraseña de tu cuenta. Usa este código en la pantalla de inicio de sesión para continuar:</p>
                <div style="background:#F8FAFC; border:1px solid #CBD5E1; border-radius:10px; padding:16px; text-align:center; font-size:26px; font-weight:700; letter-spacing:8px; color:#13322B; margin:20px 0;">
                    {codigo}
                </div>
                <p style="font-size:13px; color:#475569; margin-bottom:0;">
                    El código estará vigente durante <strong>15 minutos</strong>. Si no pediste este cambio, puedes ignorar este mensaje sin problema.
                </p>
                <p style="margin-top:20px; margin-bottom:0; font-size:13px; color:#64748B;">
                    Saludos,<br>
                    <strong style="color:#13322B;">Equipo SIGEM</strong>
                </p>
            </div>
        </div>
    </body>
    </html>
    """
    msg = MIMEMultipart("alternative")
    msg["Subject"] = "Tu código para restablecer tu contraseña en SIGEM"
    msg["From"] = smtp_user
    msg["To"] = usuario.correo
    msg.attach(MIMEText(cuerpo_html, "html"))
    try:
        with smtplib.SMTP(smtp_server, smtp_port) as server:
            server.starttls()
            server.login(smtp_user, smtp_password)
            server.sendmail(smtp_user, [usuario.correo], msg.as_string())
        return {"mensaje": f"Se envió un código de 6 dígitos a {usuario.correo}."}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"No se pudo enviar el correo de recuperación: {str(e)}")

@app.post("/usuarios/recuperar-password/confirmar", tags=["Usuarios y Login"])
def confirmar_recuperacion_password(datos: schemas.RecuperarPasswordConfirmacion, db: Session = Depends(get_db)):
    """Verifica el código OTP de 6 dígitos y guarda la nueva contraseña encriptada."""
    registro = codigos_recuperacion.get(datos.correo)
    if not registro:
        raise HTTPException(status_code=400, detail="No hay una solicitud activa para este correo o el código ya fue usado.")
    if datetime.now() > registro["expira"]:
        del codigos_recuperacion[datos.correo]
        raise HTTPException(status_code=400, detail="El código ha expirado. Solicita uno nuevo.")
    if not secrets.compare_digest(datos.codigo.strip(), registro["codigo"]):
        # Máximo 5 intentos por código: evita adivinarlo probando combinaciones.
        registro["intentos"] = registro.get("intentos", 0) + 1
        if registro["intentos"] >= 5:
            del codigos_recuperacion[datos.correo]
            raise HTTPException(status_code=400, detail="Demasiados intentos con un código incorrecto. Solicita un código nuevo.")
        raise HTTPException(status_code=400, detail="El código ingresado es incorrecto.")
    usuario = db.query(models.Usuario).filter(models.Usuario.correo == datos.correo).first()
    if not usuario:
        raise HTTPException(status_code=404, detail="Usuario no encontrado.")
    if usuario.rol == "INACTIVO":
        del codigos_recuperacion[datos.correo]
        raise HTTPException(status_code=403, detail="Esta cuenta está desactivada. Contacta a un Administrador.")
    usuario.password_hash = encriptar_password(datos.nueva_password)
    db.commit()
    cache_usuarios_sesion.olvidar(usuario.id_usuario)
    del codigos_recuperacion[datos.correo]
    return {"mensaje": "Contraseña restablecida con éxito. Ya puedes iniciar sesión."}

# ==========================================================
# 3. CATÁLOGO, EDICIÓN Y BAJA DE HOSPITALES
# ==========================================================
@app.get("/hospitales/", response_model=List[schemas.HospitalRespuesta], tags=["Hospitales"])
def buscar_o_listar_hospitales(
    buscar: Optional[str] = Query(None),
    db: Session = Depends(get_db)
):
    """Lista todos los hospitales o filtra por coincidencias en nombre, ciudad o estado."""
    consulta = db.query(models.Hospital)
    if buscar:
        consulta = consulta.filter(
            (models.Hospital.nombre.ilike(f"%{buscar}%")) |
            (models.Hospital.ciudad.ilike(f"%{buscar}%")) |
            (models.Hospital.estado.ilike(f"%{buscar}%"))
        )
    return consulta.order_by(models.Hospital.nombre).all()

@app.post("/hospitales/", response_model=schemas.HospitalRespuesta, status_code=status.HTTP_201_CREATED, tags=["Hospitales"])
def registrar_hospital(hospital: schemas.HospitalCrear, db: Session = Depends(get_db)):
    """Registra una nueva unidad médica hospitalaria."""
    datos = hospital.model_dump()
    datos["nombre"] = datos["nombre"].strip()
    if datos.get("ciudad"):
        datos["ciudad"] = datos["ciudad"].strip()
    if datos.get("estado"):
        datos["estado"] = datos["estado"].strip()
    nuevo_hospital = models.Hospital(**datos)
    db.add(nuevo_hospital)
    db.commit()
    db.refresh(nuevo_hospital)
    return nuevo_hospital

@app.put("/hospitales/{id_hospital}", response_model=schemas.HospitalRespuesta, tags=["Hospitales"])
def actualizar_hospital(
    id_hospital: int,
    datos: schemas.HospitalCrear,
    id_admin: int = Query(...),
    db: Session = Depends(get_db)
):
    """Permite a un Administrador editar el nombre, ciudad o estado de una unidad médica."""
    verificar_es_admin(db, id_admin)
    hospital = db.query(models.Hospital).filter(models.Hospital.id_hospital == id_hospital).first()
    if not hospital:
        raise HTTPException(status_code=404, detail="Hospital no encontrado.")
    hospital.nombre = datos.nombre.strip()
    hospital.ciudad = datos.ciudad.strip() if datos.ciudad else None
    hospital.estado = datos.estado.strip() if datos.estado else None
    db.commit()
    db.refresh(hospital)
    return hospital

@app.delete("/hospitales/{id_hospital}", tags=["Hospitales"])
def eliminar_hospital(
    id_hospital: int,
    id_admin: int = Query(...),
    db: Session = Depends(get_db)
):
    """
    Elimina una unidad médica del catálogo (exclusivo para Administradores).
    Por integridad referencial, impide borrar hospitales que aún tengan inventarios,
    equipos o transferencias registradas.
    """
    verificar_es_admin(db, id_admin)
    hospital = db.query(models.Hospital).filter(models.Hospital.id_hospital == id_hospital).first()
    if not hospital:
        raise HTTPException(status_code=404, detail="Hospital no encontrado.")

    total_inv = db.query(models.Inventario).filter(models.Inventario.id_hospital == id_hospital).count()
    total_eq = db.query(models.Equipo).filter(models.Equipo.id_hospital == id_hospital).count()
    total_transf = db.query(models.TransferenciaEquipo).filter(
        or_(
            models.TransferenciaEquipo.id_hospital_origen == id_hospital,
            models.TransferenciaEquipo.id_hospital_destino == id_hospital
        )
    ).count()

    if total_inv > 0 or total_eq > 0 or total_transf > 0:
        partes = []
        if total_inv > 0:
            partes.append(f"{total_inv} inventario(s)")
        if total_eq > 0:
            partes.append(f"{total_eq} equipo(s)")
        if total_transf > 0:
            partes.append(f"{total_transf} transferencia(s)")
        raise HTTPException(
            status_code=400,
            detail=f"No se puede eliminar '{hospital.nombre}' porque aún tiene {', '.join(partes)} asociados. Reasigna o elimina esos registros primero."
        )

    nombre_hosp = hospital.nombre
    db.delete(hospital)
    db.commit()
    return {"mensaje": f"El hospital '{nombre_hosp}' fue eliminado correctamente."}

# ==========================================================
# 4. FLUJO DE INVENTARIOS (CREACIÓN, CAPTURA, CIERRE Y CANCELACIÓN)
# ==========================================================
@app.post("/inventarios/", response_model=schemas.InventarioRespuesta, status_code=status.HTTP_201_CREATED, tags=["Inventarios"])
def iniciar_inventario(datos: schemas.InventarioCrear, db: Session = Depends(get_db)):
    """Abre un nuevo inventario en estado EN_PROCESO y vincula a los usuarios participantes."""
    verificar_es_admin(db, datos.id_admin_creador)
    hospital = db.query(models.Hospital).filter(models.Hospital.id_hospital == datos.id_hospital).first()
    if not hospital:
        raise HTTPException(status_code=404, detail="El hospital seleccionado no existe.")
    nuevo_inventario = models.Inventario(
        id_hospital=datos.id_hospital,
        fecha=datos.fecha,
        estado="EN_PROCESO"
    )
    db.add(nuevo_inventario)
    db.flush()
    todos_los_participantes = set(datos.ids_usuarios_participantes)
    todos_los_participantes.add(datos.id_admin_creador)
    for id_usr in todos_los_participantes:
        usuario_existe = db.query(models.Usuario).filter(models.Usuario.id_usuario == id_usr).first()
        if not usuario_existe:
            raise HTTPException(status_code=404, detail=f"El usuario participante con ID {id_usr} no existe.")
        
        vinculo_usuario = models.InventarioUsuario(
            id_inventario=nuevo_inventario.id_inventario,
            id_usuario=id_usr
        )
        db.add(vinculo_usuario)
    db.commit()
    db.refresh(nuevo_inventario)
    return nuevo_inventario

@app.post("/inventarios/{id_inventario}/equipos/", response_model=schemas.EquipoRespuesta, status_code=status.HTTP_201_CREATED, tags=["Inventarios"])
def registrar_equipo_en_inventario(
    id_inventario: int,
    equipo: schemas.EquipoCrear,
    db: Session = Depends(get_db)
):
    """Agrega un equipo individual a un inventario activo y le asigna el hospital correspondiente."""
    inventario = db.query(models.Inventario).filter(models.Inventario.id_inventario == id_inventario).first()
    if not inventario:
        raise HTTPException(status_code=404, detail="El inventario no existe.")
    if inventario.estado == "FINALIZADO":
        raise HTTPException(status_code=400, detail="Este inventario ya fue FINALIZADO y no permite agregar más equipos.")
    sn_limpio = normalizar_codigo_opcional(equipo.sn)
    nni_limpio = normalizar_codigo_opcional(equipo.nni)
    duplicado = buscar_equipo_duplicado(db, sn_limpio, nni_limpio)
    if duplicado:
        raise HTTPException(status_code=400, detail="Ya existe un equipo registrado con ese Número de Serie (SN) o NNI.")
    
    # Se excluye id_hospital del esquema para usar siempre el hospital del inventario activo
    datos_equipo = equipo.model_dump(exclude={"id_hospital"})
    datos_equipo["sn"] = sn_limpio
    datos_equipo["nni"] = nni_limpio
    nuevo_equipo = models.Equipo(
        **datos_equipo,
        id_hospital=inventario.id_hospital
    )
    db.add(nuevo_equipo)
    db.flush()
    vinculo_equipo = models.InventarioEquipo(
        id_inventario=id_inventario,
        id_equipo=nuevo_equipo.id_equipo
    )
    db.add(vinculo_equipo)
    db.commit()
    db.refresh(nuevo_equipo)
    return nuevo_equipo

@app.put("/inventarios/{id_inventario}/finalizar", response_model=schemas.InventarioRespuesta, tags=["Inventarios"])
def finalizar_inventario(
    id_inventario: int,
    id_admin: int = Query(...),
    db: Session = Depends(get_db)
):
    """Cambia el estado de un inventario a FINALIZADO para impedir futuras modificaciones."""
    verificar_es_admin(db, id_admin)
    inventario = db.query(models.Inventario).filter(models.Inventario.id_inventario == id_inventario).first()
    if not inventario:
        raise HTTPException(status_code=404, detail="Inventario no encontrado.")
    inventario.estado = "FINALIZADO"
    db.commit()
    db.refresh(inventario)
    return inventario

@app.delete("/inventarios/{id_inventario}", tags=["Inventarios"])
def cancelar_o_eliminar_inventario(
    id_inventario: int,
    id_admin: int = Query(...),
    eliminar_equipos_censados: bool = Query(True, description="Si es True, también da de baja los equipos registrados exclusivamente en este inventario"),
    db: Session = Depends(get_db)
):
    """
    Cancela y elimina un inventario del sistema (exclusivo para Administradores).
    Limpia participantes, documentos asociados y opcionalmente los equipos que se estaban capturando.
    """
    verificar_es_admin(db, id_admin)
    inventario = db.query(models.Inventario).filter(models.Inventario.id_inventario == id_inventario).first()
    if not inventario:
        raise HTTPException(status_code=404, detail="El inventario no existe.")
    vinculos_eq = db.query(models.InventarioEquipo).filter(
        models.InventarioEquipo.id_inventario == id_inventario
    ).all()
    ids_equipos = [v.id_equipo for v in vinculos_eq]
    db.query(models.InventarioEquipo).filter(
        models.InventarioEquipo.id_inventario == id_inventario
    ).delete()
    db.query(models.InventarioUsuario).filter(
        models.InventarioUsuario.id_inventario == id_inventario
    ).delete()
    docs_inv = db.query(models.Documento).filter(models.Documento.id_inventario == id_inventario).all()
    for d in docs_inv:
        eliminar_archivo_fisico_seguro(d.rutaarchivo)
        db.delete(d)
    if eliminar_equipos_censados and ids_equipos:
        for id_eq in ids_equipos:
            en_otro_inv = db.query(models.InventarioEquipo).filter(
                models.InventarioEquipo.id_equipo == id_eq
            ).first()
            if not en_otro_inv:
                docs_eq = db.query(models.Documento).filter(models.Documento.id_equipo == id_eq).all()
                for deq in docs_eq:
                    eliminar_archivo_fisico_seguro(deq.rutaarchivo)
                    db.delete(deq)
                db.query(models.Mantenimiento).filter(models.Mantenimiento.id_equipo == id_eq).delete()
                db.query(models.TransferenciaEquipo).filter(models.TransferenciaEquipo.id_equipo == id_eq).delete()
                db.query(models.Equipo).filter(models.Equipo.id_equipo == id_eq).delete()
    db.delete(inventario)
    db.commit()
    eliminar_hashes_csv_de_inventario(id_inventario)
    return {"mensaje": f"El Inventario #{id_inventario} fue cancelado y eliminado correctamente."}

@app.get("/inventarios/", response_model=List[schemas.InventarioRespuesta], tags=["Inventarios"])
def ver_inventarios(
    id_usuario_consulta: Optional[int] = Query(None),
    id_hospital: Optional[int] = Query(None),
    estado: Optional[str] = Query(None),
    db: Session = Depends(get_db)
):
    """
    Devuelve el historial completo de inventarios para cualquier usuario activo (ADMIN o EMPLEADO),
    permitiendo que todos los empleados consulten equipos y descarguen reportes Excel sin restricción de participación.
    """
    if id_usuario_consulta is not None:
        usuario = db.query(models.Usuario).filter(models.Usuario.id_usuario == id_usuario_consulta).first()
        if not usuario:
            raise HTTPException(status_code=404, detail="Usuario no encontrado.")
        if usuario.rol == "INACTIVO":
            raise HTTPException(status_code=403, detail="Cuenta inactiva.")
    consulta = db.query(models.Inventario)
    if id_hospital is not None:
        consulta = consulta.filter(models.Inventario.id_hospital == id_hospital)
    if estado is not None:
        consulta = consulta.filter(models.Inventario.estado == estado)
    return consulta.order_by(models.Inventario.fecha.desc(), models.Inventario.id_inventario.desc()).all()

# ==========================================================
# 5. CONSULTA, ALTA INDIVIDUAL, TRANSFERENCIAS, EDICIÓN Y BAJA DE EQUIPOS
# ==========================================================
def construir_consulta_equipos(
    db: Session,
    id_hospital: Optional[int] = None,
    id_inventario: Optional[int] = None,
    id_proveedor: Optional[int] = None,
    area: Optional[str] = None,
    marca: Optional[str] = None,
    anio_adquisicion: Optional[str] = None,
    garantia: Optional[bool] = None,
    estatusfuncional: Optional[str] = None,
    buscar_texto: Optional[str] = None,
    id_equipo: Optional[int] = None
):
    """Aplica los filtros combinados tanto para la tabla en pantalla como para el reporte Excel.

    `id_equipo` limita el resultado a un equipo exacto. Lo usa el panel cuando se abre una
    alerta de garantía, para mostrar ese equipo sin depender de una búsqueda por texto.
    """
    consulta = db.query(models.Equipo)
    if id_equipo is not None:
        consulta = consulta.filter(models.Equipo.id_equipo == id_equipo)
    if id_inventario is not None:
        consulta = consulta.join(
            models.InventarioEquipo,
            models.Equipo.id_equipo == models.InventarioEquipo.id_equipo
        ).filter(models.InventarioEquipo.id_inventario == id_inventario)
    if id_hospital is not None:
        consulta = consulta.filter(models.Equipo.id_hospital == id_hospital)
    if id_proveedor is not None:
        consulta = consulta.filter(models.Equipo.id_proveedor == id_proveedor)
    if area:
        consulta = consulta.filter(models.Equipo.area.ilike(f"%{area}%"))
    if marca:
        consulta = consulta.filter(models.Equipo.marca.ilike(f"%{marca}%"))
    if anio_adquisicion is not None and str(anio_adquisicion).strip():
        anio_limpio = str(anio_adquisicion).strip().lower()
        if anio_limpio in {"sin_info", "sin info", "sin informacion", "sin información", "null"}:
            consulta = consulta.filter(models.Equipo.anio_adquisicion.is_(None))
        else:
            consulta = consulta.filter(cast(models.Equipo.anio_adquisicion, String).ilike(f"%{anio_limpio}%"))
    if garantia is not None:
        consulta = consulta.filter(models.Equipo.garantia == garantia)
    if estatusfuncional is not None and str(estatusfuncional).strip():
        est_limpio = str(estatusfuncional).strip().lower()
        if est_limpio in {"true", "1", "si", "sí", "funcional"}:
            consulta = consulta.filter(models.Equipo.estatusfuncional.is_(True))
        elif est_limpio in {"false", "0", "no", "inactivo", "fuera de servicio", "fuera de servicio/inactivo"}:
            consulta = consulta.filter(models.Equipo.estatusfuncional.is_(False))
        elif est_limpio in {"sin_info", "sin info", "sin informacion", "sin información", "null"}:
            consulta = consulta.filter(models.Equipo.estatusfuncional.is_(None))
        elif est_limpio in {"atencion", "revisar", "fuera_y_sin_info"}:
            consulta = consulta.filter(
                or_(
                    models.Equipo.estatusfuncional.is_(False),
                    models.Equipo.estatusfuncional.is_(None)
                )
            )
    if buscar_texto:
        consulta = consulta.filter(
            (models.Equipo.nombre_equipo.ilike(f"%{buscar_texto}%")) |
            (models.Equipo.nni.ilike(f"%{buscar_texto}%")) |
            (models.Equipo.sn.ilike(f"%{buscar_texto}%"))
        )
    return consulta.order_by(models.Equipo.id_equipo).all()

@app.get("/equipos/", response_model=List[schemas.EquipoRespuesta], tags=["Equipos"])
def filtrar_equipos(
    id_hospital: Optional[int] = Query(None),
    id_inventario: Optional[int] = Query(None),
    id_proveedor: Optional[int] = Query(None),
    area: Optional[str] = Query(None),
    marca: Optional[str] = Query(None),
    anio_adquisicion: Optional[str] = Query(None),
    garantia: Optional[bool] = Query(None),
    estatusfuncional: Optional[str] = Query(None),
    buscar_texto: Optional[str] = Query(None),
    id_equipo: Optional[int] = Query(None, description="Limita el resultado a un equipo exacto (usado al abrir una alerta)"),
    db: Session = Depends(get_db)
):
    """Endpoint de consulta filtrada en tiempo real para el catálogo de equipos médicos."""
    return construir_consulta_equipos(
        db, id_hospital, id_inventario, id_proveedor, area, marca, anio_adquisicion, garantia, estatusfuncional, buscar_texto,
        id_equipo=id_equipo
    )

@app.post("/equipos/", response_model=schemas.EquipoRespuesta, status_code=status.HTTP_201_CREATED, tags=["Equipos"])
def registrar_equipo_individual(
    equipo: schemas.EquipoCrear,
    id_admin: int = Query(..., description="ID del Administrador que da de alta la nueva adquisición"),
    db: Session = Depends(get_db)
):
    """
    Da de alta un equipo médico de forma individual (ej. nuevas adquisiciones)
    asignándolo directamente a un hospital sin requerir un inventario en curso.
    """
    verificar_es_admin(db, id_admin)

    if not equipo.id_hospital:
        raise HTTPException(
            status_code=400,
            detail="Debes seleccionar el hospital al que se asignará el nuevo equipo."
        )

    hospital = db.query(models.Hospital).filter(models.Hospital.id_hospital == equipo.id_hospital).first()
    if not hospital:
        raise HTTPException(status_code=404, detail="El hospital seleccionado no existe.")

    if equipo.id_proveedor is not None:
        proveedor = db.query(models.Proveedor).filter(models.Proveedor.id_proveedor == equipo.id_proveedor).first()
        if not proveedor:
            raise HTTPException(status_code=404, detail="El proveedor seleccionado no existe.")

    sn_limpio = normalizar_codigo_opcional(equipo.sn)
    nni_limpio = normalizar_codigo_opcional(equipo.nni)
    duplicado = buscar_equipo_duplicado(db, sn_limpio, nni_limpio)
    if duplicado:
        raise HTTPException(
            status_code=400,
            detail="Ya existe un equipo registrado con ese Número de Serie (SN) o NNI."
        )

    datos_equipo = equipo.model_dump()
    datos_equipo["sn"] = sn_limpio
    datos_equipo["nni"] = nni_limpio
    nuevo_equipo = models.Equipo(**datos_equipo)
    db.add(nuevo_equipo)
    db.commit()
    db.refresh(nuevo_equipo)
    return nuevo_equipo

@app.post("/equipos/{id_equipo}/transferir", response_model=schemas.TransferenciaRespuesta, status_code=status.HTTP_201_CREATED, tags=["Equipos"])
def transferir_equipo_hospital(
    id_equipo: int,
    datos: schemas.TransferenciaCrear,
    id_admin: int = Query(..., description="ID del Administrador que autoriza la transferencia"),
    db: Session = Depends(get_db)
):
    """
    Transfiere un equipo médico de su hospital actual hacia otra unidad médica,
    actualizando su ubicación en tiempo real y guardando el movimiento en la bitácora histórica.
    """
    admin = verificar_es_admin(db, id_admin)

    equipo = db.query(models.Equipo).filter(models.Equipo.id_equipo == id_equipo).first()
    if not equipo:
        raise HTTPException(status_code=404, detail="El equipo médico no existe.")

    if not equipo.id_hospital:
        raise HTTPException(
            status_code=400,
            detail="Este equipo no tiene un hospital origen asignado actualmente. Asígnale uno desde Editar primero."
        )

    if equipo.id_hospital == datos.id_hospital_destino:
        raise HTTPException(
            status_code=400,
            detail="El hospital destino debe ser diferente al hospital donde ya se encuentra el equipo."
        )

    hospital_origen = db.query(models.Hospital).filter(models.Hospital.id_hospital == equipo.id_hospital).first()
    hospital_destino = db.query(models.Hospital).filter(models.Hospital.id_hospital == datos.id_hospital_destino).first()
    if not hospital_destino:
        raise HTTPException(status_code=404, detail="El hospital destino seleccionado no existe.")

    # Se registra al administrador de la sesión, no un id enviado por el navegador.
    id_usr_registro = admin.id_usuario
    nueva_transferencia = models.TransferenciaEquipo(
        id_equipo=id_equipo,
        id_hospital_origen=equipo.id_hospital,
        id_hospital_destino=datos.id_hospital_destino,
        id_usuario=id_usr_registro,
        motivo=datos.motivo.strip()
    )
    db.add(nueva_transferencia)
    equipo.id_hospital = datos.id_hospital_destino

    db.commit()
    db.refresh(nueva_transferencia)

    nombre_usr = f"{admin.primernombre} {admin.primerapellido}"
    return schemas.TransferenciaRespuesta(
        id_transferencia=nueva_transferencia.id_transferencia,
        id_equipo=nueva_transferencia.id_equipo,
        id_hospital_origen=nueva_transferencia.id_hospital_origen,
        hospital_origen_nombre=f"{hospital_origen.nombre} ({hospital_origen.ciudad})" if hospital_origen else f"Hospital #{nueva_transferencia.id_hospital_origen}",
        id_hospital_destino=nueva_transferencia.id_hospital_destino,
        hospital_destino_nombre=f"{hospital_destino.nombre} ({hospital_destino.ciudad})",
        id_usuario=nueva_transferencia.id_usuario,
        usuario_nombre=nombre_usr,
        fecha=nueva_transferencia.fecha,
        motivo=nueva_transferencia.motivo
    )

@app.get("/equipos/{id_equipo}/transferencias", response_model=List[schemas.TransferenciaRespuesta], tags=["Equipos"])
def obtener_historial_transferencias_equipo(
    id_equipo: int,
    db: Session = Depends(get_db)
):
    """Devuelve la bitácora histórica de transferencias de un equipo específico, de la más reciente a la más antigua."""
    equipo = db.query(models.Equipo).filter(models.Equipo.id_equipo == id_equipo).first()
    if not equipo:
        raise HTTPException(status_code=404, detail="Equipo no encontrado.")

    hospitales = {
        h.id_hospital: f"{h.nombre} ({h.ciudad})"
        for h in db.query(models.Hospital).all()
    }
    usuarios = {
        u.id_usuario: f"{u.primernombre} {u.primerapellido}"
        for u in db.query(models.Usuario).all()
    }

    registros = db.query(models.TransferenciaEquipo).filter(
        models.TransferenciaEquipo.id_equipo == id_equipo
    ).order_by(models.TransferenciaEquipo.fecha.desc(), models.TransferenciaEquipo.id_transferencia.desc()).all()

    respuesta = []
    for r in registros:
        respuesta.append(
            schemas.TransferenciaRespuesta(
                id_transferencia=r.id_transferencia,
                id_equipo=r.id_equipo,
                id_hospital_origen=r.id_hospital_origen,
                hospital_origen_nombre=hospitales.get(r.id_hospital_origen, f"Hospital #{r.id_hospital_origen}"),
                id_hospital_destino=r.id_hospital_destino,
                hospital_destino_nombre=hospitales.get(r.id_hospital_destino, f"Hospital #{r.id_hospital_destino}"),
                id_usuario=r.id_usuario,
                usuario_nombre=usuarios.get(r.id_usuario, "Usuario eliminado") if r.id_usuario else "Sistema",
                fecha=r.fecha,
                motivo=r.motivo
            )
        )
    return respuesta

@app.get("/exportar/equipos-excel", tags=["Equipos"])
def exportar_equipos_excel(
    id_hospital: Optional[int] = Query(None),
    id_inventario: Optional[int] = Query(None),
    id_proveedor: Optional[int] = Query(None),
    area: Optional[str] = Query(None),
    marca: Optional[str] = Query(None),
    anio_adquisicion: Optional[str] = Query(None),
    garantia: Optional[bool] = Query(None),
    estatusfuncional: Optional[str] = Query(None),
    buscar_texto: Optional[str] = Query(None),
    id_equipo: Optional[int] = Query(None, description="Limita el reporte a un equipo exacto"),
    db: Session = Depends(get_db)
):
    """Genera un archivo Excel (.xlsx) con diseño institucional IMSS según los filtros activos."""
    equipos = construir_consulta_equipos(
        db, id_hospital, id_inventario, id_proveedor, area, marca, anio_adquisicion, garantia, estatusfuncional, buscar_texto,
        id_equipo=id_equipo
    )
    hospitales = {h.id_hospital: f"{h.nombre} ({h.ciudad})" for h in db.query(models.Hospital).all()}
    proveedores = {p.id_proveedor: p.nombre_proveedor for p in db.query(models.Proveedor).all()}
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Equipos Biomédicos"
    relleno_verde = PatternFill(start_color="13322B", end_color="13322B", fill_type="solid")
    relleno_subtitulo = PatternFill(start_color="EBF3F0", end_color="EBF3F0", fill_type="solid")
    fuente_titulo = Font(name="Calibri", size=13, bold=True, color="FFFFFF")
    fuente_encabezado = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    fuente_subtitulo = Font(name="Calibri", size=10, italic=True, color="13322B")
    borde_fino = Border(
        left=Side(style="thin", color="CBD5E1"),
        right=Side(style="thin", color="CBD5E1"),
        top=Side(style="thin", color="CBD5E1"),
        bottom=Side(style="thin", color="CBD5E1")
    )
    ws.merge_cells("A1:N1")
    ws["A1"] = "INSTITUTO MEXICANO DEL SEGURO SOCIAL - REPORTE DE EQUIPO BIOMÉDICO"
    ws["A1"].fill = relleno_verde
    ws["A1"].font = fuente_titulo
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 26
    resumen_filtros = []
    if id_inventario:
        inv = db.query(models.Inventario).filter(models.Inventario.id_inventario == id_inventario).first()
        if inv:
            resumen_filtros.append(f"Inventario #{inv.id_inventario} ({inv.fecha})")
            if not id_hospital:
                resumen_filtros.append(f"Hospital: {hospitales.get(inv.id_hospital, inv.id_hospital)}")
    if id_hospital:
        resumen_filtros.append(f"Hospital: {hospitales.get(id_hospital, id_hospital)}")
    if id_proveedor:
        resumen_filtros.append(f"Proveedor: {proveedores.get(id_proveedor, id_proveedor)}")
    if area:
        resumen_filtros.append(f"Área: {area}")
    if marca:
        resumen_filtros.append(f"Marca: {marca}")
    if anio_adquisicion and str(anio_adquisicion).strip():
        anio_lbl = "Sin información" if str(anio_adquisicion).strip().lower() in {"sin_info", "sin info", "sin informacion", "sin información", "null"} else str(anio_adquisicion).strip()
        resumen_filtros.append(f"Año de Adquisición: {anio_lbl}")
    if garantia is not None:
        resumen_filtros.append(f"Garantía: {'Con garantía' if garantia else 'Sin garantía'}")
    if estatusfuncional and str(estatusfuncional).strip():
        est_l = str(estatusfuncional).strip().lower()
        if est_l in {"true", "1", "si", "sí", "funcional"}:
            est_lbl = "Funcional"
        elif est_l in {"false", "0", "no", "inactivo", "fuera de servicio", "fuera de servicio/inactivo"}:
            est_lbl = "Fuera de servicio/Inactivo"
        elif est_l in {"atencion", "revisar", "fuera_y_sin_info"}:
            est_lbl = "Fuera de servicio/Inactivo y Sin información"
        else:
            est_lbl = "Sin información"
        resumen_filtros.append(f"Estatus: {est_lbl}")
    if buscar_texto:
        resumen_filtros.append(f"Búsqueda: '{buscar_texto}'")
    texto_criterios = " | ".join(resumen_filtros) if resumen_filtros else "Catálogo General"
    ws.merge_cells("A2:N2")
    ws["A2"] = f"Fecha de emisión: {date.today()}   —   Criterios aplicados: {texto_criterios}   —   Total de equipos: {len(equipos)}"
    ws["A2"].fill = relleno_subtitulo
    ws["A2"].font = fuente_subtitulo
    ws["A2"].alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[2].height = 20
    encabezados = [
        "ID", "Nombre del Equipo", "Hospital", "Área", "Subárea",
        "Marca", "Modelo", "Año de Adquisición", "NNI", "Número de Serie (SN)", "Proveedor",
        "Garantía / Vigencia", "Estatus Funcional", "Observaciones"
    ]
    ws.append([])
    ws.append(encabezados)
    ws.row_dimensions[4].height = 22
    for col_num in range(1, len(encabezados) + 1):
        celda = ws.cell(row=4, column=col_num)
        celda.fill = relleno_verde
        celda.font = fuente_encabezado
        celda.alignment = Alignment(horizontal="center", vertical="center")
    for eq in equipos:
        vigencia = f"Vence: {eq.fecha_expgarantia}" if eq.garantia else "Sin garantía"
        estatus = (
            "Funcional" if eq.estatusfuncional is True
            else ("Fuera de servicio/Inactivo" if eq.estatusfuncional is False else "Sin información")
        )
        sin_marca_ni_modelo = (not eq.marca) and (not eq.modelo)
        marca_excel = "Sin marca/modelo" if sin_marca_ni_modelo else (eq.marca or "Sin marca")
        modelo_excel = "Sin marca/modelo" if sin_marca_ni_modelo else (eq.modelo or "Sin modelo")
        fila = [
            eq.id_equipo,
            eq.nombre_equipo or "Sin información",
            hospitales.get(eq.id_hospital, "Sin hospital"),
            eq.area or "Sin información",
            eq.subarea or "Sin información",
            marca_excel,
            modelo_excel,
            eq.anio_adquisicion if eq.anio_adquisicion is not None else "Sin información",
            eq.nni or "Sin NNI",
            eq.sn or "Sin número de serie",
            proveedores.get(eq.id_proveedor, "Sin proveedor asignado"),
            vigencia,
            estatus,
            eq.observaciones or "Sin observaciones"
        ]
        ws.append(fila)
        fila_actual = ws.max_row
        for col_num in range(1, len(encabezados) + 1):
            ws.cell(row=fila_actual, column=col_num).border = borde_fino
    for col in ws.columns:
        letra_col = openpyxl.utils.get_column_letter(col[0].column)
        max_len = 0
        for celda in col:
            if celda.row >= 4 and celda.value:
                max_len = max(max_len, len(str(celda.value)))
        ws.column_dimensions[letra_col].width = min(max(max_len + 4, 12), 45)
    flujo = io.BytesIO()
    wb.save(flujo)
    flujo.seek(0)
    nombre_archivo = f"Inventario_{id_inventario}_{date.today()}.xlsx" if id_inventario else f"Equipos_Filtrados_{date.today()}.xlsx"
    return StreamingResponse(
        flujo,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={nombre_archivo}"}
    )

@app.put("/equipos/{id_equipo}", response_model=schemas.EquipoRespuesta, tags=["Equipos"])
def actualizar_equipo(
    id_equipo: int,
    datos: schemas.EquipoActualizar,
    id_admin: int = Query(...),
    db: Session = Depends(get_db)
):
    """
    Permite a un Administrador editar la información, garantía o estado funcional de un equipo.
    Si se actualiza la fecha de expiración de garantía, gestiona limpiamente las banderas
    de correo único (7 días antes y vencimiento).
    """
    verificar_es_admin(db, id_admin)
    equipo = db.query(models.Equipo).filter(models.Equipo.id_equipo == id_equipo).first()
    if not equipo:
        raise HTTPException(status_code=404, detail="Equipo no encontrado.")
    sn_limpio = normalizar_codigo_opcional(datos.sn)
    nni_limpio = normalizar_codigo_opcional(datos.nni)
    duplicado = buscar_equipo_duplicado(db, sn_limpio, nni_limpio, excluir_id_equipo=id_equipo)
    if duplicado:
        raise HTTPException(status_code=400, detail="Otro equipo ya tiene registrado ese Número de Serie (SN) o NNI.")
    
    hoy = date.today()
    if not datos.garantia or not datos.fecha_expgarantia:
        equipo.alerta_garantia_7d_enviada = False
        equipo.alerta_garantia_enviada = False
    elif datos.fecha_expgarantia > (hoy + timedelta(days=7)):
        equipo.alerta_garantia_7d_enviada = False
        equipo.alerta_garantia_enviada = False
    elif datos.fecha_expgarantia >= hoy:
        equipo.alerta_garantia_enviada = False

    datos_actualizados = datos.model_dump()
    datos_actualizados["sn"] = sn_limpio
    datos_actualizados["nni"] = nni_limpio
    for campo, valor in datos_actualizados.items():
        setattr(equipo, campo, valor)
    db.commit()
    db.refresh(equipo)
    return equipo

@app.delete("/equipos/{id_equipo}", tags=["Equipos"])
def eliminar_equipo(
    id_equipo: int,
    id_admin: int = Query(...),
    db: Session = Depends(get_db)
):
    """
    Da de baja (elimina permanentemente) un equipo médico del sistema (exclusivo para Administradores).
    Limpia previamente sus vínculos en inventarios, transferencias, mantenimientos y documentos asociados.
    """
    verificar_es_admin(db, id_admin)
    equipo = db.query(models.Equipo).filter(models.Equipo.id_equipo == id_equipo).first()
    if not equipo:
        raise HTTPException(status_code=404, detail="Equipo no encontrado.")
    docs_eq = db.query(models.Documento).filter(models.Documento.id_equipo == id_equipo).all()
    for doc in docs_eq:
        eliminar_archivo_fisico_seguro(doc.rutaarchivo)
        db.delete(doc)
    mants_eq = db.query(models.Mantenimiento).filter(models.Mantenimiento.id_equipo == id_equipo).all()
    for m in mants_eq:
        docs_mant = db.query(models.Documento).filter(models.Documento.id_mantenimiento == m.id_mantenimiento).all()
        for dm in docs_mant:
            eliminar_archivo_fisico_seguro(dm.rutaarchivo)
            db.delete(dm)
        db.delete(m)
    db.query(models.InventarioEquipo).filter(models.InventarioEquipo.id_equipo == id_equipo).delete()
    db.query(models.TransferenciaEquipo).filter(models.TransferenciaEquipo.id_equipo == id_equipo).delete()
    nombre_eq = equipo.nombre_equipo or f"#{id_equipo}"
    db.delete(equipo)
    db.commit()
    return {"mensaje": f"El equipo '{nombre_eq}' fue dado de baja y eliminado del sistema."}

# ==========================================================
# 6. DIRECTORIO DE PROVEEDORES (ALTA, EDICIÓN Y BAJA)
# ==========================================================
@app.get("/proveedores/", response_model=List[schemas.ProveedorRespuesta], tags=["Proveedores"])
def listar_proveedores(
    buscar: Optional[str] = Query(None),
    db: Session = Depends(get_db)
):
    """Lista proveedores registrados o filtra por empresa/contacto."""
    consulta = db.query(models.Proveedor)
    if buscar:
        consulta = consulta.filter(
            (models.Proveedor.nombre_proveedor.ilike(f"%{buscar}%")) |
            (models.Proveedor.nombre_contacto.ilike(f"%{buscar}%"))
        )
    return consulta.order_by(models.Proveedor.nombre_proveedor).all()

@app.post("/proveedores/", response_model=schemas.ProveedorRespuesta, status_code=status.HTTP_201_CREATED, tags=["Proveedores"])
def agregar_proveedor(proveedor: schemas.ProveedorCrear, db: Session = Depends(get_db)):
    """Registra un nuevo proveedor externo de mantenimiento biomédico."""
    if proveedor.correo:
        existe = db.query(models.Proveedor).filter(models.Proveedor.correo == proveedor.correo).first()
        if existe:
            raise HTTPException(status_code=400, detail="Ya existe un proveedor con ese correo electrónico.")
    nuevo_proveedor = models.Proveedor(**proveedor.model_dump())
    db.add(nuevo_proveedor)
    db.commit()
    db.refresh(nuevo_proveedor)
    return nuevo_proveedor

@app.put("/proveedores/{id_proveedor}", response_model=schemas.ProveedorRespuesta, tags=["Proveedores"])
def actualizar_proveedor(
    id_proveedor: int,
    datos: schemas.ProveedorActualizar,
    id_admin: int = Query(...),
    db: Session = Depends(get_db)
):
    """Permite a un Administrador modificar los datos de contacto o empresa de un proveedor."""
    verificar_es_admin(db, id_admin)
    proveedor = db.query(models.Proveedor).filter(models.Proveedor.id_proveedor == id_proveedor).first()
    if not proveedor:
        raise HTTPException(status_code=404, detail="Proveedor no encontrado.")
    if datos.correo:
        correo_duplicado = db.query(models.Proveedor).filter(
            models.Proveedor.id_proveedor != id_proveedor,
            models.Proveedor.correo == datos.correo
        ).first()
        if correo_duplicado:
            raise HTTPException(status_code=400, detail="Otro proveedor ya tiene registrado ese correo electrónico.")
    for campo, valor in datos.model_dump().items():
        setattr(proveedor, campo, valor)
    db.commit()
    db.refresh(proveedor)
    return proveedor

@app.delete("/proveedores/{id_proveedor}", tags=["Proveedores"])
def eliminar_proveedor(
    id_proveedor: int,
    id_admin: int = Query(...),
    db: Session = Depends(get_db)
):
    """
    Elimina un proveedor del directorio (exclusivo para Administradores).
    Desvincula previamente sus equipos y mantenimientos (poniendo id_proveedor = NULL) para no perder historial.
    """
    verificar_es_admin(db, id_admin)
    proveedor = db.query(models.Proveedor).filter(models.Proveedor.id_proveedor == id_proveedor).first()
    if not proveedor:
        raise HTTPException(status_code=404, detail="Proveedor no encontrado.")
    db.query(models.Equipo).filter(models.Equipo.id_proveedor == id_proveedor).update({"id_proveedor": None})
    db.query(models.Mantenimiento).filter(models.Mantenimiento.id_proveedor == id_proveedor).update({"id_proveedor": None})
    nombre_prov = proveedor.nombre_proveedor
    db.delete(proveedor)
    db.commit()
    return {"mensaje": f"El proveedor '{nombre_prov}' fue eliminado correctamente."}

# ==========================================================
# 7. CONTROL DE MANTENIMIENTOS (ALTA, EDICIÓN Y BAJA)
# ==========================================================
@app.post("/mantenimientos/", response_model=schemas.MantenimientoRespuesta, status_code=status.HTTP_201_CREATED, tags=["Mantenimientos"])
def registrar_mantenimiento(datos: schemas.MantenimientoCrear, db: Session = Depends(get_db)):
    """Registra una intervención de mantenimiento preventivo o correctivo."""
    equipo = db.query(models.Equipo).filter(models.Equipo.id_equipo == datos.id_equipo).first()
    if not equipo:
        raise HTTPException(status_code=404, detail="El equipo indicado no existe.")
    if datos.id_proveedor is not None:
        proveedor = db.query(models.Proveedor).filter(models.Proveedor.id_proveedor == datos.id_proveedor).first()
        if not proveedor:
            raise HTTPException(status_code=404, detail="El proveedor indicado no existe.")
    nuevo_mant = models.Mantenimiento(**datos.model_dump())
    db.add(nuevo_mant)
    db.commit()
    db.refresh(nuevo_mant)
    return nuevo_mant

@app.get("/mantenimientos/", response_model=List[schemas.MantenimientoRespuesta], tags=["Mantenimientos"])
def listar_mantenimientos(
    id_equipo: Optional[int] = Query(None),
    tipo: Optional[str] = Query(None),
    db: Session = Depends(get_db)
):
    """Lista el historial de mantenimientos ordenado por fecha más reciente."""
    consulta = db.query(models.Mantenimiento)
    if id_equipo is not None:
        consulta = consulta.filter(models.Mantenimiento.id_equipo == id_equipo)
    if tipo is not None:
        consulta = consulta.filter(models.Mantenimiento.tipo_mantenimiento == tipo)
    return consulta.order_by(models.Mantenimiento.fecha.desc(), models.Mantenimiento.id_mantenimiento.desc()).all()

@app.put("/mantenimientos/{id_mantenimiento}", response_model=schemas.MantenimientoRespuesta, tags=["Mantenimientos"])
def actualizar_mantenimiento(
    id_mantenimiento: int,
    datos: schemas.MantenimientoActualizar,
    id_admin: int = Query(...),
    db: Session = Depends(get_db)
):
    """Permite a un Administrador modificar proveedor, fechas u observaciones de un mantenimiento."""
    verificar_es_admin(db, id_admin)
    mant = db.query(models.Mantenimiento).filter(models.Mantenimiento.id_mantenimiento == id_mantenimiento).first()
    if not mant:
        raise HTTPException(status_code=404, detail="Registro de mantenimiento no encontrado.")
    equipo = db.query(models.Equipo).filter(models.Equipo.id_equipo == datos.id_equipo).first()
    if not equipo:
        raise HTTPException(status_code=404, detail="El equipo seleccionado no existe.")
    if datos.id_proveedor is not None:
        proveedor = db.query(models.Proveedor).filter(models.Proveedor.id_proveedor == datos.id_proveedor).first()
        if not proveedor:
            raise HTTPException(status_code=404, detail="El proveedor seleccionado no existe.")
    
    hoy = date.today()
    if not datos.prox_fecha:
        mant.alerta_mant_7d_enviada = False
        mant.alerta_vencimiento_enviada = False
    elif datos.prox_fecha > (hoy + timedelta(days=7)):
        mant.alerta_mant_7d_enviada = False
        mant.alerta_vencimiento_enviada = False
    elif datos.prox_fecha >= hoy:
        mant.alerta_vencimiento_enviada = False

    for campo, valor in datos.model_dump().items():
        setattr(mant, campo, valor)
    db.commit()
    db.refresh(mant)
    return mant

@app.delete("/mantenimientos/{id_mantenimiento}", tags=["Mantenimientos"])
def eliminar_mantenimiento(
    id_mantenimiento: int,
    id_admin: int = Query(...),
    db: Session = Depends(get_db)
):
    """Elimina un registro de mantenimiento y sus documentos asociados (exclusivo para Administradores)."""
    verificar_es_admin(db, id_admin)
    mant = db.query(models.Mantenimiento).filter(models.Mantenimiento.id_mantenimiento == id_mantenimiento).first()
    if not mant:
        raise HTTPException(status_code=404, detail="Mantenimiento no encontrado.")
    docs_mant = db.query(models.Documento).filter(models.Documento.id_mantenimiento == id_mantenimiento).all()
    for d in docs_mant:
        eliminar_archivo_fisico_seguro(d.rutaarchivo)
        db.delete(d)
    db.delete(mant)
    db.commit()
    return {"mensaje": f"El Mantenimiento #{id_mantenimiento} fue eliminado correctamente."}

# ==========================================================
# 8. REPOSITORIO DOCUMENTAL (SUBIDA, EDICIÓN, REEMPLAZO Y BAJA)
# ==========================================================
@app.post("/documentos/subir", response_model=schemas.DocumentoRespuesta, status_code=status.HTTP_201_CREATED, tags=["Documentos"])
def subir_documento(
    nombre_documento: str = Form(...),
    id_equipo: Optional[int] = Form(None),
    id_mantenimiento: Optional[int] = Form(None),
    id_inventario: Optional[int] = Form(None),
    archivo: UploadFile = File(...),
    db: Session = Depends(get_db)
):
    """
    Recibe un archivo PDF o imagen, le asigna un prefijo único de tiempo para evitar
    sobrescrituras en disco y lo vincula a un equipo, mantenimiento o inventario.
    """
    ids_proporcionados = [x for x in [id_equipo, id_mantenimiento, id_inventario] if x is not None]
    if len(ids_proporcionados) != 1:
        raise HTTPException(
            status_code=400, 
            detail="Debes asociar el documento a UNA SOLA entidad (equipo, mantenimiento o inventario)."
        )
    validar_extension_archivo(archivo.filename, EXTENSIONES_DOCUMENTO)
    nombre_limpio = os.path.basename(archivo.filename or "documento.pdf")
    nombre_unico = f"{int(datetime.now().timestamp())}_{secrets.token_hex(3)}_{nombre_limpio}"
    ruta_guardado = os.path.join(CARPETA_DOCUMENTOS, nombre_unico)
    guardar_archivo_con_limite(archivo, ruta_guardado)
    nuevo_doc = models.Documento(
        nombredocumento=nombre_documento,
        rutaarchivo=ruta_guardado,
        id_equipo=id_equipo,
        id_mantenimiento=id_mantenimiento,
        id_inventario=id_inventario
    )
    db.add(nuevo_doc)
    db.commit()
    db.refresh(nuevo_doc)
    return nuevo_doc

@app.put("/documentos/{id_documento}", response_model=schemas.DocumentoRespuesta, tags=["Documentos"])
def actualizar_o_reemplazar_documento(
    id_documento: int,
    id_admin: int = Query(...),
    nombre_documento: str = Form(...),
    id_equipo: Optional[int] = Form(None),
    id_mantenimiento: Optional[int] = Form(None),
    id_inventario: Optional[int] = Form(None),
    archivo: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db)
):
    """
    Permite a un Administrador cambiar el nombre del documento, reasignar su entidad
    (inventario, equipo o mantenimiento) y opcionalmente reemplazar el archivo físico en el servidor.
    """
    verificar_es_admin(db, id_admin)
    doc = db.query(models.Documento).filter(models.Documento.id_documento == id_documento).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Documento no encontrado.")
    ids_proporcionados = [x for x in [id_equipo, id_mantenimiento, id_inventario] if x is not None]
    if len(ids_proporcionados) != 1:
        raise HTTPException(
            status_code=400,
            detail="El documento debe estar asociado exactamente a una entidad (equipo, mantenimiento o inventario)."
        )
    doc.nombredocumento = nombre_documento.strip()
    doc.id_equipo = id_equipo
    doc.id_mantenimiento = id_mantenimiento
    doc.id_inventario = id_inventario
    if archivo and archivo.filename:
        validar_extension_archivo(archivo.filename, EXTENSIONES_DOCUMENTO)
        nombre_limpio = os.path.basename(archivo.filename)
        nombre_unico = f"{int(datetime.now().timestamp())}_{secrets.token_hex(3)}_{nombre_limpio}"
        nueva_ruta = os.path.join(CARPETA_DOCUMENTOS, nombre_unico)
        # Primero se guarda el nuevo; solo si salió bien se borra el anterior.
        guardar_archivo_con_limite(archivo, nueva_ruta)
        eliminar_archivo_fisico_seguro(doc.rutaarchivo)
        doc.rutaarchivo = nueva_ruta
    db.commit()
    db.refresh(doc)
    return doc

@app.delete("/documentos/{id_documento}", tags=["Documentos"])
def eliminar_documento(
    id_documento: int,
    id_admin: int = Query(...),
    db: Session = Depends(get_db)
):
    """Elimina un documento de la base de datos y borra su archivo físico del servidor."""
    verificar_es_admin(db, id_admin)
    doc = db.query(models.Documento).filter(models.Documento.id_documento == id_documento).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Documento no encontrado.")
    eliminar_archivo_fisico_seguro(doc.rutaarchivo)
    titulo = doc.nombredocumento
    db.delete(doc)
    db.commit()
    return {"mensaje": f"El documento '{titulo}' fue eliminado permanentemente."}

@app.get("/documentos/", response_model=List[schemas.DocumentoRespuesta], tags=["Documentos"])
def listar_documentos(
    id_equipo: Optional[int] = Query(None),
    id_mantenimiento: Optional[int] = Query(None),
    id_inventario: Optional[int] = Query(None),
    db: Session = Depends(get_db)
):
    """Lista los documentos registrados en el sistema."""
    consulta = db.query(models.Documento)
    if id_equipo is not None:
        consulta = consulta.filter(models.Documento.id_equipo == id_equipo)
    if id_mantenimiento is not None:
        consulta = consulta.filter(models.Documento.id_mantenimiento == id_mantenimiento)
    if id_inventario is not None:
        consulta = consulta.filter(models.Documento.id_inventario == id_inventario)
    return consulta.order_by(models.Documento.id_documento.desc()).all()

@app.get("/documentos/{id_documento}/ver", tags=["Documentos"])
def ver_o_descargar_documento(id_documento: int, db: Session = Depends(get_db)):
    """Abre o descarga el documento físico almacenado en el servidor."""
    doc = db.query(models.Documento).filter(models.Documento.id_documento == id_documento).first()
    if not doc:
        raise HTTPException(status_code=404, detail="El documento no existe en la base de datos.")
    
    if not os.path.exists(doc.rutaarchivo):
        raise HTTPException(status_code=404, detail="El archivo físico no se encontró en el servidor.")
    
    return FileResponse(doc.rutaarchivo)

# ==========================================================
# 9. MOTOR DE ALERTAS (CAMPANITA 30 DÍAS + CORREO ÚNICO 7D Y VENCIDOS)
# ==========================================================

@app.get("/dashboard/resumen", tags=["Alertas"])
def obtener_resumen_dashboard(
    dias_anticipacion: int = Query(30),
    db: Session = Depends(get_db)
):
    """
    Entrega en una sola consulta los indicadores ejecutivos (KPIs) para los recuadros
    del Panel de Control, el estado operativo agrupado por unidad médica (hospital)
    y el conteo de equipos por inventario para las vistas de tarjetas.
    """
    hoy = date.today()
    fecha_limite = hoy + timedelta(days=dias_anticipacion)

    hospitales = db.query(models.Hospital).order_by(models.Hospital.nombre).all()
    equipos = db.query(models.Equipo).all()
    mantenimientos = db.query(models.Mantenimiento).filter(
        models.Mantenimiento.prox_fecha != None,
        models.Mantenimiento.prox_fecha <= fecha_limite
    ).all()
    inventarios_en_proceso = db.query(models.Inventario).filter(
        models.Inventario.estado == "EN_PROCESO"
    ).count()
    total_proveedores = db.query(models.Proveedor).count()

    # Mapa rápido de hospital por equipo para asignar alertas de mantenimiento a su hospital
    hosp_por_equipo = {e.id_equipo: e.id_hospital for e in equipos}

    # Acumuladores globales (distinguiendo Funcional, Fuera de servicio y Sin información)
    total_equipos = len(equipos)
    equipos_funcionales = sum(1 for e in equipos if e.estatusfuncional is True)
    equipos_fuera_servicio = sum(1 for e in equipos if e.estatusfuncional is False)
    equipos_sin_estatus = sum(1 for e in equipos if e.estatusfuncional is None)
    equipos_con_estatus = equipos_funcionales + equipos_fuera_servicio
    porcentaje_disponibilidad = round((equipos_funcionales / equipos_con_estatus) * 100, 1) if equipos_con_estatus > 0 else 0.0

    garantias_alerta = 0
    garantias_vencidas = 0

    # Acumuladores por hospital
    resumen_hosp = {
        h.id_hospital: {
            "id_hospital": h.id_hospital,
            "nombre": h.nombre,
            "ciudad": h.ciudad,
            "total_equipos": 0,
            "funcionales": 0,
            "fuera_servicio": 0,
            "sin_estatus": 0,
            "porcentaje_funcional": 0.0,
            "alertas_garantia": 0,
            "alertas_mantenimiento": 0,
            "total_alertas": 0
        }
        for h in hospitales
    }

    for eq in equipos:
        tiene_alerta_gar = bool(eq.garantia and eq.fecha_expgarantia and eq.fecha_expgarantia <= fecha_limite)
        if tiene_alerta_gar:
            garantias_alerta += 1
            if eq.fecha_expgarantia < hoy:
                garantias_vencidas += 1

        if eq.id_hospital in resumen_hosp:
            item = resumen_hosp[eq.id_hospital]
            item["total_equipos"] += 1
            if eq.estatusfuncional is True:
                item["funcionales"] += 1
            elif eq.estatusfuncional is False:
                item["fuera_servicio"] += 1
            else:
                item["sin_estatus"] += 1
            if tiene_alerta_gar:
                item["alertas_garantia"] += 1

    mantenimientos_alerta = len(mantenimientos)
    mantenimientos_atrasados = 0
    for m in mantenimientos:
        if m.prox_fecha < hoy:
            mantenimientos_atrasados += 1
        id_h = hosp_por_equipo.get(m.id_equipo)
        if id_h in resumen_hosp:
            resumen_hosp[id_h]["alertas_mantenimiento"] += 1

    estado_por_hospital = []
    for item in resumen_hosp.values():
        con_est_hosp = item["funcionales"] + item["fuera_servicio"]
        if con_est_hosp > 0:
            item["porcentaje_funcional"] = round((item["funcionales"] / con_est_hosp) * 100, 1)
        item["total_alertas"] = item["alertas_garantia"] + item["alertas_mantenimiento"]
        estado_por_hospital.append(item)

    # Ordenar hospitales: primero los que tienen equipos registrados, luego alfabéticamente
    estado_por_hospital.sort(key=lambda x: (-x["total_equipos"], x["nombre"] or ""))

    # Conteo de equipos por inventario para enriquecer las tarjetas de Inventarios
    vinculos_inv = db.query(models.InventarioEquipo.id_inventario).all()
    equipos_por_inventario = {}
    for (id_inv,) in vinculos_inv:
        equipos_por_inventario[str(id_inv)] = equipos_por_inventario.get(str(id_inv), 0) + 1

    return {
        "fecha_consulta": hoy,
        "dias_anticipacion": dias_anticipacion,
        "kpis": {
            "total_equipos": total_equipos,
            "equipos_funcionales": equipos_funcionales,
            "equipos_fuera_servicio": equipos_fuera_servicio,
            "equipos_sin_estatus": equipos_sin_estatus,
            "equipos_requieren_revision": equipos_fuera_servicio + equipos_sin_estatus,
            "equipos_con_estatus": equipos_con_estatus,
            "porcentaje_disponibilidad": porcentaje_disponibilidad,
            "garantias_alerta": garantias_alerta,
            "garantias_vencidas": garantias_vencidas,
            "mantenimientos_alerta": mantenimientos_alerta,
            "mantenimientos_atrasados": mantenimientos_atrasados,
            "total_hospitales": len(hospitales),
            "inventarios_en_proceso": inventarios_en_proceso,
            "total_proveedores": total_proveedores
        },
        "estado_por_hospital": estado_por_hospital,
        "equipos_por_inventario": equipos_por_inventario
    }

@app.get("/alertas/", tags=["Alertas"])
def obtener_alertas_proximas(
    dias_anticipacion: int = Query(30),
    db: Session = Depends(get_db)
):
    """
    Calcula garantías vencidas/por vencer (<= 30 días) y mantenimientos próximos/atrasados,
    incluyendo NNI y SN tanto en garantías como en mantenimientos para soporte de fallback NNI/SN.
    """
    hoy = date.today()
    fecha_limite = hoy + timedelta(days=dias_anticipacion)
    equipos_alerta_garantia = db.query(models.Equipo).filter(
        models.Equipo.garantia == True,
        models.Equipo.fecha_expgarantia != None,
        models.Equipo.fecha_expgarantia <= fecha_limite
    ).order_by(models.Equipo.fecha_expgarantia).all()
    alertas_garantias = []
    for eq in equipos_alerta_garantia:
        dias_restantes = (eq.fecha_expgarantia - hoy).days
        estado_alerta = "VENCIDA" if dias_restantes < 0 else "POR_VENCER"
        alertas_garantias.append({
            "id_equipo": eq.id_equipo,
            "nombre_equipo": eq.nombre_equipo,
            "nni": eq.nni,
            "sn": eq.sn,
            "id_hospital": eq.id_hospital,
            "fecha_expiracion": eq.fecha_expgarantia,
            "dias_restantes": dias_restantes,
            "semaforo": estado_alerta
        })

    mantenimientos_alerta = db.query(models.Mantenimiento).filter(
        models.Mantenimiento.prox_fecha != None,
        models.Mantenimiento.prox_fecha <= fecha_limite
    ).order_by(models.Mantenimiento.prox_fecha).all()

    mapa_datos_equipos = {
        e.id_equipo: e for e in db.query(models.Equipo).all()
    }

    alertas_mantenimientos = []
    for mant in mantenimientos_alerta:
        dias_restantes = (mant.prox_fecha - hoy).days
        estado_alerta = "ATRASADO" if dias_restantes < 0 else "PROXIMO"
        eq_vinculado = mapa_datos_equipos.get(mant.id_equipo)
        alertas_mantenimientos.append({
            "id_mantenimiento": mant.id_mantenimiento,
            "id_equipo": mant.id_equipo,
            "nombre_equipo": eq_vinculado.nombre_equipo if eq_vinculado else f"Equipo #{mant.id_equipo}",
            "nni": eq_vinculado.nni if eq_vinculado else None,
            "sn": eq_vinculado.sn if eq_vinculado else None,
            "id_hospital": eq_vinculado.id_hospital if eq_vinculado else None,
            "tipo_mantenimiento": mant.tipo_mantenimiento,
            "proxima_fecha": mant.prox_fecha,
            "dias_restantes": dias_restantes,
            "semaforo": estado_alerta
        })
    return {
        "fecha_consulta": hoy,
        "dias_anticipacion_configurados": dias_anticipacion,
        "total_alertas_garantia": len(alertas_garantias),
        "alertas_garantias": alertas_garantias,
        "total_alertas_mantenimiento": len(alertas_mantenimientos),
        "alertas_mantenimientos": alertas_mantenimientos
    }

def procesar_envio_correo_alertas_hitos(db: Session) -> tuple[bool, str]:
    """
    Envía un correo consolidado único a los Administradores en dos hitos sin repetición:
    1) Aviso preventivo único cuando faltan <= 7 días para vencer (0 <= dias <= 7) y aún
       no se ha enviado su correo de 7 días (*_7d_enviada == False).
    2) Aviso único de vencimiento cuando la fecha ya pasó (fecha < hoy) y aún no se ha
       enviado su correo de vencimiento (*_enviada == False).
    Marca las banderas correspondientes en PostgreSQL tras el envío exitoso.
    """
    hoy = date.today()
    limite_7_dias = hoy + timedelta(days=7)

    # --- HITO 1: PRÓXIMOS A VENCER EN <= 7 DÍAS (AVISO PREVENTIVO ÚNICO) ---
    garantias_7d = db.query(models.Equipo).filter(
        models.Equipo.garantia == True,
        models.Equipo.fecha_expgarantia != None,
        models.Equipo.fecha_expgarantia >= hoy,
        models.Equipo.fecha_expgarantia <= limite_7_dias,
        models.Equipo.alerta_garantia_7d_enviada == False
    ).order_by(models.Equipo.fecha_expgarantia).all()

    mantenimientos_7d = db.query(models.Mantenimiento).filter(
        models.Mantenimiento.prox_fecha != None,
        models.Mantenimiento.prox_fecha >= hoy,
        models.Mantenimiento.prox_fecha <= limite_7_dias,
        models.Mantenimiento.alerta_mant_7d_enviada == False
    ).order_by(models.Mantenimiento.prox_fecha).all()

    # --- HITO 2: YA VENCIDOS / ATRASADOS (AVISO ÚNICO DE VENCIMIENTO) ---
    garantias_vencidas = db.query(models.Equipo).filter(
        models.Equipo.garantia == True,
        models.Equipo.fecha_expgarantia != None,
        models.Equipo.fecha_expgarantia < hoy,
        models.Equipo.alerta_garantia_enviada == False
    ).order_by(models.Equipo.fecha_expgarantia).all()

    mantenimientos_vencidos = db.query(models.Mantenimiento).filter(
        models.Mantenimiento.prox_fecha != None,
        models.Mantenimiento.prox_fecha < hoy,
        models.Mantenimiento.alerta_vencimiento_enviada == False
    ).order_by(models.Mantenimiento.prox_fecha).all()

    total_7d = len(garantias_7d) + len(mantenimientos_7d)
    total_vencidos = len(garantias_vencidas) + len(mantenimientos_vencidos)
    total_eventos = total_7d + total_vencidos

    if total_eventos == 0:
        return False, "No hay nuevos hitos de 7 días ni vencimientos pendientes por notificar."

    smtp_server = os.getenv("SMTP_SERVER", "smtp.gmail.com")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = os.getenv("SMTP_USER")
    smtp_password = os.getenv("SMTP_PASSWORD")
    if not smtp_user or not smtp_password or "tu_correo" in smtp_user:
        return False, "Falta configurar SMTP_USER y SMTP_PASSWORD en el archivo .env."

    admins = db.query(models.Usuario).filter(models.Usuario.rol == "ADMIN").all()
    correos_destino = [a.correo for a in admins if a.correo]
    if not correos_destino:
        return False, "No hay administradores con correo registrado."

    mapa_hospitales = {h.id_hospital: f"{h.nombre} ({h.ciudad})" for h in db.query(models.Hospital).all()}
    mapa_equipos_obj = {e.id_equipo: e for e in db.query(models.Equipo).all()}

    fecha_larga_es = formatear_fecha_es(hoy, corta=False)
    fecha_corta_es = formatear_fecha_es(hoy, corta=True)

    bloque_7d_html = ""
    if total_7d > 0:
        filas_7d = []
        for eq in garantias_7d:
            dias_rest = (eq.fecha_expgarantia - hoy).days
            tiempo_txt = "Vence hoy" if dias_rest == 0 else ("Mañana" if dias_rest == 1 else f"En {dias_rest} días")
            ident_eq = formatear_identificador_equipo(eq.nni, eq.sn)
            filas_7d.append(
                f"<tr>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;color:#475569;'>Garantía</td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;'><strong style='color:#1E293B;'>{eq.nombre_equipo or 'Equipo #' + str(eq.id_equipo)}</strong></td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;font-family:monospace;font-size:12px;color:#13322B;'>{ident_eq}</td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;color:#475569;'>{mapa_hospitales.get(eq.id_hospital, 'Sin hospital')}</td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;white-space:nowrap;color:#475569;'>{formatear_fecha_es(eq.fecha_expgarantia, corta=True)}</td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;white-space:nowrap;'><span style='background:#FFFBEB;color:#B45309;border:1px solid #FDE68A;padding:3px 9px;border-radius:999px;font-size:12px;font-weight:600;'>{tiempo_txt}</span></td>"
                f"</tr>"
            )
        for m in mantenimientos_7d:
            dias_rest = (m.prox_fecha - hoy).days
            tiempo_txt = "Es hoy" if dias_rest == 0 else ("Mañana" if dias_rest == 1 else f"En {dias_rest} días")
            eq_obj = mapa_equipos_obj.get(m.id_equipo)
            nombre_eq = (eq_obj.nombre_equipo if (eq_obj and eq_obj.nombre_equipo) else f"Equipo #{m.id_equipo}")
            ident_eq = formatear_identificador_equipo(eq_obj.nni if eq_obj else None, eq_obj.sn if eq_obj else None)
            hosp_txt = mapa_hospitales.get(eq_obj.id_hospital, "Sin hospital") if eq_obj else "Sin hospital"
            tipo_limpio = str(m.tipo_mantenimiento or "Mantenimiento").capitalize()
            filas_7d.append(
                f"<tr>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;color:#475569;'>Mant. {tipo_limpio}</td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;'><strong style='color:#1E293B;'>{nombre_eq}</strong></td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;font-family:monospace;font-size:12px;color:#13322B;'>{ident_eq}</td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;color:#475569;'>{hosp_txt}</td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;white-space:nowrap;color:#475569;'>{formatear_fecha_es(m.prox_fecha, corta=True)}</td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;white-space:nowrap;'><span style='background:#FFFBEB;color:#B45309;border:1px solid #FDE68A;padding:3px 9px;border-radius:999px;font-size:12px;font-weight:600;'>{tiempo_txt}</span></td>"
                f"</tr>"
            )
        bloque_7d_html = f"""
        <div style="margin-top:20px;">
            <div style="font-size:14px; font-weight:700; color:#92400E; margin-bottom:8px;">
                Próximos para esta semana ({total_7d})
            </div>
            <table style="border-collapse:collapse; width:100%; font-size:13px; border:1px solid #E2E8F0; border-radius:8px; overflow:hidden;">
                <thead>
                    <tr style="background-color:#FFFBEB; color:#92400E; font-size:11px; text-transform:uppercase; letter-spacing:0.4px;">
                        <th style="padding:9px 12px;text-align:left;border-bottom:1px solid #FDE68A;">Tipo</th>
                        <th style="padding:9px 12px;text-align:left;border-bottom:1px solid #FDE68A;">Equipo</th>
                        <th style="padding:9px 12px;text-align:left;border-bottom:1px solid #FDE68A;">NNI / SN</th>
                        <th style="padding:9px 12px;text-align:left;border-bottom:1px solid #FDE68A;">Unidad</th>
                        <th style="padding:9px 12px;text-align:left;border-bottom:1px solid #FDE68A;">Fecha</th>
                        <th style="padding:9px 12px;text-align:left;border-bottom:1px solid #FDE68A;">Cuándo</th>
                    </tr>
                </thead>
                <tbody>
                    {''.join(filas_7d)}
                </tbody>
            </table>
        </div>
        """

    bloque_vencidos_html = ""
    if total_vencidos > 0:
        filas_venc = []
        for eq in garantias_vencidas:
            dias_venc = abs((eq.fecha_expgarantia - hoy).days)
            tiempo_txt = "Venció ayer" if dias_venc == 1 else f"Hace {dias_venc} días"
            ident_eq = formatear_identificador_equipo(eq.nni, eq.sn)
            filas_venc.append(
                f"<tr>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;color:#475569;'>Garantía</td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;'><strong style='color:#1E293B;'>{eq.nombre_equipo or 'Equipo #' + str(eq.id_equipo)}</strong></td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;font-family:monospace;font-size:12px;color:#13322B;'>{ident_eq}</td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;color:#475569;'>{mapa_hospitales.get(eq.id_hospital, 'Sin hospital')}</td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;white-space:nowrap;color:#475569;'>{formatear_fecha_es(eq.fecha_expgarantia, corta=True)}</td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;white-space:nowrap;'><span style='background:#FEF2F2;color:#B91C1C;border:1px solid #FECACA;padding:3px 9px;border-radius:999px;font-size:12px;font-weight:600;'>{tiempo_txt}</span></td>"
                f"</tr>"
            )
        for m in mantenimientos_vencidos:
            dias_venc = abs((m.prox_fecha - hoy).days)
            tiempo_txt = "Atrasado 1 día" if dias_venc == 1 else f"Hace {dias_venc} días"
            eq_obj = mapa_equipos_obj.get(m.id_equipo)
            nombre_eq = (eq_obj.nombre_equipo if (eq_obj and eq_obj.nombre_equipo) else f"Equipo #{m.id_equipo}")
            ident_eq = formatear_identificador_equipo(eq_obj.nni if eq_obj else None, eq_obj.sn if eq_obj else None)
            hosp_txt = mapa_hospitales.get(eq_obj.id_hospital, "Sin hospital") if eq_obj else "Sin hospital"
            tipo_limpio = str(m.tipo_mantenimiento or "Mantenimiento").capitalize()
            filas_venc.append(
                f"<tr>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;color:#475569;'>Mant. {tipo_limpio}</td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;'><strong style='color:#1E293B;'>{nombre_eq}</strong></td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;font-family:monospace;font-size:12px;color:#13322B;'>{ident_eq}</td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;color:#475569;'>{hosp_txt}</td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;white-space:nowrap;color:#475569;'>{formatear_fecha_es(m.prox_fecha, corta=True)}</td>"
                f"<td style='padding:10px 12px;border-bottom:1px solid #F1F5F9;white-space:nowrap;'><span style='background:#FEF2F2;color:#B91C1C;border:1px solid #FECACA;padding:3px 9px;border-radius:999px;font-size:12px;font-weight:600;'>{tiempo_txt}</span></td>"
                f"</tr>"
            )
        bloque_vencidos_html = f"""
        <div style="margin-top:22px;">
            <div style="font-size:14px; font-weight:700; color:#991B1B; margin-bottom:8px;">
                Ya vencidos o atrasados ({total_vencidos})
            </div>
            <table style="border-collapse:collapse; width:100%; font-size:13px; border:1px solid #E2E8F0; border-radius:8px; overflow:hidden;">
                <thead>
                    <tr style="background-color:#FEF2F2; color:#991B1B; font-size:11px; text-transform:uppercase; letter-spacing:0.4px;">
                        <th style="padding:9px 12px;text-align:left;border-bottom:1px solid #FECACA;">Tipo</th>
                        <th style="padding:9px 12px;text-align:left;border-bottom:1px solid #FECACA;">Equipo</th>
                        <th style="padding:9px 12px;text-align:left;border-bottom:1px solid #FECACA;">NNI / SN</th>
                        <th style="padding:9px 12px;text-align:left;border-bottom:1px solid #FECACA;">Unidad</th>
                        <th style="padding:9px 12px;text-align:left;border-bottom:1px solid #FECACA;">Fecha</th>
                        <th style="padding:9px 12px;text-align:left;border-bottom:1px solid #FECACA;">Estatus</th>
                    </tr>
                </thead>
                <tbody>
                    {''.join(filas_venc)}
                </tbody>
            </table>
        </div>
        """

    if total_7d > 0 and total_vencidos > 0:
        intro_texto = (
            f"Les compartimos el resumen de equipo médico al <strong>{fecha_larga_es}</strong>. "
            f"Hay <strong>{total_7d}</strong> pendiente(s) por vencer en los próximos días y "
            f"<strong>{total_vencidos}</strong> registro(s) que ya pasaron su fecha para darles seguimiento:"
        )
        asunto_correo = f"Seguimiento de equipo médico: {total_7d} próximo(s) y {total_vencidos} vencido(s) ({fecha_corta_es})"
    elif total_7d > 0:
        intro_texto = (
            f"Les compartimos el aviso preventivo al <strong>{fecha_larga_es}</strong>. "
            f"Estos <strong>{total_7d}</strong> registro(s) vencen en los próximos 7 días para que puedan programarlos con tiempo:"
        )
        asunto_correo = f"Seguimiento de equipo médico: {total_7d} pendiente(s) para esta semana ({fecha_corta_es})"
    else:
        intro_texto = (
            f"Les avisamos que al <strong>{fecha_larga_es}</strong> se detectaron "
            f"<strong>{total_vencidos}</strong> registro(s) con fecha vencida que requieren revisión:"
        )
        asunto_correo = f"Atención en equipo médico: {total_vencidos} registro(s) vencido(s) ({fecha_corta_es})"

    cuerpo_html = f"""
    <html>
    <body style="margin:0; padding:24px 12px; background-color:#F3F5F7; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Arial, sans-serif; color:#1E293B;">
        <div style="max-width:720px; margin:0 auto; background-color:#FFFFFF; border:1px solid #E2E8F0; border-radius:12px; overflow:hidden;">
            <div style="background-color:#13322B; color:#FFFFFF; padding:20px 24px; border-bottom:3px solid #A68250;">
                <div style="font-size:17px; font-weight:700; letter-spacing:0.2px;">SIGEM · Seguimiento de Equipo Médico</div>
                <div style="font-size:12px; color:#CBD5E1; margin-top:3px;">{fecha_larga_es}</div>
            </div>
            <div style="padding:24px; line-height:1.55; font-size:14px;">
                <p style="margin-top:0;">Hola, equipo:</p>
                <p style="color:#334155;">{intro_texto}</p>
                {bloque_7d_html}
                {bloque_vencidos_html}
                <div style="margin-top:24px; padding-top:16px; border-top:1px solid #E2E8F0; font-size:13px; color:#64748B;">
                    <p style="margin:0 0 8px 0;">
                        Pueden revisar el expediente completo y actualizar fechas directamente en el panel de SIGEM.
                    </p>
                    <p style="margin:0;">
                        Un saludo,<br>
                        <strong style="color:#13322B;">Ingeniería Biomédica · SIGEM</strong>
                    </p>
                </div>
            </div>
        </div>
    </body>
    </html>
    """

    msg = MIMEMultipart("alternative")
    msg["Subject"] = asunto_correo
    msg["From"] = smtp_user
    msg["To"] = ", ".join(correos_destino)
    msg.attach(MIMEText(cuerpo_html, "html"))

    try:
        with smtplib.SMTP(smtp_server, smtp_port) as server:
            server.starttls()
            server.login(smtp_user, smtp_password)
            server.sendmail(smtp_user, correos_destino, msg.as_string())

        for eq in garantias_7d:
            eq.alerta_garantia_7d_enviada = True
        for m in mantenimientos_7d:
            m.alerta_mant_7d_enviada = True
        for eq in garantias_vencidas:
            eq.alerta_garantia_7d_enviada = True
            eq.alerta_garantia_enviada = True
        for m in mantenimientos_vencidos:
            m.alerta_mant_7d_enviada = True
            m.alerta_vencimiento_enviada = True
        db.commit()

        return True, f"Aviso único enviado a {', '.join(correos_destino)} ({total_7d} a 7 días, {total_vencidos} vencidos)."
    except Exception as e:
        db.rollback()
        return False, f"No se pudo enviar el correo: {str(e)}"

@app.post("/alertas/auto-notificar-diario", tags=["Alertas"])
def verificar_y_enviar_alertas_hitos(
    id_usuario: Optional[int] = Query(None, description="Obsoleto: el usuario se toma de la sesión"),
    db: Session = Depends(get_db)
):
    """
    Invocado al abrir o actualizar el panel web: revisa si existen nuevos hitos
    de <= 7 días o vencimientos sin notificar y dispara el correo único correspondiente.
    Solo un ADMIN con sesión dispara el envío.
    """
    usuario = obtener_usuario_sesion(db)
    if usuario.rol != "ADMIN":
        return {"enviado": False, "detalle": "Modo consulta (Empleado)."}
    exito, detalle = procesar_envio_correo_alertas_hitos(db)
    if exito:
        return {"enviado": True, "mensaje": detalle}
    return {"enviado": False, "detalle": detalle}

@app.post("/alertas/enviar-correo", tags=["Alertas"])
def forzar_envio_alertas_hitos(
    id_admin_solicitante: int = Query(...),
    db: Session = Depends(get_db)
):
    """Permite disparar manualmente desde Swagger (/docs) el envío de hitos de 7 días o vencidos pendientes."""
    verificar_es_admin(db, id_admin_solicitante)
    exito, detalle = procesar_envio_correo_alertas_hitos(db)
    if not exito:
        raise HTTPException(status_code=400, detail=detalle)
    return {"mensaje": detalle}

# ==========================================================
# 10. IMPORTACIÓN MASIVA DE EQUIPOS DESDE CSV (INVENTARIO Y CATÁLOGO DIRECTO)
# ==========================================================
def procesar_importacion_csv_equipos(
    db: Session,
    contenido_bytes: bytes,
    nombre_archivo: str,
    id_hospital: int,
    id_inventario: Optional[int] = None,
    id_proveedor: Optional[int] = None
) -> dict:
    """
    Motor reutilizable para importar lotes de equipos desde CSV:
    - Bloquea la resubida de un mismo archivo CSV mediante firma SHA-256 persistente.
    - Soporta la columna anio_adquisicion (y variantes como año_adquisicion / anio).
    - Permite importar equipos sin NNI ni SN siempre que tengan al menos nombre_equipo.
    - Si una fila incluye SN o NNI, valida y omite duplicados contra toda la base de datos.
    """
    hash_archivo = hashlib.sha256(contenido_bytes).hexdigest()
    historial_csv = leer_hashes_csv_importados()

    if hash_archivo in historial_csv:
        previo = historial_csv[hash_archivo]
        origen_previo = (
            f"Inventario #{previo.get('id_inventario')}"
            if previo.get("id_inventario")
            else f"Catálogo Directo (Hospital #{previo.get('id_hospital', '?')})"
        )
        raise HTTPException(
            status_code=400,
            detail=f"Este archivo CSV ya fue importado anteriormente ({origen_previo} el {previo.get('fecha')}). Para evitar duplicados, no se permite subir el mismo archivo dos veces."
        )

    try:
        texto_csv = contenido_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto_csv = contenido_bytes.decode("latin-1")

    lector = csv.DictReader(io.StringIO(texto_csv))
    equipos_insertados = 0
    equipos_omitidos = []

    for num_fila, fila in enumerate(lector, start=2):
        fila_limpia = {k.strip().lower(): (v.strip() if v else None) for k, v in fila.items() if k}
        nombre_equipo = fila_limpia.get("nombre_equipo")
        sn = normalizar_codigo_opcional(fila_limpia.get("sn"))
        nni = normalizar_codigo_opcional(fila_limpia.get("nni"))

        # Ignorar únicamente filas completamente vacías (sin nombre de equipo ni identificadores)
        if not nombre_equipo and not sn and not nni:
            continue

        # Si el equipo tiene SN o NNI, validar que no exista ya registrado en el sistema
        if sn or nni:
            duplicado = buscar_equipo_duplicado(db, sn, nni)
            if duplicado:
                equipos_omitidos.append(f"Fila {num_fila}: NNI '{nni}' o SN '{sn}' ya registrado.")
                continue

        garantia_txt = str(fila_limpia.get("garantia", "")).upper()
        tiene_garantia = garantia_txt in ["TRUE", "1", "SI", "SÍ", "T", "YES"]
        fecha_garantia = fila_limpia.get("fecha_expgarantia") if tiene_garantia else None
        # Proteger restricción CHECK de PostgreSQL si marcaron garantía=SI pero dejaron fecha vacía
        if tiene_garantia and not fecha_garantia:
            tiene_garantia = False

        es_funcional = parsear_estatus_funcional(fila_limpia.get("estatusfuncional"))

        valor_anio = (
            fila_limpia.get("anio_adquisicion")
            or fila_limpia.get("año_adquisicion")
            or fila_limpia.get("ano_adquisicion")
            or fila_limpia.get("anio")
            or fila_limpia.get("año")
        )
        anio_adquisicion = parsear_anio_adquisicion(valor_anio)

        nuevo_equipo = models.Equipo(
            id_hospital=id_hospital,
            id_proveedor=id_proveedor,
            nombre_equipo=nombre_equipo,
            area=normalizar_texto_opcional(fila_limpia.get("area")),
            subarea=normalizar_texto_opcional(fila_limpia.get("subarea")),
            marca=normalizar_texto_opcional(fila_limpia.get("marca")),
            modelo=normalizar_texto_opcional(fila_limpia.get("modelo")),
            anio_adquisicion=anio_adquisicion,
            sn=sn,
            nni=nni,
            garantia=tiene_garantia,
            fecha_expgarantia=fecha_garantia,
            estatusfuncional=es_funcional,
            observaciones=normalizar_texto_opcional(fila_limpia.get("observaciones"))
        )
        db.add(nuevo_equipo)
        db.flush()

        if id_inventario is not None:
            vinculo = models.InventarioEquipo(
                id_inventario=id_inventario,
                id_equipo=nuevo_equipo.id_equipo
            )
            db.add(vinculo)
        equipos_insertados += 1

    db.commit()
    guardar_hash_csv_importado(
        hash_archivo,
        id_inventario,
        nombre_archivo or "archivo.csv",
        id_hospital=id_hospital
    )

    return {
        "mensaje": "Importación de CSV completada con éxito",
        "id_inventario": id_inventario,
        "id_hospital_asignado": id_hospital,
        "equipos_registrados": equipos_insertados,
        "duplicados_omitidos": len(equipos_omitidos),
        "detalle_omitidos": equipos_omitidos
    }

@app.post("/inventarios/{id_inventario}/importar-csv", tags=["Inventarios"])
def importar_equipos_csv(
    id_inventario: int,
    archivo_csv: UploadFile = File(...),
    db: Session = Depends(get_db)
):
    """Importa lotes de equipos desde un archivo CSV dentro de un inventario activo."""
    inventario = db.query(models.Inventario).filter(models.Inventario.id_inventario == id_inventario).first()
    if not inventario:
        raise HTTPException(status_code=404, detail="El inventario no existe.")
    if inventario.estado == "FINALIZADO":
        raise HTTPException(status_code=400, detail="Este inventario ya está FINALIZADO y no admite más equipos.")

    contenido_bytes = archivo_csv.file.read()
    return procesar_importacion_csv_equipos(
        db=db,
        contenido_bytes=contenido_bytes,
        nombre_archivo=archivo_csv.filename or "archivo.csv",
        id_hospital=inventario.id_hospital,
        id_inventario=id_inventario
    )

@app.post("/equipos/importar-csv", tags=["Equipos"])
def importar_equipos_csv_directo(
    id_admin: int = Query(..., description="ID del Administrador que importa el lote de equipos"),
    id_hospital: int = Form(..., description="ID del Hospital destino al que se asignarán los equipos"),
    id_proveedor: Optional[int] = Form(None, description="Proveedor opcional para todo el lote importado"),
    archivo_csv: UploadFile = File(...),
    db: Session = Depends(get_db)
):
    """
    Importa lotes de equipos desde un archivo CSV directamente a un hospital desde la sección
    de Equipos Médicos sin necesidad de abrir un levantamiento de inventario.
    """
    verificar_es_admin(db, id_admin)

    hospital = db.query(models.Hospital).filter(models.Hospital.id_hospital == id_hospital).first()
    if not hospital:
        raise HTTPException(status_code=404, detail="El hospital seleccionado no existe.")

    if id_proveedor is not None:
        proveedor = db.query(models.Proveedor).filter(models.Proveedor.id_proveedor == id_proveedor).first()
        if not proveedor:
            raise HTTPException(status_code=404, detail="El proveedor seleccionado no existe.")

    contenido_bytes = archivo_csv.file.read()
    return procesar_importacion_csv_equipos(
        db=db,
        contenido_bytes=contenido_bytes,
        nombre_archivo=archivo_csv.filename or "archivo.csv",
        id_hospital=id_hospital,
        id_inventario=None,
        id_proveedor=id_proveedor
    )