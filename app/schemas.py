import re
from datetime import date, datetime
from typing import Optional, List, Literal
from pydantic import BaseModel, EmailStr, ConfigDict, Field, model_validator, field_validator

# ==========================================================
# 1. MOLDES PARA HOSPITALES
# ==========================================================
class HospitalCrear(BaseModel):
    """Datos requeridos para dar de alta una nueva unidad médica hospitalaria."""
    nombre: str
    ciudad: str
    estado: str = "Chihuahua"

class HospitalRespuesta(HospitalCrear):
    """Estructura de salida al consultar hospitales (incluye su llave primaria)."""
    id_hospital: int
    model_config = ConfigDict(from_attributes=True)

# ==========================================================
# 2. MOLDES PARA USUARIOS, PERFIL Y RECUPERACIÓN DE ACCESO
# ==========================================================
# Reglas de captura. Además de mantener datos limpios, impiden que alguien se registre con un
# "nombre" que contenga código HTML/JavaScript y que se ejecute al mostrarse en el panel.
PATRON_NOMBRE_PERSONA = re.compile(r"^[A-Za-zÀ-ÖØ-öø-ÿ]+(?:[ .-][A-Za-zÀ-ÖØ-öø-ÿ]+)*\.?$")
PATRON_USERNAME = re.compile(r"^[A-Za-z0-9_.-]{3,50}$")
LONGITUD_MINIMA_PASSWORD = 8

def _validar_nombre_persona(valor: Optional[str], campo: str, maximo: int, obligatorio: bool) -> Optional[str]:
    texto = " ".join((valor or "").split())
    if not texto:
        if obligatorio:
            raise ValueError(f"El {campo} es obligatorio.")
        return None
    if len(texto) > maximo:
        raise ValueError(f"El {campo} admite máximo {maximo} caracteres.")
    if not PATRON_NOMBRE_PERSONA.match(texto):
        raise ValueError(f"El {campo} solo puede contener letras, espacios, guiones o puntos.")
    return texto

def _validar_username(valor: Optional[str]) -> Optional[str]:
    texto = (valor or "").strip()
    if not texto:
        return None
    if not PATRON_USERNAME.match(texto):
        raise ValueError("El nombre de usuario debe tener de 3 a 50 caracteres: letras sin acento, números, punto, guion o guion bajo.")
    return texto

def _validar_password_nueva(valor: str) -> str:
    if len(valor or "") < LONGITUD_MINIMA_PASSWORD:
        raise ValueError(f"La contraseña debe tener al menos {LONGITUD_MINIMA_PASSWORD} caracteres.")
    if len(valor) > 128:
        raise ValueError("La contraseña admite máximo 128 caracteres.")
    return valor

class UsuarioRegistro(BaseModel):
    """
    Formulario para registrar una cuenta nueva. La cuenta se crea INACTIVA (pendiente) y un
    Administrador debe asignarle un rol antes de que pueda entrar.
    """
    primernombre: str
    segundonombre: Optional[str] = None
    primerapellido: str
    segundoapellido: Optional[str] = None
    username: Optional[str] = None
    correo: EmailStr
    password: str

    @field_validator("primernombre")
    @classmethod
    def validar_primernombre(cls, v): return _validar_nombre_persona(v, "primer nombre", 20, True)

    @field_validator("segundonombre")
    @classmethod
    def validar_segundonombre(cls, v): return _validar_nombre_persona(v, "segundo nombre", 20, False)

    @field_validator("primerapellido")
    @classmethod
    def validar_primerapellido(cls, v): return _validar_nombre_persona(v, "primer apellido", 30, True)

    @field_validator("segundoapellido")
    @classmethod
    def validar_segundoapellido(cls, v): return _validar_nombre_persona(v, "segundo apellido", 30, False)

    @field_validator("username")
    @classmethod
    def validar_username(cls, v): return _validar_username(v)

    @field_validator("password")
    @classmethod
    def validar_password(cls, v): return _validar_password_nueva(v)

class UsuarioLogin(BaseModel):
    """Credenciales requeridas para iniciar sesión."""
    correo: EmailStr
    password: str

