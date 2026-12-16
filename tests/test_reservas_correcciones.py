"""Pruebas de regresión de las correcciones ISO 27000 en Reservas (RF-02) y Retiro Rápido (RF-01)."""
import io
import os
import re
import secrets
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch
from urllib.parse import quote
from werkzeug.security import generate_password_hash

import ventas

_module_dir = tempfile.TemporaryDirectory()
ventas.DB_PATH = os.path.join(_module_dir.name, "import.db")
import app as app_module


class CorreccionesReservasTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        ventas.DB_PATH = os.path.join(self.tempdir.name, "kingtoys.db")
        self.app = app_module.create_app({"TESTING": True, "SECRET_KEY": "test-secret"})
        self.app.instance_path = os.path.join(self.tempdir.name, "instance")
        self.client = self.app.test_client()
        identificador = "sesion-de-prueba"
        conn = ventas.conectar()
        try:
            conn.execute("INSERT INTO sesion_vendedor (identificador) VALUES (?)", (identificador,))
            conn.commit()
        finally:
            conn.close()
        with self.client.session_transaction() as session:
            session["vendedor"] = "vendedor-test"
            session["identificador_sesion"] = identificador
            session["csrf_token"] = "token-test"

    def tearDown(self):
        self.tempdir.cleanup()

    def reservar(self, nombre="comprobante.pdf", instagram="@cliente", contenido=b"%PDF-1.4 unico-1"):
        return self.client.post(
            "/reservas",
            data={
                "csrf_token": "token-test",
                "usuario_instagram": instagram,
                "cant_1": "1",
                "comprobante": (io.BytesIO(contenido), nombre),
            },
            content_type="multipart/form-data",
        )

    def consultar(self, sql, *params):
        with closing(ventas.conectar()) as conn:
            return conn.execute(sql, params).fetchall()

    def post(self, ruta, **datos):
        return self.client.post(ruta, data={"csrf_token": "token-test", **datos})

    def cliente_con_login(self, usuario="vendedor-cp", clave=None):
        if clave is None:
            clave = secrets.token_urlsafe(24)
        cliente = self.app.test_client()
        pagina = cliente.get("/login")
        self.assertEqual(pagina.status_code, 200)
        self.assertIsNone(cliente.get_cookie("session"))
        coincidencia = re.search(
            r'name="csrf_token" value="([^"]+)"', pagina.get_data(as_text=True)
        )
        self.assertIsNotNone(coincidencia)
        csrf = coincidencia.group(1)
        respuesta = cliente.post(
            "/login",
            data={"csrf_token": csrf, "username": usuario, "password": clave},
            follow_redirects=False,
        )
        return cliente, respuesta

    # CP-04: las credenciales válidas crean una sesión autenticada.
    def test_cp04_credenciales_validas(self):
        clave = secrets.token_urlsafe(24)
        with patch.dict(os.environ, {
            "KINGTOYS_USERNAME": "vendedor-cp",
            "KINGTOYS_PASSWORD_HASH": generate_password_hash(clave),
        }):
            cliente, respuesta = self.cliente_con_login(clave=clave)
        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(cliente.get("/caja").status_code, 200)

    def test_login_rechaza_token_csrf_falso(self):
        cliente = self.app.test_client()
        self.assertEqual(cliente.get("/login").status_code, 200)
        respuesta = cliente.post(
            "/login",
            data={"csrf_token": "token-falso", "username": "vendedor-cp", "password": "x"},
        )
        self.assertEqual(respuesta.status_code, 400)

    # CP-05: contraseña incorrecta e intentos de inyección no autentican ni alteran la BD.
    def test_cp05_clave_erronea_e_inyeccion_sql(self):
        payload = "' OR '1'='1' --"
        clave_valida = secrets.token_urlsafe(24)
        clave_incorrecta = secrets.token_urlsafe(24)
        hash_valido = generate_password_hash(clave_valida)
        with patch.dict(os.environ, {
            "KINGTOYS_USERNAME": "vendedor-cp",
            "KINGTOYS_PASSWORD_HASH": hash_valido,
        }):
            for usuario, clave in (("vendedor-cp", clave_incorrecta), (payload, payload)):
                cliente, respuesta = self.cliente_con_login(usuario, clave)
                self.assertEqual(respuesta.status_code, 200)
                with cliente.session_transaction() as datos_sesion:
                    self.assertNotIn("vendedor", datos_sesion)
                self.assertEqual(cliente.get("/caja").status_code, 302)

            cliente, respuesta = self.cliente_con_login(clave=clave_valida)
            self.assertEqual(respuesta.status_code, 302)
            retiro = cliente.get("/retiro-rapido?q=" + quote(payload))
            cuadre = cliente.get("/cuadre?fecha=" + quote(payload))
            busqueda = cliente.get("/buscar?q=" + quote(payload))
            self.assertEqual(retiro.status_code, 400)
            self.assertNotIn("OperationalError", retiro.get_data(as_text=True))
            self.assertEqual(cuadre.status_code, 200)
            self.assertIn("no es válida", cuadre.get_data(as_text=True))
            self.assertEqual(busqueda.status_code, 200)
            self.assertNotIn("OperationalError", busqueda.get_data(as_text=True))
        self.assertEqual(self.consultar("SELECT COUNT(*) FROM venta")[0][0], 0)

    def test_busqueda_usa_texto_literal_y_rechaza_termino_vacio(self):
        literal = self.client.get("/buscar?q=" + quote("%%%"))
        self.assertEqual(literal.status_code, 200)
        self.assertIn("0 producto(s) y 0 reserva(s) encontrada(s)", literal.get_data(as_text=True))
        vacia = self.client.get("/buscar?q=@@@")
        self.assertEqual(vacia.status_code, 200)
        self.assertIn("Búsqueda no válida", vacia.get_data(as_text=True))

    # CP-06: rutas protegidas rechazan sesiones anónimas y cookies copiadas tras logout.
    def test_cp06_sin_sesion_y_sesion_cerrada(self):
        anonimo = self.app.test_client()
        rutas_get = ("/", "/buscar?q=test", "/inventario", "/caja", "/cuadre",
                     "/reservas", "/retiro-rapido", "/reservas/1/comprobante")
        for ruta in rutas_get:
            respuesta = anonimo.get(ruta)
            self.assertEqual(respuesta.status_code, 302, ruta)
            self.assertIn("/login", respuesta.headers["Location"])

        clave = secrets.token_urlsafe(24)
        with patch.dict(os.environ, {
            "KINGTOYS_USERNAME": "vendedor-cp",
            "KINGTOYS_PASSWORD_HASH": generate_password_hash(clave),
        }):
            cliente, login = self.cliente_con_login(clave=clave)
        self.assertEqual(login.status_code, 302)
        cookie_copiada = cliente.get_cookie("session").value
        with cliente.session_transaction() as datos_sesion:
            csrf = datos_sesion["csrf_token"]
        self.assertEqual(cliente.post("/logout", data={"csrf_token": csrf}).status_code, 302)

        cliente_replay = self.app.test_client()
        cliente_replay.set_cookie("session", cookie_copiada)
        for ruta in ("/", "/caja", "/cuadre", "/reservas", "/retiro-rapido"):
            respuesta = cliente_replay.get(ruta)
            self.assertEqual(respuesta.status_code, 302, ruta)
            self.assertIn("/login", respuesta.headers["Location"])

    # CP-R01 · Validación: extensión detectada aunque el nombre no tenga letras latinas
    def test_acepta_pdf_con_nombre_no_latino(self):
        for i, nombre in enumerate(["日本語.pdf", "комп.pdf", "transferencia ñandú.PDF"]):
            r = self.reservar(nombre, instagram=f"cliente{i}", contenido=b"%PDF-1.4 nombre-" + str(i).encode())
            self.assertEqual(r.status_code, 302, nombre)
        self.assertEqual(len(self.consultar("SELECT 1 FROM reserva")), 3)

    # CP-R02 · Integridad: un mismo comprobante no puede respaldar dos reservas
    def test_rechaza_comprobante_duplicado(self):
        self.assertEqual(self.reservar(instagram="@uno").status_code, 302)
        r = self.reservar(instagram="@dos")
        self.assertEqual(r.status_code, 400)
        self.assertIn("ya fue utilizado", r.get_data(as_text=True))
        self.assertEqual(len(self.consultar("SELECT 1 FROM reserva")), 1)
        self.assertEqual(self.consultar("SELECT stock_disponible FROM producto WHERE id_producto = 1")[0][0], 11)

    # CP-R03 · Integridad: si la reserva fue rechazada, el comprobante deja de estar bloqueado
    def test_comprobante_de_reserva_rechazada_puede_reutilizarse(self):
        self.reservar(instagram="@uno")
        id_reserva = self.consultar("SELECT id_reserva FROM reserva")[0][0]
        self.post(f"/reservas/{id_reserva}/validar", accion="rechazar")
        self.assertEqual(self.reservar(instagram="@dos").status_code, 302)

    # CP-R04 · Trazabilidad: el retiro registra qué vendedor entregó
    def test_retiro_registra_vendedor(self):
        self.reservar()
        id_reserva = self.consultar("SELECT id_reserva FROM reserva")[0][0]
        self.post(f"/reservas/{id_reserva}/validar", accion="aprobar")
        self.post(f"/retiro-rapido/{id_reserva}/completar")
        fila = self.consultar("SELECT estado, retirada_por FROM reserva")[0]
        self.assertEqual((fila["estado"], fila["retirada_por"]), ("retirada", "vendedor-test"))

    # CP-R05 · Trazabilidad: las acciones quedan en el registro de auditoría
    def test_acciones_quedan_en_registro_de_auditoria(self):
        with self.assertLogs("kingtoys.auditoria", level="INFO") as log:
            self.reservar()
            id_reserva = self.consultar("SELECT id_reserva FROM reserva")[0][0]
            self.post(f"/reservas/{id_reserva}/validar", accion="aprobar")
            self.post(f"/retiro-rapido/{id_reserva}/completar")
        texto = "\n".join(log.output)
        for evento in ("reserva_creada", "transferencia_aprobar", "retiro_completado"):
            self.assertIn(evento, texto)
        self.assertIn("vendedor-test", texto)

    # CP-R06 · Control de estado: no se entrega una reserva pendiente ni dos veces
    def test_no_se_retira_reserva_pendiente_ni_dos_veces(self):
        self.reservar()
        id_reserva = self.consultar("SELECT id_reserva FROM reserva")[0][0]
        self.post(f"/retiro-rapido/{id_reserva}/completar")
        self.assertEqual(self.consultar("SELECT estado FROM reserva")[0][0], "pendiente_validacion")
        self.post(f"/reservas/{id_reserva}/validar", accion="aprobar")
        self.post(f"/retiro-rapido/{id_reserva}/completar")
        primera = self.consultar("SELECT fecha_retiro, retirada_por FROM reserva")[0]
        self.post(f"/retiro-rapido/{id_reserva}/completar")
        self.assertEqual(tuple(self.consultar("SELECT fecha_retiro, retirada_por FROM reserva")[0]), tuple(primera))

    # CP-R07 · Seguridad básica: sin sesión no se accede ni se modifica nada
    def test_sin_sesion_redirige_a_login(self):
        anonimo = self.app.test_client()
        for metodo, ruta in (("get", "/retiro-rapido"), ("get", "/reservas"), ("get", "/reservas/1/comprobante"),
                             ("post", "/reservas/1/validar"), ("post", "/retiro-rapido/1/completar")):
            r = getattr(anonimo, metodo)(ruta)
            self.assertEqual(r.status_code, 302, ruta)
            self.assertIn("/login", r.headers["Location"])

    def test_logout_revoca_cookie_copiada(self):
        cookie_copiada = self.client.get_cookie("session").value
        logout = self.client.post("/logout", data={"csrf_token": "token-test"})
        self.assertEqual(logout.status_code, 302)
        anonimo = self.app.test_client()
        anonimo.set_cookie("session", cookie_copiada)
        response = anonimo.get("/caja")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

    # CP-R08 · Integridad: una BD creada con la versión anterior se actualiza sin perder datos
    def test_migracion_de_bd_existente(self):
        ruta = os.path.join(self.tempdir.name, "antigua.db")
        with closing(sqlite3.connect(ruta)) as conn:
            conn.executescript(
                """CREATE TABLE producto (id_producto INTEGER PRIMARY KEY AUTOINCREMENT, nombre TEXT NOT NULL UNIQUE,
                   precio INTEGER NOT NULL, stock_disponible INTEGER NOT NULL DEFAULT 0, categoria TEXT);
                   CREATE TABLE venta (id_venta INTEGER PRIMARY KEY AUTOINCREMENT, fecha TEXT NOT NULL,
                   monto_total INTEGER NOT NULL, metodo_pago TEXT NOT NULL, id_vendedor INTEGER);
                   CREATE TABLE reserva (id_reserva INTEGER PRIMARY KEY AUTOINCREMENT, codigo TEXT NOT NULL UNIQUE,
                   usuario_instagram TEXT NOT NULL, fecha TEXT NOT NULL, monto_total INTEGER NOT NULL,
                   comprobante_archivo TEXT NOT NULL, estado TEXT NOT NULL DEFAULT 'pendiente_validacion',
                   validada_por TEXT, fecha_validacion TEXT, fecha_retiro TEXT, id_venta INTEGER UNIQUE);
                   INSERT INTO reserva (codigo, usuario_instagram, fecha, monto_total, comprobante_archivo)
                   VALUES ('RSV-ANTIGUA', 'viejo', '2026-01-01 10:00:00', 1000, 'x.pdf');"""
            )
        ventas.DB_PATH = ruta
        ventas.inicializar_bd()
        ventas.inicializar_bd()  # idempotente
        with closing(ventas.conectar()) as conn:
            columnas = {c["name"] for c in conn.execute("PRAGMA table_info(reserva)")}
            self.assertTrue({"comprobante_hash", "retirada_por"} <= columnas)
            self.assertEqual(conn.execute("SELECT codigo FROM reserva").fetchone()[0], "RSV-ANTIGUA")


if __name__ == "__main__":
    unittest.main()
