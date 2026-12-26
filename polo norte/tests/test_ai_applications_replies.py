import asyncio
import os
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import discord

from services.ai_applications import actions, conversation, messages, notifications, observer

LIVE = {
    "mode": "live", "enabled": True, "actions_enabled": True,
    "supervisor_channel_id": 1414583118198870026,
    "discord_reply_delay_seconds": 0,
}
DRY = dict(LIVE, mode="dry_run", actions_enabled=False)


class Base(unittest.TestCase):

    def setUp(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.registros = []
        self._claves = set()
        self.canal = Mock(spec=discord.TextChannel)
        self.canal.id = 5001
        self.canal.guild = Mock()
        self.canal.guild.me = Mock()
        permisos = Mock()
        permisos.send_messages = True
        self.canal.permissions_for.return_value = permisos
        self.canal.send = AsyncMock()

        self.original = Mock()
        self.original.id = 100
        self.original.channel = self.canal
        self.original.reply = AsyncMock()
        self.canal.fetch_message = AsyncMock(return_value=self.original)
        self.bot = Mock()
        self.bot.get_message.side_effect = lambda mid: (
            self.original if getattr(self.original, "id", None) == mid else None
        )

        def registrar(app_id, tipo, target, clave, status="SIMULADO",
                      error=None, payload=None, reply_message_id=None):
            if clave in self._claves:
                return None
            self._claves.add(clave)
            self.registros.append({
                "clave": clave, "status": status, "error": error,
                "payload": payload, "reply_message_id": reply_message_id,
            })
            return len(self.registros)

        self.parches = [
            patch.object(actions.db, "registrar_accion", side_effect=registrar),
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
        self.loop.close()

    def _run(self, coro):
        return self.loop.run_until_complete(coro)

    def _enviar(self, config=None, proposito="ANSWER", reply_id=100, texto=None,
                aprobacion_validada=False):
        return self._run(notifications.enviar_mensaje_ticket(
            1, self.canal, config or LIVE, texto or messages.compose_ack("hola"),
            proposito, aprobacion_validada, reply_to=reply_id, bot=self.bot,
        ))


class TestRespuestasVinculadas(Base):

    def test_01_postulante_con_mencion_al_autor(self):
        self._enviar(proposito="ACK", texto=messages.compose_ack("Edad OOC: 20"))
        self.original.reply.assert_awaited_once()
        self.assertEqual(
            self.original.reply.call_args.kwargs["mention_author"], True
        )
        self.assertEqual(self.registros[0]["reply_message_id"], "100")
        self.canal.send.assert_not_awaited()

    def test_02_usuario_verificado(self):
        self._enviar(proposito="ANSWER",
                     texto=messages.compose_answer("¿requisitos?", LIVE))
        self.original.reply.assert_awaited_once()
        self.canal.send.assert_not_awaited()
        self.assertEqual(self.registros[0]["reply_message_id"], "100")

    def test_03_administrador_con_mencion_responde_al_mensaje_exacto(self):
        self.original.id = 777
        res = self._enviar(proposito="ANSWER", reply_id=777,
                           texto=messages.compose_answer("¿estado?", LIVE))
        self.assertEqual(res["status"], "EJECUTADO")
        self.canal.fetch_message.assert_not_awaited()
        self.original.reply.assert_awaited_once()
        self.canal.send.assert_not_awaited()

    def test_04_staff_con_mencion_responde_al_mensaje_exacto(self):
        self.original.id = 888
        self._enviar(proposito="ANSWER", reply_id=888,
                     texto=messages.compose_answer("¿plantilla?", LIVE))
        self.canal.fetch_message.assert_not_awaited()
        self.original.reply.assert_awaited_once()

    def test_05_no_envio_suelto_cuando_hay_original_valido(self):
        self._enviar(proposito="QUESTION",
                     texto=messages.compose_question("¿Tu horario?"))
        self.canal.send.assert_not_awaited()
        self.original.reply.assert_awaited_once()

    def test_06_no_duplica_respuestas_ante_reintentos(self):
        texto = messages.compose_ack("hola")
        primero = self._enviar(proposito="ACK", texto=texto)
        segundo = self._enviar(proposito="ACK", texto=texto)
        self.assertEqual(primero["status"], "EJECUTADO")
        self.assertEqual(segundo["status"], "DUPLICADO")
        self.original.reply.assert_awaited_once()
        self.assertEqual(len(self.registros), 1)

    def test_un_solo_mensaje_por_original_aunque_cambie_el_proposito(self):
        self._enviar(proposito="ACK")
        segundo = self._enviar(
            proposito="QUESTION", texto=messages.compose_question("¿Tu horario?")
        )
        self.assertEqual(segundo["status"], "DUPLICADO")
        self.original.reply.assert_awaited_once()
        self.assertEqual(len(self.registros), 1)

    def test_07_fallback_si_original_no_existe(self):
        # Sin mensaje en caché se usa MessageReference, sin GET ni menciones extra.
        self.bot.get_message.side_effect = lambda mid: None
        res = self._enviar(proposito="ACK")
        self.assertEqual(res["status"], "EJECUTADO")
        self.original.reply.assert_not_awaited()
        self.canal.fetch_message.assert_not_awaited()
        self.canal.send.assert_awaited_once()
        self.assertEqual(
            self.canal.send.call_args.kwargs["mention_author"], True
        )
        self.assertEqual(self.registros[0]["reply_message_id"], "100")

    def test_08_dry_run_registra_texto_y_referencia_sin_enviar(self):
        res = self._enviar(config=DRY, proposito="RESULT_APPROVED",
                           texto=messages.compose_result(),
                           aprobacion_validada=True)
        self.assertEqual(res["status"], "SIMULADO")
        self.canal.fetch_message.assert_not_awaited()
        self.original.reply.assert_not_awaited()
        self.canal.send.assert_not_awaited()
        self.assertEqual(self.registros[0]["reply_message_id"], "100")
        self.assertIn("Postulación escrita aprobada", self.registros[0]["payload"])

    def test_original_de_otro_canal_se_rechaza(self):
        self.original.channel = Mock(id=9999)
        with self.assertRaises(actions.AccionNoPermitida):
            self._enviar(proposito="ACK")
        self.original.reply.assert_not_awaited()
        self.canal.send.assert_not_awaited()


class TestPlantillaEnMencion(unittest.TestCase):

    def test_plantilla_con_instruccion_sin_proveedor(self):
        loop = asyncio.new_event_loop()
        mensaje = Mock(content="¿me pasas la plantilla?", id=100,
                       channel=Mock(), author=None)
        app = {"id": 1, "state": "OBSERVANDO"}
        enviar = AsyncMock(return_value={"status": "SIMULADO"})
        chat = AsyncMock(side_effect=AssertionError("NO_LLAMAR_MODELO_PLANTILLA"))
        try:
            with patch.object(observer, "_contexto_ticket", return_value={}), \
                 patch.object(observer, "_config", {"analysis_enabled": True}), \
                 patch.object(observer.provider, "disponible", return_value=True), \
                 patch.object(observer.provider, "chat", chat), \
                 patch.object(observer.notifications, "enviar_mensaje_ticket", enviar):
                resultado = loop.run_until_complete(
                    observer._responder_mencion(app, mensaje)
                )
        finally:
            loop.close()
        self.assertEqual(resultado, {"status": "SIMULADO"})
        chat.assert_not_awaited()
        self.assertEqual(
            enviar.call_args.args[3], conversation.PLANTILLA_CON_INSTRUCCION
        )
        self.assertEqual(len(enviar.call_args.args), 5)
        self.assertEqual(enviar.call_args.args[4], "ANSWER")


if __name__ == "__main__":
    unittest.main()
