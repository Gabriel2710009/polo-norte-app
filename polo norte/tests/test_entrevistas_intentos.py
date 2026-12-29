"""Flujo de intentos de la entrevista oral (MAX_INTENTOS = 3).

Documentado en `entrevistas_db.MAX_INTENTOS`:
  * 3 intentos máximos por usuario;
  * 24 h de espera entre intentos;
  * una entrevista APROBADA restablece los intentos a 0;
  * una NO APROBADA incrementa el contador.
"""

import asyncio
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import discord

from cogs import entrevistas_cog as cog
from database import entrevistas_db


class Base(unittest.TestCase):

    def setUp(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        cog.active_interviews.clear()

        self.interaction = Mock()
        self.interaction.guild = Mock()
        self.interaction.user = Mock(spec=discord.Member)
        self.interaction.user.id = 999
        self.interaction.response.send_message = AsyncMock()
        self.interaction.response.defer = AsyncMock()
        self.interaction.followup.send = AsyncMock()

        self.usuario = Mock()
        self.usuario.id = 111
        self.usuario.bot = False
        self.usuario.mention = "<@111>"

    def tearDown(self):
        cog.active_interviews.clear()
        self.loop.close()

    def _run(self, coro):
        return self.loop.run_until_complete(coro)

    def _iniciar(self, intentos, ultimo=None):
        with patch.object(cog, "tiene_permiso_entrevista", return_value=True), \
             patch.object(entrevistas_db, "recuperar_sesion_entrevista",
                          return_value=None), \
             patch.object(entrevistas_db, "obtener_intentos",
                          return_value=intentos), \
             patch.object(entrevistas_db, "obtener_ultimo_intento",
                          return_value=ultimo), \
             patch.object(entrevistas_db, "contar_preguntas_por_categoria",
                          return_value={"GENERAL": 0, "ARMERIA": 0,
                                        "CASOS_PRACTICOS": 0}):
            self._run(cog.preguntas.callback(self.interaction, self.usuario))
        return self.interaction.followup.send.call_args

    def _texto(self, llamada):
        if not llamada:
            return ""
        partes = [str(a) for a in llamada.args]
        partes += [str(v) for v in llamada.kwargs.values()]
        return " ".join(partes)


class TestLimiteDeIntentos(Base):

    def test_tercer_intento_agotado_bloquea(self):
        texto = self._texto(self._iniciar(entrevistas_db.MAX_INTENTOS))
        self.assertIn("máximo de 3 intentos", texto)
        self.assertIn("restablecer", texto)

    def test_dos_intentos_con_espera_menor_a_24h_bloquea(self):
        ultimo = datetime.now(timezone.utc) - timedelta(hours=1)
        texto = self._texto(self._iniciar(2, ultimo))
        self.assertIn("debe esperar", texto)
        self.assertIn("Tiempo restante", texto)

    def test_dos_intentos_con_24h_cumplidas_permite(self):
        ultimo = datetime.now(timezone.utc) - timedelta(hours=25)
        texto = self._texto(self._iniciar(2, ultimo))
        self.assertNotIn("debe esperar", texto)
        self.assertNotIn("máximo de 3 intentos", texto)

    def test_sin_intentos_permite(self):
        llamada = self._iniciar(0)
        texto = self._texto(llamada)
        self.assertIsNotNone(llamada)
        self.assertNotIn("debe esperar", texto)
        self.assertNotIn("máximo de 3 intentos", texto)


class TestFinalizarActualizaIntentos(Base):

    def _finalizar(self, resultado):
        canal = Mock(spec=discord.TextChannel)
        canal.send = AsyncMock()
        canal.permissions_for.return_value = Mock(send_messages=True)
        guild = Mock()
        guild.get_member.return_value = Mock()
        bot = Mock()
        bot.get_guild.return_value = guild
        bot.get_channel.return_value = canal
        session = SimpleNamespace(
            user_id=111, staff_id=999, channel_id=5001, guild_id=1,
            intento=1, questions=[], answers=[], motives={},
            session_id="abc", estado="ACTIVA", client=bot,
        )

        with patch.object(entrevistas_db, "guardar_entrevista"), \
             patch.object(cog, "calcular_resultado",
                          return_value={"resultado": resultado, "errores": 0}), \
             patch.object(cog, "_plantilla_postulacion", return_value=""), \
             patch.object(cog, "_plantilla_errores", return_value=""), \
             patch.object(cog, "_actualizar_y_detener_panel", new_callable=AsyncMock), \
             patch.object(cog, "_limpiar_sesion_persistida"), \
             patch.object(cog, "postulacion_config_cache",
                          {"log_channel_id": 0, "errores_channel_id": 0}), \
             patch.object(cog.aprobar_module, "ejecutar_aprobacion", new_callable=AsyncMock), \
             patch.object(entrevistas_db, "restablecer_intentos") as restablecer, \
             patch.object(entrevistas_db, "incrementar_intento") as incrementar, \
             patch("services.ai_applications.observer._initialized", False):
            self._run(cog.finalizar_entrevista(session))
        return restablecer, incrementar

    def test_aprobada_restablece_intentos(self):
        restablecer, incrementar = self._finalizar("APROBADO")
        restablecer.assert_called_once_with("111")
        incrementar.assert_not_called()

    def test_no_aprobada_incrementa_intento(self):
        restablecer, incrementar = self._finalizar("NO_APROBADO")
        incrementar.assert_called_once_with(
            "111", canal_id="5001", staff_id="999")
        restablecer.assert_not_called()


if __name__ == "__main__":
    unittest.main()
