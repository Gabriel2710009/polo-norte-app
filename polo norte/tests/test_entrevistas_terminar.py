"""Cierre anticipado de entrevistas y límite de fallos.

* Terminar a mano: se rechaza y se guarda el motivo.
* 4 respuestas Mal: se consulta al entrevistador (ephemeral) y puede
  continuar o terminar marcando el resto como Mal.
"""

import asyncio
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import discord

from cogs import entrevistas_cog as cog
from database import entrevistas_db


def _session(**kwargs):
    base = dict(
        user_id=111, staff_id=999, channel_id=5001, guild_id=1,
        questions=[
            {"pregunta": f"P{i}", "categoria": "GENERAL"} for i in range(1, 7)
        ],
        current_index=0, answers=[], motives={}, intento=1,
        session_id="abc", estado=cog.ESTADO_ACTIVA,
    )
    base.update(kwargs)
    return SimpleNamespace(**base)


class TestMarcador(unittest.TestCase):
    def test_cuenta_bien_regular_mal(self):
        s = _session(answers=["BIEN", "BIEN", "REGULAR", "MAL", "MAL"])
        conteo = cog._contar_respuestas(s)
        self.assertEqual(conteo, {"BIEN": 2, "REGULAR": 1, "MAL": 2})

    def test_embed_muestra_marcador(self):
        s = _session(answers=["BIEN", "MAL"])
        embed = cog.mostrar_pregunta_actual(s)
        campos = {c.name: c.value for c in embed.fields}
        self.assertIn("Marcador", campos)


class TestDebeConsultarLimite(unittest.TestCase):
    def test_cuatro_mal_consulta(self):
        s = _session(answers=["MAL"] * 4, current_index=4)
        self.assertTrue(cog._debe_consultar_limite(s))

    def test_tres_mal_no_consulta(self):
        s = _session(answers=["MAL"] * 3, current_index=3)
        self.assertFalse(cog._debe_consultar_limite(s))

    def test_ya_avisado_no_repite(self):
        s = _session(answers=["MAL"] * 4, current_index=4, aviso_fallos=True)
        self.assertFalse(cog._debe_consultar_limite(s))

    def test_sin_preguntas_restantes_no_consulta(self):
        s = _session(
            answers=["MAL"] * 4,
            current_index=4,
            questions=[
                {"pregunta": f"P{i}", "categoria": "GENERAL"} for i in range(4)
            ],
        )
        self.assertFalse(cog._debe_consultar_limite(s))


class TestCompletarRestantes(unittest.TestCase):
    def test_marca_restantes_como_mal_con_motivo(self):
        s = _session(answers=["BIEN", "MAL"], current_index=2)
        cog._completar_restantes_como_mal(s, "límite de fallos")
        self.assertEqual(len(s.answers), len(s.questions))
        self.assertEqual(s.answers[2:], ["MAL"] * 4)
        self.assertEqual(
            s.motives, {i: "límite de fallos" for i in range(2, 6)},
        )
        self.assertEqual(s.current_index, len(s.questions))


class TestRechazoForzado(unittest.TestCase):
    def _finalizar(self, **kwargs):
        canal = Mock(spec=discord.TextChannel)
        canal.send = AsyncMock()
        canal.permissions_for.return_value = Mock(send_messages=True)
        guild = Mock()
        guild.get_member.return_value = Mock()
        bot = Mock()
        bot.get_guild.return_value = guild
        bot.get_channel.return_value = canal
        s = _session(intento=1, client=bot, **kwargs)

        with patch.object(entrevistas_db, "guardar_entrevista") as guardar, \
             patch.object(
                 cog, "calcular_resultado",
                 return_value={"resultado": "APROBADO", "errores": 0},
             ), \
             patch.object(cog, "_plantilla_postulacion", return_value=""), \
             patch.object(cog, "_plantilla_errores", return_value=""), \
             patch.object(cog, "_actualizar_y_detener_panel", new_callable=AsyncMock), \
             patch.object(cog, "_limpiar_sesion_persistida"), \
             patch.object(
                 cog, "postulacion_config_cache",
                 {"log_channel_id": 0, "errores_channel_id": 0},
             ), \
             patch.object(
                 cog.aprobar_module, "ejecutar_aprobacion", new_callable=AsyncMock,
             ), \
             patch.object(entrevistas_db, "restablecer_intentos"), \
             patch.object(entrevistas_db, "incrementar_intento") as incrementar, \
             patch("services.ai_applications.observer._initialized", False):
            asyncio.run(cog.finalizar_entrevista(s))
        return guardar, incrementar, canal

    def test_terminada_a_mano_se_rechaza(self):
        guardar, incrementar, canal = self._finalizar(
            rechazo_forzado=True, motivo_cierre="no cumple requisitos",
        )
        self.assertEqual(guardar.call_args.kwargs["resultado"], "NO_APROBADO")
        incrementar.assert_called_once_with(
            "111", canal_id="5001", staff_id="999")
        mensaje = canal.send.call_args.args[0]
        self.assertIn("Motivo", mensaje)
        self.assertIn("no cumple requisitos", mensaje)

    def test_sin_rechazo_forzado_respeta_conteo(self):
        guardar, _, canal = self._finalizar()
        self.assertEqual(guardar.call_args.kwargs["resultado"], "APROBADO")
        self.assertNotIn("Motivo", canal.send.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
