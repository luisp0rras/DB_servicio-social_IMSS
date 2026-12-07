-- ==============================================================================
-- ESQUEMA COMPLETO DE BASE DE DATOS - SIGEM (PostgreSQL 18)
-- Sistema Integral de Gestión de Equipo Médico
-- ==============================================================================

-- 01. Tabla de hospitales
CREATE TABLE hospital (
	id_hospital SERIAL PRIMARY KEY, -- SERIAL autoincrementa
	nombre VARCHAR(100),
	ciudad VARCHAR(100),
	estado VARCHAR(100)
);

-- 02. Tabla de proveedores
CREATE TABLE proveedor (
	id_proveedor SERIAL PRIMARY KEY,
	nombre_proveedor VARCHAR(100) NOT NULL,
	correo VARCHAR(100) UNIQUE,
	num_tel VARCHAR(20) CHECK (num_tel ~ '^[0-9+() -]+$'), -- verifica que el dato insertado solamente tenga caracteres admitidos
	nombre_contacto VARCHAR(100)
);

-- 03. Tabla de usuarios
CREATE TABLE usuarios (
	id_usuario SERIAL PRIMARY KEY,
	primerNombre VARCHAR(20) NOT NULL,
	segundoNombre VARCHAR(20),
	primerApellido VARCHAR(30) NOT NULL,
	segundoApellido VARCHAR(30),
	correo VARCHAR(100) UNIQUE NOT NULL,
	password_hash TEXT NOT NULL -- el hash no guarda la contraseña real del usuario, sino que se genera un hash o código cifrado
);

-- 04. Tabla de equipos
CREATE TABLE equipos (
	id_equipo SERIAL PRIMARY KEY,
	id_hospital INT REFERENCES hospital (id_hospital),  -- foreign key / clave foránea
	id_proveedor INT REFERENCES proveedor (id_proveedor),  -- foreign key
	nombre_equipo VARCHAR(100),
	area VARCHAR(60),
	subarea VARCHAR(60),
	marca VARCHAR(60),
	modelo VARCHAR(60),
	anio_adquisicion INT CHECK (anio_adquisicion IS NULL OR (anio_adquisicion BETWEEN 1950 AND 2100)),
	sn VARCHAR(60) UNIQUE,
	nni VARCHAR(60) UNIQUE,
	garantia BOOLEAN NOT NULL,
	fecha_expGarantia DATE,
	-- mediante CHECK se valida la fecha de expiración de la garantía si es que el equipo tiene una garantía con el proveedor
	CHECK (
		(garantia = TRUE AND fecha_expGarantia IS NOT NULL) OR (garantia = FALSE AND fecha_expGarantia IS NULL)
	),
	estatusFuncional BOOLEAN, -- TRUE = Funcional, FALSE = Fuera de servicio, NULL = Sin información
	observaciones TEXT,
	-- Bandera de control para asegurar un único correo preventivo cuando falten <= 7 días para vencer
	alerta_garantia_7d_enviada BOOLEAN NOT NULL DEFAULT FALSE,
	-- Bandera de control para asegurar un único correo automático cuando la garantía vence
	alerta_garantia_enviada BOOLEAN NOT NULL DEFAULT FALSE
);

-- 05. Tabla de inventarios
CREATE TABLE inventarios (
	id_inventario SERIAL PRIMARY KEY,
	id_hospital INT NOT NULL REFERENCES hospital (id_hospital),
	fecha DATE NOT NULL
);

-- 06. Tabla de mantenimientos
-- ENUM (es un tipo de dato personalizado) funciona como una lista de opciones, solamente se permiten las opciones declaradas
CREATE TYPE mantenimiento_enum AS ENUM ('PREVENTIVO', 'CORRECTIVO', 'OTRO');

CREATE TABLE mantenimientos (
	id_mantenimiento SERIAL PRIMARY KEY,
	id_proveedor INT REFERENCES proveedor (id_proveedor),
	id_equipo INT REFERENCES equipos (id_equipo),
	tipo_mantenimiento mantenimiento_enum NOT NULL,
	fecha DATE NOT NULL,
	prox_fecha DATE,
	observaciones TEXT,
	-- Bandera de control para asegurar un único correo preventivo cuando falten <= 7 días para prox_fecha
	alerta_mant_7d_enviada BOOLEAN NOT NULL DEFAULT FALSE,
	-- Bandera de control para asegurar un único correo automático cuando el mantenimiento se atrasa
	alerta_vencimiento_enviada BOOLEAN NOT NULL DEFAULT FALSE
);

-- 07. Tabla de documentos
CREATE TABLE documentos (
	id_documento SERIAL PRIMARY KEY,
	id_mantenimiento INT REFERENCES mantenimientos (id_mantenimiento),
	id_equipo INT REFERENCES equipos (id_equipo),
	id_inventario INT REFERENCES inventarios (id_inventario),
	nombreDocumento VARCHAR(100) NOT NULL,
	rutaArchivo VARCHAR(255) NOT NULL,
	CHECK (
		(id_equipo IS NOT NULL AND id_mantenimiento IS NULL AND id_inventario IS NULL) OR
		(id_equipo IS NULL AND id_mantenimiento IS NOT NULL AND id_inventario IS NULL) OR
		(id_equipo IS NULL AND id_mantenimiento IS NULL AND id_inventario IS NOT NULL)
	)
);