class UsuarioActualizarPerfil(BaseModel):
    """Campos editables por el usuario dentro de la sección Mi Perfil."""
    username: Optional[str] = None
    foto_perfil: Optional[str] = None

    @field_validator("username")
    @classmethod
    def validar_username(cls, v): return _validar_username(v)

    @field_validator("foto_perfil")
    @classmethod
    def validar_foto(cls, v):
        # Solo se aceptan rutas de fotos subidas por el propio sistema.
        if v is None or v == "":
            return v
        ruta = str(v).split("?")[0]
        if not re.match(r"^/archivos/perfiles/avatar_usuario_\d+\.[a-z]{3,4}$", ruta):
            raise ValueError("Ruta de foto de perfil no válida.")
        return ruta

class UsuarioCambiarPassword(BaseModel):
    """Formulario para actualizar la contraseña estando con sesión iniciada."""
    password_actual: str
    password_nueva: str

    @field_validator("password_nueva")
    @classmethod
    def validar_password_nueva(cls, v): return _validar_password_nueva(v)

class RecuperarPasswordSolicitud(BaseModel):
    """Paso 1 de recuperación: correo al que se enviará el código OTP de 6 dígitos."""
    correo: EmailStr

class RecuperarPasswordConfirmacion(BaseModel):
    """Paso 2 de recuperación: validación del código OTP y asignación de nueva contraseña."""
    correo: EmailStr
    codigo: str
    nueva_password: str

    @field_validator("nueva_password")
    @classmethod
    def validar_nueva_password(cls, v): return _validar_password_nueva(v)

class UsuarioRespuesta(BaseModel):
    """Datos públicos del usuario devueltos al frontend (omite password_hash por seguridad)."""
    id_usuario: int
    primernombre: str
    segundonombre: Optional[str] = None
    primerapellido: str
    segundoapellido: Optional[str] = None
    username: Optional[str] = None
    correo: EmailStr
    foto_perfil: Optional[str] = None
    rol: str  # 'ADMIN', 'EMPLEADO' o 'INACTIVO'
    model_config = ConfigDict(from_attributes=True)

# ==========================================================
# 3. MOLDES PARA INVENTARIOS HOSPITALARIOS
# ==========================================================
class InventarioCrear(BaseModel):
    """Datos enviados por un Administrador para abrir un nuevo levantamiento de inventario."""
    id_hospital: int
    fecha: date
    id_admin_creador: int
    ids_usuarios_participantes: List[int] = []

class InventarioRespuesta(BaseModel):
    """Estructura de salida al listar o consultar un inventario."""
    id_inventario: int
    id_hospital: int
    fecha: date
    estado: str  # 'EN_PROCESO' o 'FINALIZADO'
    model_config = ConfigDict(from_attributes=True)

