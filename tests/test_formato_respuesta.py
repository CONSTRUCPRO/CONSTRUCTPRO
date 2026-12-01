# tests/test_formato_respuesta.py
# Pruebas del formato de respuesta pedido por el docente (issue #54): toda respuesta con cuerpo
# tiene exactamente las claves message, data y success, en ese orden.
#
# Estas pruebas pasan por la app completa (middleware, routers, manejadores de errores), como
# una petición real, pero sin levantar el servidor: se llama a la app ASGI directamente.
# Usan una BD SQLite en memoria: no tocan dev.db.
# Ejecutar desde la raíz del proyecto:  python -m unittest discover -s tests -v
import asyncio
import json
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

from app.api.schemas.material import MaterialResponse
from app.api.schemas.respuesta import Pagina, Respuesta
from app.core.database import Base, get_db
from app.core.respuestas import construir_paginacion, respuesta_error, respuesta_exitosa
from app.domain.material import Categoria
from app.domain.rol import PermisoRol, Rol
from app.domain.usuario import Usuario
from main import app

CLAVES = ["message", "data", "success"]


def llamar(metodo: str, ruta: str, cuerpo=None, token: str = None, crudo: bytes = None):
    """
    Hace una petición a la app sin servidor (protocolo ASGI) y devuelve
    (código HTTP, encabezados, JSON de la respuesta o None si no tiene cuerpo).
    """
    # Se separa la ruta de los parámetros (?pagina=1...) y se arman el cuerpo y los encabezados
    ruta, _, consulta = ruta.partition("?")
    datos = crudo if crudo is not None else (json.dumps(cuerpo).encode() if cuerpo is not None else b"")
    encabezados = [(b"host", b"prueba"), (b"content-type", b"application/json")]
    if token:
        encabezados.append((b"authorization", f"Bearer {token}".encode()))
    # El "alcance" (scope) es lo que un servidor como uvicorn le pasa a la app en cada petición
    alcance = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
               "method": metodo, "scheme": "http", "path": ruta, "raw_path": ruta.encode(),
               "query_string": consulta.encode(), "root_path": "", "headers": encabezados,
               "client": ("prueba", 1), "server": ("prueba", 80)}

    async def ejecutar():
        """Corre la petición dentro de la app y junta los mensajes que va enviando."""
        mensajes, leido = [], False

        async def recibir():
            """Le entrega a la app el cuerpo de la petición (una sola vez)."""
            nonlocal leido
            if not leido:
                leido = True
                return {"type": "http.request", "body": datos, "more_body": False}
            return {"type": "http.disconnect"}

        async def enviar(mensaje):
            """Guarda cada parte de la respuesta que manda la app."""
            mensajes.append(mensaje)

        await app(alcance, recibir, enviar)
        return mensajes

    # La respuesta llega por partes: primero el código y los encabezados, después el cuerpo
    mensajes = asyncio.run(ejecutar())
    inicio = next(m for m in mensajes if m["type"] == "http.response.start")
    cuerpo_resp = b"".join(m.get("body", b"") for m in mensajes if m["type"] == "http.response.body")
    encabezados_resp = {k.decode().lower(): v.decode() for k, v in inicio["headers"]}
    return inicio["status"], encabezados_resp, (json.loads(cuerpo_resp) if cuerpo_resp else None)


class PruebaFuncionesDelSobre(unittest.TestCase):
    """Las funciones de app/core/respuestas.py, sin pasar por HTTP."""

    def test_exito_tiene_solo_las_tres_claves_en_orden(self):
        """Una respuesta exitosa tiene solo message, data y success, en ese orden."""
        r = respuesta_exitosa({"material_id": "5"}, "Listo.")
        self.assertEqual(list(r), CLAVES)
        self.assertEqual(r, {"message": "Listo.", "data": {"material_id": "5"}, "success": True})

    def test_listado_paginado_va_dentro_de_data(self):
        """En un listado, la lista y la paginación van dentro de data."""
        r = respuesta_exitosa([{"material_id": "5"}], "Consulta.", construir_paginacion(1, 10, 23))
        self.assertEqual(list(r["data"]), ["registros", "paginacion"])
        self.assertEqual(r["data"]["paginacion"],
                         {"pagina": 1, "por_pagina": 10, "total_registros": 23, "total_paginas": 3})

    def test_error_lleva_codigo_y_errores_en_data(self):
        """En un error, data trae el código y la lista de errores (aunque esté vacía)."""
        r = respuesta_error("REC_DUPLICADO", "Ya existe.")
        self.assertEqual(list(r), CLAVES)
        self.assertFalse(r["success"])
        self.assertEqual(r["data"], {"codigo": "REC_DUPLICADO", "errores": []})  # siempre arreglo

    def test_modelo_de_swagger_respeta_el_orden_del_docente(self):
        """El modelo que documenta Swagger respeta el mismo orden de claves."""
        paginado = respuesta_exitosa([], "Consulta.", construir_paginacion(1, 10, 0))
        modelo = Respuesta[Pagina[MaterialResponse]].model_validate(paginado)
        self.assertEqual(list(modelo.model_dump()), CLAVES)


