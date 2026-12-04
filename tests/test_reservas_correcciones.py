"""Pruebas de regresión de las correcciones ISO 27000 en Reservas (RF-02) y Retiro Rápido (RF-01)."""
import io
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing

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
        with self.client.session_transaction() as session:
            session["vendedor"] = "vendedor-test"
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
