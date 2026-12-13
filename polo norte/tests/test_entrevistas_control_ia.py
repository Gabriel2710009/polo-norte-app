import asyncio
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services import entrevistas_control_ia as control_ia

AHORA = datetime(2026, 12, 12, 15, 0, tzinfo=timezone.utc)
CONFIG = {"model": "test", "nvidia_endpoint": "http://test"}


class TestValidarOrden(unittest.TestCase):

    def test_cierre_con_dias(self):
        orden = control_ia.validar_orden(
            {"accion": "cerrar", "dias": 7}, AHORA
        )
        self.assertEqual(orden["accion"], "cerrar")
        self.assertEqual(orden["hasta"], AHORA + timedelta(days=7))

    def test_cierre_con_horas(self):
        orden = control_ia.validar_orden(
            {"accion": "cerrar", "horas": 24, "minutos": 30}, AHORA
        )
        self.assertEqual(orden["hasta"], AHORA + timedelta(hours=24, minutes=30))

    def test_cierre_con_fecha_explicita(self):
        orden = control_ia.validar_orden(
            {"accion": "cerrar", "hasta_fecha": "2026-12-20"}, AHORA
        )
        self.assertEqual(
            orden["hasta"], datetime(2026, 12, 21, 2, 59, 59, tzinfo=timezone.utc)
        )

    def test_fecha_pasada_se_ignora(self):
        orden = control_ia.validar_orden(
            {"accion": "cerrar", "hasta_fecha": "2026-01-01", "dias": 3}, AHORA
        )
        self.assertEqual(orden["hasta"], AHORA + timedelta(days=3))

    def test_fecha_sin_hora_vence_al_final_del_dia_argentino(self):
        orden = control_ia.validar_orden(
            {"accion": "cerrar", "hasta_fecha": "2026-12-20"}, AHORA
        )
        # 20/12 23:59:59 en UTC-3 == 21/12 02:59:59 UTC
        self.assertEqual(
            orden["hasta"], datetime(2026, 12, 21, 2, 59, 59, tzinfo=timezone.utc)
        )

    def test_fecha_en_formato_local(self):
        orden = control_ia.validar_orden(
            {"accion": "cerrar", "hasta_fecha": "20/12/2026"}, AHORA
        )
        self.assertEqual(
            orden["hasta"], datetime(2026, 12, 21, 2, 59, 59, tzinfo=timezone.utc)
        )

    def test_cierre_sin_plazo(self):
        orden = control_ia.validar_orden({"accion": "cerrar"}, AHORA)
        self.assertIsNone(orden["hasta"])

    def test_plazo_se_acota_a_un_anio(self):
        orden = control_ia.validar_orden(
            {"accion": "cerrar", "dias": 9999}, AHORA
        )
        self.assertEqual(orden["hasta"], AHORA + timedelta(days=control_ia.MAX_DIAS))

    def test_abrir_ignora_la_fecha(self):
        orden = control_ia.validar_orden(
            {"accion": "abrir", "dias": 7}, AHORA
        )
        self.assertEqual(orden["accion"], "abrir")
        self.assertIsNone(orden["hasta"])

    def test_accion_desconocida_es_ninguna(self):
        self.assertEqual(
            control_ia.validar_orden({"accion": "borrar_todo"}, AHORA)["accion"],
            "ninguna",
        )

    def test_no_dict(self):
        self.assertEqual(control_ia.validar_orden(None, AHORA)["accion"], "ninguna")

    def test_recorta_motivo_y_reply(self):
        orden = control_ia.validar_orden(
            {"accion": "ninguna", "motivo": "x" * 500, "reply": "y" * 900}, AHORA
        )
        self.assertEqual(len(orden["motivo"]), 200)
        self.assertEqual(len(orden["reply"]), 500)