# ==========================================================
# 4. MOLDES PARA EQUIPOS MÉDICOS
# ==========================================================
class EquipoCrear(BaseModel):
    """Datos requeridos para censar un equipo en inventario o darlo de alta individualmente."""
    id_hospital: Optional[int] = None
    id_proveedor: Optional[int] = None
    nombre_equipo: str
    area: Optional[str] = None
    subarea: Optional[str] = None
    marca: Optional[str] = None
    modelo: Optional[str] = None
    anio_adquisicion: Optional[int] = Field(None, ge=1950, le=2100)
    sn: Optional[str] = None
    nni: Optional[str] = None
    garantia: bool = False
    fecha_expgarantia: Optional[date] = None
    estatusfuncional: Optional[bool] = None
    observaciones: Optional[str] = None

    @field_validator("area", "subarea", "marca", "modelo", "observaciones", mode="before")
    @classmethod
    def limpiar_textos_crear(cls, v):
        if v is None:
            return None
        if isinstance(v, str):
            limpio = v.strip()
            return limpio if limpio else None
        return v

    @field_validator("anio_adquisicion", mode="before")
    @classmethod
    def limpiar_anio_crear(cls, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return v

    @field_validator("estatusfuncional", mode="before")
    @classmethod
    def limpiar_estatus_crear(cls, v):
        if v is None:
            return None
        if isinstance(v, bool):
            return v
        if isinstance(v, str):
            limpio = v.strip().lower()
            if not limpio or limpio in {"null", "none", "sin_info", "sin informacion", "sin información", "n/a", "s/d", "-"}:
                return None
            if limpio in {"true", "1", "si", "sí", "funcional", "activo", "operativo"}:
                return True
            if limpio in {"false", "0", "no", "inactivo", "fuera de servicio", "fuera de servicio/inactivo", "fuera de servicio / inactivo"}:
                return False
        return v

    @model_validator(mode="after")
    def validar_regla_garantia(self):
        """Asegura coherencia entre el booleano de garantía y su fecha de expiración."""
        if self.garantia is True and self.fecha_expgarantia is None:
            raise ValueError("Si el equipo tiene garantía, es obligatorio indicar la fecha de expiración.")
        if self.garantia is False and self.fecha_expgarantia is not None:
            raise ValueError("Si el equipo NO tiene garantía, la fecha de expiración debe quedar vacía.")
        return self

class EquipoActualizar(BaseModel):
    """
    Formulario para que un Administrador edite un equipo existente.
    Permite campos opcionales (área, marca, sn, nni, estatus) para editar equipos
    provenientes de hojas de cálculo incompletas sin perder consistencia.
    """
    id_hospital: Optional[int] = None
    id_proveedor: Optional[int] = None
    nombre_equipo: str
    area: Optional[str] = None
    subarea: Optional[str] = None
    marca: Optional[str] = None
    modelo: Optional[str] = None
    anio_adquisicion: Optional[int] = Field(None, ge=1950, le=2100)
    sn: Optional[str] = None
    nni: Optional[str] = None
    garantia: bool = False
    fecha_expgarantia: Optional[date] = None
    estatusfuncional: Optional[bool] = None
    observaciones: Optional[str] = None

    @field_validator("area", "subarea", "marca", "modelo", "observaciones", mode="before")
    @classmethod
    def limpiar_textos_edicion(cls, v):
        if v is None:
            return None
        if isinstance(v, str):
            limpio = v.strip()
            return limpio if limpio else None
        return v

    @field_validator("anio_adquisicion", mode="before")
    @classmethod
    def limpiar_anio_edicion(cls, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return v

    @field_validator("estatusfuncional", mode="before")
    @classmethod
    def limpiar_estatus_edicion(cls, v):
        if v is None:
            return None
        if isinstance(v, bool):
            return v
        if isinstance(v, str):
            limpio = v.strip().lower()
            if not limpio or limpio in {"null", "none", "sin_info", "sin informacion", "sin información", "n/a", "s/d", "-"}:
                return None
            if limpio in {"true", "1", "si", "sí", "funcional", "activo", "operativo"}:
                return True
            if limpio in {"false", "0", "no", "inactivo", "fuera de servicio", "fuera de servicio/inactivo", "fuera de servicio / inactivo"}:
                return False
        return v

    @model_validator(mode="after")
    def validar_regla_garantia_edicion(self):
        if self.garantia is True and self.fecha_expgarantia is None:
            raise ValueError("Si el equipo tiene garantía, debes indicar la fecha de expiración.")
        if self.garantia is False and self.fecha_expgarantia is not None:
            raise ValueError("Si el equipo NO tiene garantía, la fecha de expiración debe quedar vacía.")
        return self

class EquipoRespuesta(BaseModel):
    """Estructura flexible de salida para listar equipos (tolera valores NULL históricos en BD)."""
    id_equipo: int
    id_hospital: Optional[int] = None
    id_proveedor: Optional[int] = None
    nombre_equipo: Optional[str] = None
    area: Optional[str] = None
    subarea: Optional[str] = None
    marca: Optional[str] = None
    modelo: Optional[str] = None
    anio_adquisicion: Optional[int] = None
    sn: Optional[str] = None
    nni: Optional[str] = None
    garantia: Optional[bool] = False
    fecha_expgarantia: Optional[date] = None
    estatusfuncional: Optional[bool] = None
    observaciones: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)

# ==========================================================
# 5. MOLDES PARA PROVEEDORES (CREACIÓN Y EDICIÓN)
# ==========================================================
class ProveedorCrear(BaseModel):
    """Datos para registrar o actualizar un proveedor externo de soporte biomédico."""
    nombre_proveedor: str
    correo: Optional[EmailStr] = None
    num_tel: Optional[str] = None
    nombre_contacto: Optional[str] = None

    @model_validator(mode="after")
    def validar_telefono(self):
        """Valida que el teléfono cumpla con la restricción CHECK de PostgreSQL."""
        if self.num_tel is not None:
            tel_limpio = self.num_tel.strip()
            if not tel_limpio:
                self.num_tel = None
            else:
                patron = r"^[0-9+() -]+$"
                if not re.match(patron, tel_limpio):
                    raise ValueError("El número de teléfono solo puede contener dígitos y los símbolos + ( ) -")
                self.num_tel = tel_limpio
        return self

class ProveedorActualizar(ProveedorCrear):
    """Molde para que un Administrador modifique la información de un proveedor existente."""
    pass

class ProveedorRespuesta(ProveedorCrear):
    """Estructura de salida al consultar el directorio de proveedores."""
    id_proveedor: int
    model_config = ConfigDict(from_attributes=True)

# ==========================================================
# 6. MOLDES PARA MANTENIMIENTOS (CREACIÓN Y EDICIÓN)
# ==========================================================
class MantenimientoCrear(BaseModel):
    """Datos requeridos para registrar un mantenimiento preventivo, correctivo u otro."""
    id_proveedor: Optional[int] = None
    id_equipo: int
    tipo_mantenimiento: Literal["PREVENTIVO", "CORRECTIVO", "OTRO"]
    fecha: date
    prox_fecha: Optional[date] = None
    observaciones: Optional[str] = None

class MantenimientoActualizar(BaseModel):
    """Molde para que un Administrador edite proveedor, fechas u observaciones de un mantenimiento."""
    id_proveedor: Optional[int] = None
    id_equipo: int
    tipo_mantenimiento: Literal["PREVENTIVO", "CORRECTIVO", "OTRO"]
    fecha: date
    prox_fecha: Optional[date] = None
    observaciones: Optional[str] = None

class MantenimientoRespuesta(BaseModel):
    """Estructura de salida para el historial de mantenimientos."""
    id_mantenimiento: int
    id_proveedor: Optional[int] = None
    id_equipo: int
    tipo_mantenimiento: Literal["PREVENTIVO", "CORRECTIVO", "OTRO"]
    fecha: date
    prox_fecha: Optional[date] = None
    observaciones: Optional[str] = None
    model_config = ConfigDict(from_attributes=True)

# ==========================================================
# 7. MOLDES PARA DOCUMENTOS (PDFs E IMÁGENES)
# ==========================================================
class DocumentoRespuesta(BaseModel):
    """Metadatos de un documento almacenado en el servidor y vinculado a una entidad."""
    id_documento: int
    id_equipo: Optional[int] = None
    id_mantenimiento: Optional[int] = None
    id_inventario: Optional[int] = None
    nombredocumento: str
    rutaarchivo: str
    model_config = ConfigDict(from_attributes=True)

# ==========================================================
# 8. MOLDES PARA TRANSFERENCIAS ENTRE HOSPITALES
# ==========================================================
class TransferenciaCrear(BaseModel):
    """Datos requeridos para transferir un equipo médico a otro hospital."""
    id_hospital_destino: int
    motivo: str
    id_usuario: Optional[int] = None

    @field_validator("motivo")
    @classmethod
    def validar_motivo(cls, v: str) -> str:
        texto = v.strip()
        if len(texto) < 5:
            raise ValueError("El motivo u oficio de transferencia debe tener al menos 5 caracteres.")
        return texto

class TransferenciaRespuesta(BaseModel):
    """Respuesta detallada del historial de transferencias de un activo."""
    id_transferencia: int
    id_equipo: int
    id_hospital_origen: int
    hospital_origen_nombre: str
    id_hospital_destino: int
    hospital_destino_nombre: str
    id_usuario: Optional[int] = None
    usuario_nombre: Optional[str] = None
    fecha: datetime
    motivo: str
    model_config = ConfigDict(from_attributes=True)