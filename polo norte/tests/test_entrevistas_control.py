import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services import entrevistas_control as control

AHORA = datetime(2026, 12, 12, 15, 0, tzinfo=timezone.utc)


class TestEstadoEfectivo(unittest.TestCase):

    def test_por_defecto_abierto(self):
        estado = control.estado_por_defecto()
        self.assertTrue(control.estado_efectivo(estado, AHORA)["abiertas"])

    def test_cerrado_con_fecha_futura_sigue_cerrado(self):
        estado = {"abiertas": False, "hasta": AHORA + timedelta(days=7)}
        efectivo = control.estado_efectivo(estado, AHORA)
        self.assertFalse(efectivo["abiertas"])
        self.assertFalse(efectivo["reapertura_automatica"])

    def test_cierre_vencido_cuenta_como_abierto(self):
        estado = {"abiertas": False, "hasta": AHORA - timedelta(minutes=1)}
        efectivo = control.estado_efectivo(estado, AHORA)
        self.assertTrue(efectivo["abiertas"])
        self.assertTrue(efectivo["reapertura_automatica"])

    def test_cerrado_sin_fecha_sigue_cerrado(self):
        estado = {"abiertas": False, "hasta": None}
        efectivo = control.estado_efectivo(estado, AHORA)
        self.assertFalse(efectivo["abiertas"])
        self.assertFalse(efectivo["reapertura_automatica"])

    def test_acepta_iso_con_z(self):
        estado = {"abiertas": False, "hasta": "2026-12-19T15:00:00Z"}
        efectivo = control.estado_efectivo(estado, AHORA)
        self.assertEqual(efectivo["hasta"], datetime(2026, 12, 19, 15, tzinfo=timezone.utc))

    def test_necesita_reapertura(self):
        self.assertTrue(control.necesita_reapertura(
            {"abiertas": False, "hasta": AHORA - timedelta(seconds=1)}, AHORA
        ))
        self.assertFalse(control.necesita_reapertura(
            {"abiertas": False, "hasta": AHORA + timedelta(seconds=1)}, AHORA
        ))


class TestNormalizar(unittest.TestCase):

    def test_json_string(self):
        estado = control.normalizar_estado(
            json.dumps({"abiertas": False, "hasta": "2026-12-19T00:00:00Z",
                        "motivo": "vacaciones", "actualizado_por": "admin"})
        )
        self.assertFalse(estado["abiertas"])
        self.assertEqual(estado["motivo"], "vacaciones")
        self.assertEqual(estado["actualizado_por"], "admin")
        self.assertIsNotNone(estado["hasta"])

    def test_json_invalido_devuelve_default(self):
        self.assertEqual(control.normalizar_estado("{no es json"), control.estado_por_defecto())

    def test_fecha_invalida_queda_none(self):
        estado = control.normalizar_estado({"abiertas": False, "hasta": "mañana"})
        self.assertIsNone(estado["hasta"])


class TestPersistencia(unittest.TestCase):

    def setUp(self):
        control._cache_estado = control.estado_por_defecto()

    def test_cargar_estado_desde_config(self):
        with patch.object(control.config_db, "cargar_global_clave",
                          return_value='{"abiertas": false, "hasta": null}'):
            estado = control.cargar_estado()
        self.assertFalse(estado["abiertas"])

    def test_cargar_estado_error_devuelve_default(self):
        with patch.object(control.config_db, "cargar_global_clave",
                          side_effect=RuntimeError("sin db")):
            estado = control.cargar_estado()
        self.assertTrue(estado["abiertas"])

    def test_guardar_estado_serializa(self):
        with patch.object(control.config_db, "guardar_global_clave") as guardar:
            estado = control.guardar_estado(
                abiertas=False, hasta=AHORA + timedelta(days=7),
                motivo="pausa", actualizado_por="admin-1",
            )
        guardar.assert_called_once()
        clave, valor = guardar.call_args.args
        self.assertEqual(clave, control.CLAVE_ESTADO)
        datos = json.loads(valor)
        self.assertFalse(datos["abiertas"])
        self.assertEqual(datos["motivo"], "pausa")
        self.assertEqual(datos["actualizado_por"], "admin-1")
        self.assertIsNotNone(datos["hasta"])
        self.assertFalse(estado["abiertas"])

    def test_abrir_descarta_la_fecha(self):
        with patch.object(control.config_db, "guardar_global_clave") as guardar:
            control.abrir_entrevistas(actualizado_por="admin-1")
        datos = json.loads(guardar.call_args.args[1])
        self.assertTrue(datos["abiertas"])
        self.assertIsNone(datos["hasta"])

    def test_cerrar_sin_fecha(self):
        with patch.object(control.config_db, "guardar_global_clave") as guardar:
            control.cerrar_entrevistas(actualizado_por="admin-1")
        datos = json.loads(guardar.call_args.args[1])
        self.assertFalse(datos["abiertas"])
        self.assertIsNone(datos["hasta"])