-- 08. Tabla intermediaria para relación entre las tablas inventarios y equipos
CREATE TABLE inventario_equipo (
	id_inventario INT REFERENCES inventarios (id_inventario) NOT NULL,
	id_equipo INT REFERENCES equipos (id_equipo) NOT NULL,
	PRIMARY KEY (id_inventario, id_equipo)
);

-- 09. Tabla intermediaria para relación entre inventarios y usuario
CREATE TABLE inventario_usuario (
	id_inventario INT REFERENCES inventarios (id_inventario),
	id_usuario INT REFERENCES usuarios (id_usuario),
	PRIMARY KEY (id_inventario, id_usuario)
);

-- 10. Agregar rol, username y foto_perfil a la tabla usuarios
ALTER TABLE usuarios
ADD COLUMN username VARCHAR(50) UNIQUE,
ADD COLUMN foto_perfil VARCHAR(255),
ADD COLUMN rol VARCHAR(20) NOT NULL DEFAULT 'EMPLEADO'
    CHECK (rol IN ('ADMIN', 'EMPLEADO', 'INACTIVO'));

-- 11. Agregar la columna estado a la tabla inventarios
ALTER TABLE inventarios
ADD COLUMN estado VARCHAR(20) NOT NULL DEFAULT 'EN_PROCESO'
    CHECK (estado IN ('EN_PROCESO', 'FINALIZADO'));

-- 12. Tabla de bitácora para transferencias de equipos entre hospitales
CREATE TABLE IF NOT EXISTS transferencias_equipo (
    id_transferencia SERIAL PRIMARY KEY,
    id_equipo INT NOT NULL REFERENCES equipos (id_equipo) ON DELETE CASCADE,
    id_hospital_origen INT NOT NULL REFERENCES hospital (id_hospital) ON DELETE RESTRICT,
    id_hospital_destino INT NOT NULL REFERENCES hospital (id_hospital) ON DELETE RESTRICT,
    id_usuario INT REFERENCES usuarios (id_usuario) ON DELETE SET NULL,
    fecha TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    motivo VARCHAR(300) NOT NULL,
    -- Evita que por error se registre una transferencia hacia el mismo hospital donde ya está
    CHECK (id_hospital_origen <> id_hospital_destino)
);

CREATE INDEX IF NOT EXISTS idx_transf_equipo ON transferencias_equipo(id_equipo);

-- 13. Migración segura para bases de datos ya existentes (idempotente)
ALTER TABLE equipos
ADD COLUMN IF NOT EXISTS alerta_garantia_7d_enviada BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE equipos
ADD COLUMN IF NOT EXISTS alerta_garantia_enviada BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE mantenimientos
ADD COLUMN IF NOT EXISTS alerta_mant_7d_enviada BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE mantenimientos
ADD COLUMN IF NOT EXISTS alerta_vencimiento_enviada BOOLEAN NOT NULL DEFAULT FALSE;

-- 14. Migración segura: columna anio_adquisicion en tabla equipos (idempotente)
ALTER TABLE equipos
ADD COLUMN IF NOT EXISTS anio_adquisicion INT;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'chk_equipos_anio_adquisicion'
    ) THEN
        ALTER TABLE equipos
        ADD CONSTRAINT chk_equipos_anio_adquisicion
        CHECK (anio_adquisicion IS NULL OR (anio_adquisicion BETWEEN 1950 AND 2100));
    END IF;
END $$;

-- 15. Migración segura: permitir NULL en estatusFuncional para soportar 'Sin información'
ALTER TABLE equipos
ALTER COLUMN estatusfuncional DROP NOT NULL;

-- 16. Migración segura: actualizar restricción CHECK de usuarios.rol para permitir 'INACTIVO' (idempotente)
DO $$
DECLARE
    r RECORD;
BEGIN
    -- Eliminar cualquier restricción CHECK antigua sobre la columna rol que no incluya 'INACTIVO'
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

    -- Crear la restricción actualizada si aún no existe una que contemple 'INACTIVO'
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

-- ==========================================================
-- 17. Índices de rendimiento (v1.5)
-- El servidor también los crea solo al arrancar; se incluyen aquí para instalaciones nuevas.
-- ==========================================================
CREATE INDEX IF NOT EXISTS idx_mant_proveedor ON mantenimientos(id_proveedor);
CREATE INDEX IF NOT EXISTS idx_doc_equipo ON documentos(id_equipo);
CREATE INDEX IF NOT EXISTS idx_doc_mantenimiento ON documentos(id_mantenimiento);
CREATE INDEX IF NOT EXISTS idx_doc_inventario ON documentos(id_inventario);
CREATE INDEX IF NOT EXISTS idx_inv_equipo_equipo ON inventario_equipo(id_equipo);
CREATE INDEX IF NOT EXISTS idx_inv_usuario_usuario ON inventario_usuario(id_usuario);
CREATE INDEX IF NOT EXISTS idx_transf_usuario ON transferencias_equipo(id_usuario);
