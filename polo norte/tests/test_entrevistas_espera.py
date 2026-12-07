import asyncio
import os
import sys
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import discord

from cogs import entrevistas_cog as cog

CANAL = cog.CANAL_ESPERA_ENTREVISTA_ID
POSTULANTE = 111
STAFF = 222


class Base(unittest.TestCase):

    def setUp(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        cog._ULTIMO_AVISO_ENTREVISTA.clear()
        patcher = patch("cogs.blacklist_cog._es_staff", return_value=False)
        self.es_staff = patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(cog._ULTIMO_AVISO_ENTREVISTA.clear)
        self.addCleanup(self.loop.close)

    def _run(self, coro):
        return self.loop.run_until_complete(coro)

    def _autor(self, uid=POSTULANTE, bot=False):
        autor = Mock(spec=discord.Member)
        autor.id = uid
        autor.bot = bot
        return autor

    def _mensaje(self, canal_id=CANAL, autor=None,
                 contenido="solicito entrevista", mentions=None,
                 role_mentions=None):
        msg = Mock()
        msg.channel = Mock()
        msg.channel.id = canal_id
        msg.author = autor or self._autor()
        msg.content = contenido
        msg.mentions = mentions or []
        msg.role_mentions = role_mentions or []
        msg.reply = AsyncMock()
        return msg


class TestAvisoEspera(Base):

    def test_postulante_sin_mencion_recibe_aviso(self):
        msg = self._mensaje()
        self._run(cog._avisar_entrevistador(msg))
        msg.reply.assert_awaited_once_with(f"<@&{cog.ROL_AUTORIZADO_ID}>")

    def test_con_mencion_de_usuario_no_avisa(self):
        msg = self._mensaje(mentions=[self._autor(333)])
        self._run(cog._avisar_entrevistador(msg))
        msg.reply.assert_not_awaited()

    def test_con_mencion_de_rol_no_avisa(self):
        msg = self._mensaje(role_mentions=[Mock()])
        self._run(cog._avisar_entrevistador(msg))
        msg.reply.assert_not_awaited()

    def test_mencion_cruda_en_texto_no_avisa(self):
        msg = self._mensaje(
            contenido=f"<@&{cog.ROL_AUTORIZADO_ID}> solicito entrevista"
        )
        self._run(cog._avisar_entrevistador(msg))
        msg.reply.assert_not_awaited()

    def test_staff_no_recibe_aviso(self):
        self.es_staff.return_value = True
        msg = self._mensaje(autor=self._autor(STAFF))
        self._run(cog._avisar_entrevistador(msg))
        msg.reply.assert_not_awaited()

    def test_bot_no_recibe_aviso(self):
        msg = self._mensaje(autor=self._autor(999, bot=True))
        self._run(cog._avisar_entrevistador(msg))
        msg.reply.assert_not_awaited()

    def test_otro_canal_no_avisa(self):
        msg = self._mensaje(canal_id=123)
        self._run(cog._avisar_entrevistador(msg))
        msg.reply.assert_not_awaited()

    def test_cooldown_evita_spam(self):
        msg = self._mensaje()
        self._run(cog._avisar_entrevistador(msg))
        self._run(cog._avisar_entrevistador(msg))
        self.assertEqual(msg.reply.await_count, 1)
        cog._ULTIMO_AVISO_ENTREVISTA[POSTULANTE] = (
            time.time() - cog.AVISO_ENTREVISTA_COOLDOWN - 1
        )
        self._run(cog._avisar_entrevistador(msg))
        self.assertEqual(msg.reply.await_count, 2)

    def test_error_al_responder_libera_cooldown(self):
        msg = self._mensaje()
        msg.reply = AsyncMock(side_effect=Exception("sin permiso"))
        self._run(cog._avisar_entrevistador(msg))
        self.assertNotIn(POSTULANTE, cog._ULTIMO_AVISO_ENTREVISTA)