class PruebaFormatoEnLaApi(unittest.TestCase):
    """Peticiones completas a la app, con una BD en memoria en lugar de dev.db."""

    @classmethod
    def setUpClass(cls):
        """
        Una sola vez para todas las pruebas de la clase: BD en memoria con una coordinadora que
        puede crear y consultar materiales, la categoría 4, y su token de acceso ya listo.
        """
        # StaticPool: una sola conexión, así todos los hilos de FastAPI ven la misma BD en memoria
        cls.engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                                   poolclass=StaticPool)
        Base.metadata.create_all(cls.engine)
        with Session(cls.engine) as db:
            rol = Rol(nombre="Coordinador", permisos=[
                PermisoRol(modulo="Materiales", accion="consultar"),
                PermisoRol(modulo="Materiales", accion="crear")])
            db.add_all([rol, Categoria(id=4, nombre="Cementos"),
                        Usuario.registrar("Laura Gómez", "CC", "1098765432", "laura@construpro.co",
                                          "3001234567", "Construpro2026", rol)])
            db.commit()

        def bd_de_prueba():
            """Reemplaza a get_db: cada petición usa la BD en memoria en lugar de dev.db."""
            db = Session(cls.engine)
            try:
                yield db
            finally:
                db.close()

        # Desde aquí toda petición a la app usa la BD en memoria; se inicia sesión una sola vez
        app.dependency_overrides[get_db] = bd_de_prueba
        _, _, login = llamar("POST", "/api/v1/auth/login",
                             {"correo": "laura@construpro.co", "contrasena": "Construpro2026"})
        cls.login = login
        cls.token = login["data"]["token_acceso"]

    @classmethod
    def tearDownClass(cls):
        """Deja la app como estaba (vuelve a usar get_db) y descarta la BD en memoria."""
        app.dependency_overrides.pop(get_db, None)
        cls.engine.dispose()

    def crear_material(self, nombre: str, **extra):
        """Atajo para registrar un material con la sesión de la coordinadora."""
        cuerpo = {"nombre": nombre, "unidad": "bulto", "categoria_id": 4, "precio_referencia": 28500}
        cuerpo.update(extra)
        return llamar("POST", "/api/v1/materiales", cuerpo, token=self.token)

    def verificar_error(self, respuesta, http: int, codigo: str):
        """Revisa la forma de un error: success false y el código del catálogo en data."""
        estado, encabezados, cuerpo = respuesta
        self.assertEqual(estado, http)
        self.assertEqual(list(cuerpo), CLAVES)
        self.assertFalse(cuerpo["success"])
        self.assertEqual(cuerpo["data"]["codigo"], codigo)
        self.assertIsInstance(cuerpo["data"]["errores"], list)
        self.assertIn("x-peticion-id", encabezados)       # el rastreo sigue en el encabezado
        return cuerpo

    # ── Respuestas exitosas (casos 1, 2 y 3 del issue) ─────

    def test_login_exitoso(self):
        """Caso 1: el login responde con el formato nuevo y trae los datos del token."""
        self.assertEqual(list(self.login), CLAVES)
        self.assertTrue(self.login["success"])
        for campo in ("usuario_id", "rol", "token_acceso", "token_renovacion", "expira_en"):
            self.assertIn(campo, self.login["data"])

    def test_registro_exitoso_es_201(self):
        """Caso 3: registrar un material responde 201 con su mensaje y el id como texto."""
        estado, _, cuerpo = self.crear_material("Arena de río")
        self.assertEqual(estado, 201)
        self.assertEqual(list(cuerpo), CLAVES)
        self.assertEqual(cuerpo["message"], "Material registrado correctamente.")
        self.assertIsInstance(cuerpo["data"]["material_id"], str)

    def test_consulta_paginada(self):
        """Caso 2: la consulta paginada trae registros y paginacion dentro de data."""
        for nombre in ("Gravilla 1/2", "Ladrillo tolete", "Varilla 3/8"):
            self.crear_material(nombre)
        estado, _, cuerpo = llamar("GET", "/api/v1/materiales?pagina=1&por_pagina=2", token=self.token)
        self.assertEqual(estado, 200)
        self.assertEqual(list(cuerpo), CLAVES)
        self.assertEqual(len(cuerpo["data"]["registros"]), 2)
        paginacion = cuerpo["data"]["paginacion"]
        self.assertEqual((paginacion["pagina"], paginacion["por_pagina"]), (1, 2))
        self.assertGreaterEqual(paginacion["total_registros"], 3)

    def test_raiz_usa_el_sobre_y_health_no_cambia(self):
        """La ruta / usa el formato nuevo; /health sigue igual a la guía de setup."""
        _, _, raiz = llamar("GET", "/")
        self.assertEqual(list(raiz), CLAVES)
        _, _, salud = llamar("GET", "/health")
        self.assertEqual(list(salud), ["status", "version", "environment"])   # guía de setup

    # ── Errores (casos 4 a 8 del issue) ─────────────────────

    def test_campo_obligatorio_faltante_es_422(self):
        """Caso 4: si falta un campo, 422 con VAL_CAMPO_REQUERIDO y el campo que falta."""
        respuesta = llamar("POST", "/api/v1/materiales",
                           {"nombre": "Cal", "unidad": "bulto", "categoria_id": 4}, token=self.token)
        cuerpo = self.verificar_error(respuesta, 422, "VAL_CAMPO_REQUERIDO")
        self.assertEqual(cuerpo["data"]["errores"][0]["campo"], "precio_referencia")

    def test_registro_duplicado_es_409(self):
        """Caso 5: un material repetido da 409 con REC_DUPLICADO y la regla RN-031."""
        self.crear_material("Cemento blanco")
        cuerpo = self.verificar_error(self.crear_material("Cemento blanco"), 409, "REC_DUPLICADO")
        self.assertEqual(cuerpo["data"]["errores"][0]["regla"], "RN-031")

    def test_sin_token_es_401(self):
        """Caso 6: sin token responde 401 y señala el encabezado Authorization."""
        cuerpo = self.verificar_error(llamar("GET", "/api/v1/materiales"), 401,
                                      "AUT_CREDENCIALES_INVALIDAS")
        self.assertEqual(cuerpo["data"]["errores"][0]["campo"], "Authorization")

    def test_recurso_inexistente_es_404(self):
        """Caso 7: un material que no existe da 404 con REC_NO_ENCONTRADO."""
        self.verificar_error(llamar("GET", "/api/v1/materiales/99999", token=self.token),
                             404, "REC_NO_ENCONTRADO")

    def test_json_mal_formado_es_400(self):
        """Caso 8: un JSON mal escrito da 400 con VAL_FORMATO_INVALIDO."""
        self.verificar_error(llamar("POST", "/api/v1/materiales", crudo=b'{"nombre": "Arena",',
                                    token=self.token), 400, "VAL_FORMATO_INVALIDO")

    def test_ruta_inexistente_y_metodo_no_permitido(self):
        """Una ruta que no existe (404) y un método no permitido (405) también usan el formato."""
        self.verificar_error(llamar("GET", "/api/v1/no-existe"), 404, "REC_NO_ENCONTRADO")
        self.verificar_error(llamar("DELETE", "/api/v1/materiales"), 405, "VAL_FORMATO_INVALIDO")

    def test_error_inesperado_es_500_sin_detalles_tecnicos(self):
        """Un error inesperado da 500 con ERR_INTERNO; el detalle va al log, no al cliente."""
        manejador = app.exception_handlers[Exception]
        peticion = Request({"type": "http", "method": "GET", "path": "/api/v1/materiales",
                            "headers": [], "query_string": b""})
        # Igual que en la app real, el manejador se ejecuta mientras se atiende la excepción
        try:
            raise RuntimeError("detalle interno de la BD")
        except RuntimeError as exc:
            with self.assertLogs("construpro", level="ERROR") as log:   # el detalle va al log
                respuesta = asyncio.run(manejador(peticion, exc))
        self.assertIn("detalle interno de la BD", "\n".join(log.output))
        cuerpo = json.loads(respuesta.body)
        self.assertEqual(respuesta.status_code, 500)
        self.assertEqual(list(cuerpo), CLAVES)
        self.assertEqual(cuerpo["data"]["codigo"], "ERR_INTERNO")
        self.assertNotIn("detalle interno", respuesta.body.decode())

    # ── Documentación (Swagger) ─────────────────────────────

    def test_ejemplos_de_error_de_swagger_usan_el_formato_nuevo(self):
        """Todos los ejemplos de error que muestra Swagger usan el formato nuevo."""
        ejemplos = [r["content"]["application/json"]["example"]
                    for ruta in app.openapi()["paths"].values()
                    for operacion in ruta.values()
                    for r in operacion.get("responses", {}).values()
                    if "example" in r.get("content", {}).get("application/json", {})]
        self.assertGreater(len(ejemplos), 0)
        for ejemplo in ejemplos:
            self.assertEqual(list(ejemplo), CLAVES)
            self.assertFalse(ejemplo["success"])


if __name__ == "__main__":
    unittest.main()
