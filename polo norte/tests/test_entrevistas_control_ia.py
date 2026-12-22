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
            orden["hasta"], datetime(2026, 12, 20, 3, 0, 0, tzinfo=timezone.utc)
        )

    def test_fecha_pasada_se_ignora(self):
        orden = control_ia.validar_orden(
            {"accion": "cerrar", "hasta_fecha": "2026-01-01", "dias": 3}, AHORA
        )
        self.assertEqual(orden["hasta"], AHORA + timedelta(days=3))

    def test_fecha_sin_hora_es_el_inicio_del_dia_argentino(self):
        orden = control_ia.validar_orden(
            {"accion": "cerrar", "hasta_fecha": "2026-12-20"}, AHORA
        )
        # 20/12 00:00 en UTC-3 == 20/12 03:00 UTC
        self.assertEqual(
            orden["hasta"], datetime(2026, 12, 20, 3, 0, 0, tzinfo=timezone.utc)
        )

    def test_fecha_en_formato_local(self):
        orden = control_ia.validar_orden(
            {"accion": "cerrar", "hasta_fecha": "20/12/2026"}, AHORA
        )
        self.assertEqual(
            orden["hasta"], datetime(2026, 12, 20, 3, 0, 0, tzinfo=timezone.utc)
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
            datetime(2026, 12, 13, 3, 0, 0, tzinfo=timezone.utc),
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
            datetime(2026, 12, 13, 3, 0, 0, tzinfo=timezone.utc),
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

    def test_mensaje_real_de_cierre(self):
        orden = control_ia.interpretar_local(
            "Postulaciones cerradas, no abran más tickets "
            "<@&1306131425304514611>",
            AHORA,
        )
        self.assertEqual(orden["accion"], "cerrar")
        self.assertIsNone(orden["hasta"])

    def test_no_abran_mantiene_cerrado(self):
        orden = control_ia.interpretar_local(
            "no abran las entrevistas todavía", AHORA
        )
        self.assertEqual(orden["accion"], "cerrar")

    def test_red_local_prioriza_cierre_explicito_sobre_ia(self):
        respuesta = {
            "ok": True,
            "data": {"accion": "abrir", "reply": "abro"},
        }
        with patch.object(control_ia.provider, "disponible", return_value=True), \
             patch.object(control_ia.provider, "chat_json",
                          AsyncMock(return_value=respuesta)):
            res = asyncio.run(control_ia.interpretar(
                "Postulaciones cerradas, no abran más tickets", {}, CONFIG, AHORA
            ))
        self.assertTrue(res["ok"])
        self.assertEqual(res["orden"]["accion"], "cerrar")

    def test_singular_postulacion(self):
        self.assertEqual(
            control_ia.interpretar_local(
                "postulación abierta para 3 personas", AHORA
            )["accion"],
            "abrir",
        )

    def test_tickets_en_contexto_de_anuncios(self):
        orden = control_ia.interpretar_local(
            "No abran más tickets, por favor.", AHORA, contexto_anuncios=True
        )
        self.assertEqual(orden["accion"], "cerrar")

    def test_cupos_en_contexto_de_anuncios_abre(self):
        for texto in (
            "Cupo para 1 Trabajador",
            "todavía tenemos cupos",
            "2 vacantes disponibles",
        ):
            orden = control_ia.interpretar_local(
                texto, AHORA, contexto_anuncios=True
            )
            self.assertEqual(orden["accion"], "abrir", texto)

    def test_cupos_fuera_de_anuncios_no_actua(self):
        self.assertIsNone(
            control_ia.interpretar_local("2 vacantes disponibles", AHORA)
        )

    def test_condicional_no_cambia_estado(self):
        self.assertIsNone(control_ia.interpretar_local(
            "LAS POSTULACIONES SOLO SE ACEPTAN CUANDO ESTÁN ABIERTAS", AHORA
        ))

    def test_apertura_programada_con_fecha_explicita(self):
        orden = control_ia.interpretar_local(
            "Las postulaciones abrirán el lunes 14 de diciembre", AHORA
        )
        self.assertEqual(orden["accion"], "cerrar")
        # Lunes 14/12 00:00 en UTC-3 == 14/12 03:00 UTC.
        self.assertEqual(
            orden["hasta"],
            datetime(2026, 12, 14, 3, 0, 0, tzinfo=timezone.utc),
        )

    def test_apertura_programada_por_dia_de_semana(self):
        orden = control_ia.interpretar_local("las entrevistas abren el lunes", AHORA)
        self.assertEqual(orden["accion"], "cerrar")
        self.assertEqual(
            orden["hasta"],
            datetime(2026, 12, 14, 3, 0, 0, tzinfo=timezone.utc),
        )

    def test_apertura_programada_manana(self):
        orden = control_ia.interpretar_local("las entrevistas abrirán mañana", AHORA)
        self.assertEqual(orden["accion"], "cerrar")
        self.assertEqual(
            orden["hasta"],
            datetime(2026, 12, 13, 3, 0, 0, tzinfo=timezone.utc),
        )

    def test_hora_espanola_se_respeta(self):
        orden = control_ia.interpretar_local(
            "las postulaciones abrirán el lunes 14 de diciembre a las 20:00 "
            "hora española",
            AHORA,
        )
        self.assertEqual(orden["accion"], "cerrar")
        # 14/12 20:00 CET (+01:00) == 14/12 19:00 UTC.
        self.assertEqual(
            orden["hasta"],
            datetime(2026, 12, 14, 19, 0, 0, tzinfo=timezone.utc),
        )

    def test_hora_sin_zona_usa_argentina(self):
        orden = control_ia.interpretar_local(
            "las postulaciones abrirán el lunes 14 a las 20:00", AHORA
        )
        # 14/12 20:00 UTC-3 == 14/12 23:00 UTC.
        self.assertEqual(
            orden["hasta"],
            datetime(2026, 12, 14, 23, 0, 0, tzinfo=timezone.utc),
        )

    def test_hora_espanola_en_verano_usa_cest(self):
        orden = control_ia.interpretar_local(
            "las entrevistas abrirán el 14 de julio a las 20:00 hora española",
            AHORA,
        )
        # 14/7/2027 20:00 CEST (+02:00) == 14/7/2027 18:00 UTC.
        self.assertEqual(
            orden["hasta"],
            datetime(2027, 7, 14, 18, 0, 0, tzinfo=timezone.utc),
        )


if __name__ == "__main__":
    unittest.main()
