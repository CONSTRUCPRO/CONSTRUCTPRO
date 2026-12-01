# tests/test_usuario.py
# Pruebas unitarias de las reglas de negocio de la HU-01 (RN-001 a RN-005, RN-009)
# y de la RN-012 (roles con usuarios). Usan una BD SQLite en memoria: no tocan dev.db.
# Ejecutar desde la raíz del proyecto:  python -m unittest discover -s tests -v
import unittest

from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.database import Base
from app.domain.excepciones import (
    ConflictoEstadoError,
    RecursoDuplicadoError,
    RecursoNoEncontradoError,
    ReglaNegocioError,
)
from app.domain.rol import Rol
from app.repositories.rol_repository import RolRepository
from app.repositories.usuario_repository import UsuarioRepository
from app.api.schemas.rol import EstadoRolUpdate
from app.api.schemas.usuario import (
    EstadoUsuarioUpdate,
    RolUsuarioUpdate,
    UsuarioCreate,
    UsuarioUpdate,
)
from app.services.rol_service import RolService
from app.services.usuario_service import UsuarioService


def datos(**cambios) -> UsuarioCreate:
    """Usuario válido (Laura, coordinadora); `cambios` altera lo que la prueba necesite."""
    base = {"nombre_completo": "Laura Gómez", "tipo_documento": "CC",
            "numero_documento": "1098765432", "correo": "laura@construpro.co",
            "telefono": "3001234567", "contrasena": "Construpro2026", "rol_id": 2}
    base.update(cambios)
    return UsuarioCreate(**base)


def perfil(**cambios) -> UsuarioUpdate:
    """Datos para editar el perfil de Laura (sin contraseña ni rol, que van aparte)."""
    base = {"nombre_completo": "Laura Gómez", "tipo_documento": "CC",
            "numero_documento": "1098765432", "correo": "laura@construpro.co",
            "telefono": "3001234567"}
    base.update(cambios)
    return UsuarioUpdate(**base)