class TestDuraciones(unittest.TestCase):

    def test_hasta_desde_ahora(self):
        hasta = control.hasta_desde_ahora(dias=7, ahora=AHORA)
        self.assertEqual(hasta, AHORA + timedelta(days=7))

    def test_horas_y_minutos(self):
        hasta = control.hasta_desde_ahora(horas=24, minutos=30, ahora=AHORA)
        self.assertEqual(hasta, AHORA + timedelta(hours=24, minutes=30))


class TestCache(unittest.TestCase):

    def setUp(self):
        control._cache_estado = control.estado_por_defecto()

    def test_actual_arranca_abierto(self):
        self.assertTrue(control.estado_actual()["abiertas"])

    def test_guardar_actualiza_cache(self):
        with patch.object(control.config_db, "guardar_global_clave"):
            control.cerrar_entrevistas()
        self.assertFalse(control.estado_actual()["abiertas"])

    def test_refrescar_lee_de_db(self):
        with patch.object(control.config_db, "cargar_global_clave",
                          return_value='{"abiertas": false}'):
            control.refrescar_cache()
        self.assertFalse(control.estado_actual()["abiertas"])


class TestMensajes(unittest.TestCase):

    def test_cierre_con_fecha_es_natural_y_motivador(self):
        estado = {"abiertas": False, "hasta": AHORA + timedelta(days=7)}
        texto = control.mensaje_cierre(estado)
        self.assertIn("<t:", texto)
        self.assertIn("pausa", texto)
        self.assertIn("puertas abiertas", texto)
        self.assertNotIn("indefinid", texto.lower())

    def test_cierre_sin_fecha_no_dice_indefinido(self):
        texto = control.mensaje_cierre({"abiertas": False, "hasta": None})
        self.assertIn("hasta que las volvamos a abrir", texto)
        self.assertNotIn("indefinid", texto.lower())

    def test_reapertura(self):
        texto = control.mensaje_reapertura()
        self.assertIn("Volvieron las entrevistas", texto)
        self.assertIn("1307603406596214804", texto)
        self.assertNotIn("1381196984324456458", texto)

    def test_estado_abierto(self):
        texto = control.mensaje_estado(control.estado_por_defecto())
        self.assertIn("están abiertas", texto)
        self.assertIn("1307603406596214804", texto)

    def test_estado_cerrado_usa_aviso_de_cierre(self):
        texto = control.mensaje_estado({"abiertas": False, "hasta": None})
        self.assertIn("pausa", texto)

    def test_confirmacion_cierre_con_fecha(self):
        texto = control.confirmacion_cierre(
            {"abiertas": False, "hasta": AHORA + timedelta(days=7)}
        )
        self.assertIn("hasta el <t:", texto)

    def test_confirmacion_cierre_sin_fecha(self):
        texto = control.confirmacion_cierre({"abiertas": False, "hasta": None})
        self.assertIn("hasta que las volvamos a abrir", texto)

    def test_confirmacion_apertura(self):
        self.assertIn("abiertas", control.confirmacion_apertura())


if __name__ == "__main__":
    unittest.main()