class TestInterpretar(unittest.TestCase):

    def test_proveedor_no_disponible(self):
        with patch.object(control_ia.provider, "disponible", return_value=False):
            res = asyncio.run(control_ia.interpretar("hola", {}, CONFIG, AHORA))
        self.assertFalse(res["ok"])

    def test_ia_responde_orden_valida(self):
        respuesta = {
            "ok": True,
            "data": {"accion": "cerrar", "dias": 7, "reply": "listo"},
        }
        with patch.object(control_ia.provider, "disponible", return_value=True), \
             patch.object(control_ia.provider, "chat_json",
                          AsyncMock(return_value=respuesta)) as chat:
            res = asyncio.run(
                control_ia.interpretar("cerra 7 dias", {"abiertas": True}, CONFIG, AHORA)
            )
        self.assertTrue(res["ok"])
        self.assertEqual(res["orden"]["hasta"], AHORA + timedelta(days=7))
        chat.assert_awaited_once()

    def test_ia_falla(self):
        fallo = {"ok": False, "data": None, "error": "timeout"}
        with patch.object(control_ia.provider, "disponible", return_value=True), \
             patch.object(control_ia.provider, "chat_json",
                          AsyncMock(return_value=fallo)) as chat:
            res = asyncio.run(control_ia.interpretar("hola", {}, CONFIG, AHORA))
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "timeout")
        self.assertEqual(chat.await_count, 2)

    def test_reintenta_y_logra_la_orden(self):
        fallo = {"ok": False, "data": None, "error": "RESPUESTA_SIN_JSON"}
        exito = {"ok": True, "data": {"accion": "abrir"}, "error": None}
        with patch.object(control_ia.provider, "disponible", return_value=True), \
             patch.object(control_ia.provider, "chat_json",
                          AsyncMock(side_effect=[fallo, exito])) as chat:
            res = asyncio.run(control_ia.interpretar("abrí", {}, CONFIG, AHORA))
        self.assertTrue(res["ok"])
        self.assertEqual(res["orden"]["accion"], "abrir")
        self.assertEqual(chat.await_count, 2)

    def test_red_determinista_corrige_ia_que_no_entiende(self):
        respuesta = {
            "ok": True,
            "data": {"accion": "ninguna", "reply": "no sé"},
        }
        with patch.object(control_ia.provider, "disponible", return_value=True), \
             patch.object(control_ia.provider, "chat_json",
                          AsyncMock(return_value=respuesta)):
            res = asyncio.run(control_ia.interpretar(
                "Las postulaciones están cerradas hasta mañana.", {}, CONFIG, AHORA
            ))
        self.assertTrue(res["ok"])
        self.assertEqual(res["orden"]["accion"], "cerrar")
        self.assertEqual(
            res["orden"]["hasta"],
            datetime(2026, 12, 14, 2, 59, 59, tzinfo=timezone.utc),
        )

    def test_sin_ia_igual_entiende_frase_clara(self):
        fallo = {"ok": False, "data": None, "error": "RESPUESTA_SIN_JSON"}
        with patch.object(control_ia.provider, "disponible", return_value=True), \
             patch.object(control_ia.provider, "chat_json",
                          AsyncMock(return_value=fallo)):
            res = asyncio.run(control_ia.interpretar(
                "abrí las entrevistas", {}, CONFIG, AHORA
            ))
        self.assertTrue(res["ok"])
        self.assertEqual(res["orden"]["accion"], "abrir")


class TestInterpretarLocal(unittest.TestCase):

    def test_afirmacion_de_cierre(self):
        orden = control_ia.interpretar_local(
            "Las postulaciones están cerradas hasta mañana.", AHORA
        )
        self.assertEqual(orden["accion"], "cerrar")
        self.assertEqual(
            orden["hasta"],
            datetime(2026, 12, 14, 2, 59, 59, tzinfo=timezone.utc),
        )

    def test_orden_de_cierre(self):
        orden = control_ia.interpretar_local(
            "Cerrar las entrevistas hasta mañana.", AHORA
        )
        self.assertEqual(orden["accion"], "cerrar")
        self.assertIsNotNone(orden["hasta"])

    def test_orden_de_apertura(self):
        self.assertEqual(
            control_ia.interpretar_local("abrí las entrevistas", AHORA)["accion"],
            "abrir",
        )

    def test_consulta(self):
        self.assertEqual(
            control_ia.interpretar_local("¿cómo están las entrevistas?", AHORA)["accion"],
            "consultar",
        )

    def test_pregunta_por_estado_no_abre(self):
        self.assertEqual(
            control_ia.interpretar_local("¿están abiertas las entrevistas?", AHORA)["accion"],
            "consultar",
        )

    def test_cierre_por_dias(self):
        orden = control_ia.interpretar_local("cerrá las entrevistas 7 días", AHORA)
        self.assertEqual(orden["hasta"], AHORA + timedelta(days=7))

    def test_cierre_una_semana(self):
        orden = control_ia.interpretar_local("cerrá las postulaciones una semana", AHORA)
        self.assertEqual(orden["hasta"], AHORA + timedelta(days=7))

    def test_negacion_no_actua(self):
        self.assertIsNone(
            control_ia.interpretar_local("no cierres las entrevistas", AHORA)
        )

    def test_sin_tema_no_actua(self):
        self.assertIsNone(control_ia.interpretar_local("cerrá el ticket", AHORA))


if __name__ == "__main__":
    unittest.main()
