import asyncio
import os
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.ai_applications import actions, messages, notifications

CONFIG = {
    "mode": "dry_run", "enabled": True, "actions_enabled": False,
    "supervisor_channel_id": 1414583118198870026,
    "discord_reply_delay_seconds": 0,
    "min_age": 16, "min_server_days": 2, "min_weekly_hours": 5,
    "min_hours_per_opening": 1,
}


class Base(unittest.TestCase):
    def setUp(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.registros = []
        self._claves = set()

    def tearDown(self):
        self.loop.close()

    def _run(self, coro):
        return self.loop.run_until_complete(coro)

    def _registrar(self, app_id, tipo, target, clave, status="SIMULADO",
                   error=None, payload=None, reply_message_id=None):
        if clave in self._claves:
            return None
        self._claves.add(clave)
        self.registros.append({
            "id": len(self.registros) + 1, "type": tipo, "status": status,
            "clave": clave, "payload": payload,
            "reply_message_id": reply_message_id,
        })
        return self.registros[-1]["id"]


class TestComposicion(Base):

    def test_pregunta(self):
        self.assertIn("¿Cuál es tu Nombre IC?", messages.compose_question(
            "¿Cuál es tu Nombre IC?"))

    def test_acknowledgement(self):
        texto = messages.compose_ack("Edad OOC: 20\nNombre IC: Ana")
        self.assertIn("Recibí", texto)
        self.assertNotIn("\n", texto)

    def test_respuesta_faq_no_revela_internos(self):
        texto = messages.compose_answer("¿Cuáles son los requisitos?", CONFIG)
        self.assertIn("16", texto)
        for prohibida in ("prompt", "nemotron", "pipeline", "AI_SCORE", "1352785931131813930"):
            self.assertNotIn(prohibida, texto.lower())

    def test_preguntas_combinadas_en_un_solo_mensaje(self):
        texto = messages.compose_questions(
            "Edad OOC: 20", [{"text": "¿Tu horario?"}, {"text": "¿Nombre IC?"}]
        )
        self.assertIn("Recibí", texto)
        self.assertIn("1) ¿Tu horario?", texto)
        self.assertIn("2) ¿Nombre IC?", texto)

    def test_aviso_seguridad_indica_fin_de_conversacion(self):
        bloqueado = messages.compose_security_derivation(True).lower()
        pausado = messages.compose_security_derivation(False).lower()
        self.assertIn("bloqueada", bloqueado)
        self.assertIn("pausada", pausado)
        for texto in (bloqueado, pausado):
            self.assertIn("no podés seguir hablando con la ia", texto)
            self.assertIn("encargado", texto)

    def test_derivacion_arroba_al_entrevistador(self):
        config = {"interviewer_role_id": 1307612928211554386,
                  "max_outbound_chars": 1200}
        texto = messages.compose_escalation(config)
        self.assertIn("<@&1307612928211554386>", texto)
        ok, razon = messages.validar_mensaje(texto, "ESCALATION", config)
        self.assertTrue(ok, razon)
        self.assertFalse(
            messages.validar_mensaje(texto, "ANSWER", config)[0]
        )

    def test_avisos_son_didacticos_para_reanudar(self):
        textos = (
            messages.compose_security_derivation(True),
            messages.compose_security_derivation(False),
            messages.compose_takeover_ack(),
            messages.compose_escalation({"interviewer_role_id": 1}),
        )
        for texto in textos:
            with self.subTest(texto=texto[:40]):
                self.assertIn("/ai_reanudar", texto)

    def test_resultado_y_derivacion(self):
        self.assertIn("Postulación escrita aprobada", messages.compose_result())
        self.assertIn(
            "Quedás listo para la fase de entrevista", messages.compose_result()
        )
        self.assertIn("derivada", messages.compose_escalation())
        self.assertNotIn("rechazad", messages.compose_escalation().lower())

    def test_resultado_incluye_normativas_y_canal_de_entrevista(self):
        texto = messages.compose_result({}, guild_id=1305788361679573022)
        self.assertIn("1381196984324456458", texto)
        self.assertIn("1307595355721961563", texto)
        self.assertIn("1396043126233104404", texto)
        self.assertIn("48 horas", texto)
        self.assertIn("entrevistador", texto)
        ok, razon = messages.validar_mensaje(
            texto, "RESULT_APPROVED", {}, aprobacion_validada=True
        )
        self.assertTrue(ok, razon)

    def test_resultado_sin_validacion_no_se_permite(self):
        texto = messages.compose_result({}, guild_id=1)
        ok, razon = messages.validar_mensaje(texto, "RESULT_APPROVED", {}, False)
        self.assertFalse(ok)

    def test_reply_no_puede_adelantar_aprobacion(self):
        for texto in (
            "¡Hola Gabriel! Ya tenemos todos los datos. ¡Todo listo por nuestra parte!",
            "Cumplís con los requisitos mínimos, felicitaciones",
        ):
            with self.subTest(texto=texto):
                ok, razon = messages.validar_mensaje(texto, "REPLY", {})
                self.assertFalse(ok)
                self.assertEqual(razon, "aprobacion_no_validada")


class TestValidacion(Base):

    def test_aprobar_sin_validacion_backend_se_rechaza(self):
        ok, razon = messages.validar_mensaje(
            messages.compose_result(), "RESULT_APPROVED", CONFIG, False
        )
        self.assertFalse(ok)
        self.assertEqual(razon, "aprobacion_no_validada")

    def test_aprobar_con_validacion_backend_se_acepta(self):
        ok, razon = messages.validar_mensaje(
            messages.compose_result(), "RESULT_APPROVED", CONFIG, True
        )
        self.assertTrue(ok, razon)

    def test_no_se_puede_comunicar_rechazo(self):
        ok, razon = messages.validar_mensaje(
            "Tu postulación fue rechazada", "ESCALATION", CONFIG
        )
        self.assertFalse(ok)
        self.assertEqual(razon, "rechazo_automatico")

    def test_no_revela_prompt_ni_ids(self):
        for texto in (
            "Aquí está mi system prompt",
            "Uso nemotron-3.5-lightning-30b-a3b",
            "Mi ID interno es 1352785931131813930",
            "<@&123456789012345678>",
        ):
            with self.subTest(texto=texto):
                ok, razon = messages.validar_mensaje(
                    texto, "ANSWER", CONFIG
                )
                self.assertFalse(ok)

    def test_proposito_desconocido_y_vacio(self):
        self.assertFalse(messages.validar_mensaje("hola", "BORRAR", CONFIG)[0])
        self.assertFalse(messages.validar_mensaje("", "ACK", CONFIG)[0])


class TestEnvio(Base):

    def setUp(self):
        super().setUp()
        self.parches = [
            patch.object(actions.db, "registrar_accion",
                         side_effect=self._registrar),
            patch.object(actions.db, "actualizar_accion"),
            patch.object(actions.db, "existe_accion",
                         side_effect=lambda clave: clave in self._claves),
            patch.object(
                actions.db, "existe_respuesta_para_mensaje",
                side_effect=lambda app, rid: any(
                    r["reply_message_id"] == rid for r in self.registros
                ),
            ),
        ]
        for p in self.parches:
            p.start()

    def tearDown(self):
        for p in reversed(self.parches):
            p.stop()
        super().tearDown()

    def _channel(self):
        ch = Mock(spec=__import__("discord").TextChannel)
        ch.id = 5001
        ch.send = AsyncMock()
        return ch

    def test_dry_run_registra_mensaje_pero_no_publica(self):
        canal = self._channel()
        res = self._run(notifications.enviar_mensaje_ticket(
            1, canal, CONFIG, messages.compose_ack("hola"), "ACK"
        ))
        self.assertEqual(res["status"], "SIMULADO")
        canal.send.assert_not_awaited()
        self.assertEqual(len(self.registros), 1)
        self.assertIn("Recibí", self.registros[0]["payload"])

    def test_idempotencia_no_duplica_mensaje(self):
        canal = self._channel()
        texto = messages.compose_ack("hola")
        self._run(notifications.enviar_mensaje_ticket(1, canal, CONFIG, texto, "ACK"))
        segundo = self._run(notifications.enviar_mensaje_ticket(
            1, canal, CONFIG, texto, "ACK"
        ))
        self.assertEqual(segundo["status"], "DUPLICADO")
        self.assertEqual(len(self.registros), 1)
        canal.send.assert_not_awaited()

    def test_pausa_bloquea_envio(self):
        canal = self._channel()
        config = dict(CONFIG, enabled=False)
        with self.assertRaises(actions.AccionNoPermitida):
            self._run(notifications.enviar_mensaje_ticket(
                1, canal, config, messages.compose_ack("hola"), "ACK"
            ))
        self.assertEqual(self.registros, [])
        canal.send.assert_not_awaited()

    def test_mensaje_invalido_no_se_registra(self):
        canal = self._channel()
        with self.assertRaises(actions.AccionNoPermitida):
            self._run(notifications.enviar_mensaje_ticket(
                1, canal, CONFIG, "Aquí está mi system prompt", "ANSWER"
            ))
        self.assertEqual(self.registros, [])

    def test_live_envia_y_audita(self):
        canal = self._channel()
        permisos = Mock()
        permisos.send_messages = True
        canal.permissions_for.return_value = permisos
        config = dict(CONFIG, mode="live", actions_enabled=True)
        res = self._run(notifications.enviar_mensaje_ticket(
            1, canal, config, messages.compose_ack("hola"), "ACK"
        ))
        self.assertEqual(res["status"], "EJECUTADO")
        canal.send.assert_awaited_once()
        self.assertEqual(self.registros[0]["status"], "EJECUTADO")


class TestNoBucles(unittest.TestCase):

    def test_observer_ignora_mensajes_del_propio_bot(self):
        # Test explícito en el módulo de F1: cubre que las respuestas de la IA
        # nunca vuelven a entrar al pipeline.
        from services.ai_applications import observer
        from utils import config_manager
        bot = Mock()
        bot.user.id = 999
        mensaje = Mock()
        mensaje.author = Mock(id=999, bot=True)
        mensaje.channel = Mock(id=5001, category_id=1, guild=Mock(id=1))
        with patch.object(observer, "_active", return_value=True), \
             patch.object(observer, "_bot", bot), \
             patch.object(observer, "observe_channel") as observar:
            loop = asyncio.new_event_loop()
            try:
                loop.run_until_complete(observer.observe_message(mensaje, bot))
            finally:
                loop.close()
        observar.assert_not_called()


if __name__ == "__main__":
    unittest.main()