class PruebaUsuario(unittest.TestCase):
    """Pruebas de usuarios: registro, datos únicos, rol, contraseña, estado y consultas."""

    def setUp(self):
        """
        Antes de cada prueba: BD en memoria con cuatro roles. El 5 (Auxiliar) sirve para cambiar
        de rol y el 6 está inactivo para probar la RN-002.
        """
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.db.add_all([
            Rol(id=1, nombre="Administrador"),
            Rol(id=2, nombre="Coordinador"),
            Rol(id=5, nombre="Auxiliar"),
            Rol(id=6, nombre="Antiguo", estado="inactivo"),
        ])
        self.db.commit()
        self.repo = UsuarioRepository(self.db)
        self.servicio = UsuarioService(self.repo)

    def tearDown(self):
        """Cierra la sesión y descarta la BD en memoria."""
        self.db.close()
        self.engine.dispose()

    # ── Registro ───────────────────────────────────────────

    def test_registrar_usuario_valido_queda_activo_y_sin_contrasena(self):
        """Un usuario nuevo queda activo y la respuesta nunca trae la contraseña ni su hash."""
        u = self.servicio.crear(datos())
        self.assertEqual(u.usuario_id, "1")
        self.assertEqual(u.estado, "activo")
        self.assertEqual(u.rol, "Coordinador")
        salida = u.model_dump()
        self.assertNotIn("contrasena", salida)
        self.assertNotIn("contrasena_hash", salida)

    # ── RN-001 ─────────────────────────────────────────────

    def test_rn001_no_repite_correo_sin_importar_mayusculas(self):
        """RN-001: el correo no se repite, aunque cambien las mayúsculas."""
        self.servicio.crear(datos())
        with self.assertRaises(RecursoDuplicadoError) as ctx:
            self.servicio.crear(datos(correo="LAURA@construpro.co", numero_documento="555555"))
        self.assertEqual(ctx.exception.regla, "RN-001")
        self.assertEqual(ctx.exception.campo, "correo")

    def test_rn001_no_repite_documento(self):
        """RN-001: el número de documento tampoco se repite."""
        self.servicio.crear(datos())
        with self.assertRaises(RecursoDuplicadoError) as ctx:
            self.servicio.crear(datos(correo="otra@construpro.co"))
        self.assertEqual(ctx.exception.campo, "numero_documento")

    def test_rn001_editar_conservando_sus_propios_datos_no_es_duplicado(self):
        """RN-001 al editar: guardar con su propio correo y documento no es duplicado."""
        self.servicio.crear(datos())
        u = self.servicio.editar(1, perfil(nombre_completo="Laura Gómez Ruiz"))
        self.assertEqual(u.nombre_completo, "Laura Gómez Ruiz")
        self.assertIsNotNone(u.fecha_actualizacion)

    def test_rn001_editar_con_correo_de_otro_usuario_es_duplicado(self):
        """RN-001 al editar: no puede tomar el correo de otro usuario."""
        self.servicio.crear(datos())
        self.servicio.crear(datos(correo="pedro@construpro.co", numero_documento="80000001"))
        with self.assertRaises(RecursoDuplicadoError):
            self.servicio.editar(2, perfil(correo="laura@construpro.co",
                                           numero_documento="80000001"))

    # ── RN-002 ─────────────────────────────────────────────

    def test_rn002_rol_inexistente(self):
        """RN-002: el usuario debe tener un rol que exista."""
        with self.assertRaises(ReglaNegocioError) as ctx:
            self.servicio.crear(datos(rol_id=99))
        self.assertEqual(ctx.exception.regla, "RN-002")
        self.assertEqual(ctx.exception.campo, "rol_id")

    def test_rn002_rol_inactivo(self):
        """RN-002: tampoco se asigna un rol inactivo."""
        with self.assertRaises(ReglaNegocioError):
            self.servicio.crear(datos(rol_id=6))

    def test_rn002_rol_es_obligatorio(self):
        """RN-002: sin rol el schema no deja crear el usuario."""
        base = datos().model_dump()
        del base["rol_id"]
        with self.assertRaises(ValidationError):
            UsuarioCreate(**base)

    def test_cambiar_rol(self):
        """Se puede cambiar el rol de un usuario, pero no a uno inactivo."""
        self.servicio.crear(datos())
        u = self.servicio.cambiar_rol(1, RolUsuarioUpdate(rol_id=5))
        self.assertEqual(u.rol, "Auxiliar")
        with self.assertRaises(ReglaNegocioError):
            self.servicio.cambiar_rol(1, RolUsuarioUpdate(rol_id=6))

    # ── RN-003 ─────────────────────────────────────────────

    def test_rn003_contrasena_cifrada_y_verificable(self):
        """RN-003: la contraseña se guarda cifrada con bcrypt y se puede verificar."""
        self.servicio.crear(datos())
        usuario = self.repo.obtener_por_id(1)
        self.assertNotEqual(usuario.contrasena_hash, "Construpro2026")
        self.assertTrue(usuario.contrasena_hash.startswith("$2"))   # formato bcrypt
        self.assertTrue(usuario.verificar_contrasena("Construpro2026"))
        self.assertFalse(usuario.verificar_contrasena("otra-clave1"))

    def test_contrasena_debil_es_rechazada(self):
        """Contraseñas muy cortas o sin números se rechazan."""
        with self.assertRaises(ValidationError):
            datos(contrasena="corta1")
        with self.assertRaises(ValidationError):
            datos(contrasena="sololetras")

    # ── RN-004 y RN-009 ────────────────────────────────────

    def test_rn004_no_puede_inactivar_su_propia_cuenta(self):
        """RN-004: nadie puede inactivar su propia cuenta."""
        self.servicio.crear(datos())
        with self.assertRaises(ReglaNegocioError) as ctx:
            self.servicio.cambiar_estado(1, EstadoUsuarioUpdate(estado="inactivo"),
                                         usuario_actual_id="1")
        self.assertEqual(ctx.exception.regla, "RN-004")

    def test_rn009_inactivar_invalida_sesiones(self):
        """RN-009: al inactivar sube la versión de sesión, así sus tokens dejan de servir."""
        self.servicio.crear(datos())
        self.servicio.cambiar_estado(1, EstadoUsuarioUpdate(estado="inactivo"),
                                     usuario_actual_id="99")
        usuario = self.repo.obtener_por_id(1)
        self.assertEqual(usuario.estado, "inactivo")
        self.assertEqual(usuario.version_sesion, 1)

    def test_mismo_estado_es_conflicto(self):
        """Pasar al mismo estado que ya tiene es conflicto (409)."""
        self.servicio.crear(datos())
        with self.assertRaises(ConflictoEstadoError):
            self.servicio.cambiar_estado(1, EstadoUsuarioUpdate(estado="activo"), None)

    def test_estado_invalido(self):
        """Solo se aceptan los estados activo e inactivo."""
        with self.assertRaises(ValidationError):
            EstadoUsuarioUpdate(estado="borrado")

    # ── RN-012 (HU-03, depende de usuarios) ────────────────

    def test_rn012_no_inactiva_rol_con_usuarios_activos(self):
        """RN-012: no se inactiva un rol que todavía tiene usuarios activos."""
        self.servicio.crear(datos(rol_id=5))
        roles = RolService(RolRepository(self.db))
        with self.assertRaises(ConflictoEstadoError) as ctx:
            roles.cambiar_estado(5, EstadoRolUpdate(estado="inactivo"))
        self.assertEqual(ctx.exception.regla, "RN-012")

    def test_rn012_si_inactiva_rol_sin_usuarios_activos(self):
        """RN-012: si sus usuarios ya están inactivos, el rol sí se puede inactivar."""
        self.servicio.crear(datos(rol_id=5))
        self.servicio.cambiar_estado(1, EstadoUsuarioUpdate(estado="inactivo"), None)
        roles = RolService(RolRepository(self.db))
        self.assertEqual(roles.cambiar_estado(5, EstadoRolUpdate(estado="inactivo")).estado,
                         "inactivo")

    # ── Consultas ──────────────────────────────────────────

    def test_usuario_inexistente(self):
        """Consultar un usuario que no existe da 404."""
        with self.assertRaises(RecursoNoEncontradoError):
            self.servicio.obtener(99)

    def test_listado_vacio(self):
        """Sin usuarios, el listado devuelve lista vacía y total 0."""
        usuarios, paginacion = self.servicio.listar(None, None, None, 1, 20)
        self.assertEqual(usuarios, [])
        self.assertEqual(paginacion["total_registros"], 0)

    def test_listado_paginado_y_filtrado(self):
        """El listado se pagina y se puede filtrar por rol."""
        for i in range(3):
            self.servicio.crear(datos(correo=f"u{i}@construpro.co",
                                      numero_documento=f"7000000{i}",
                                      rol_id=2 if i < 2 else 5))
        usuarios, paginacion = self.servicio.listar(None, None, None, 1, 2)
        self.assertEqual(len(usuarios), 2)
        self.assertEqual(paginacion["total_registros"], 3)
        self.assertEqual(paginacion["total_paginas"], 2)
        solo_rol5, _ = self.servicio.listar(None, 5, None, 1, 20)
        self.assertEqual([u.rol for u in solo_rol5], ["Auxiliar"])

    # ── Validación de formato (caso 5 del issue) ───────────

    def test_formato_un_error_por_campo(self):
        """Si varios campos vienen mal, el error trae uno por cada campo."""
        base = datos().model_dump()
        del base["numero_documento"]
        base["correo"] = "laura-construpro.co"
        with self.assertRaises(ValidationError) as ctx:
            UsuarioCreate(**base)
        campos = {e["loc"][0] for e in ctx.exception.errors()}
        self.assertEqual(campos, {"numero_documento", "correo"})


if __name__ == "__main__":
    unittest.main()
