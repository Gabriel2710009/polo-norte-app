import asyncio
import os
import sys
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import discord

from cogs import bienvenida_cog

CATEGORIA = bienvenida_cog.AUTO_WELCOME_CATEGORY_ID
CANAL = 5001
BOT_ID = 999
CREADOR = 111
TICKET_TOOL = 557628352828014614


class Base(unittest.TestCase):

    def setUp(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        bienvenida_cog._canales_pendientes.clear()
        self.cargar = patch.object(
            bienvenida_cog.config_manager, "load_bienvenida_config",
            return_value={"mensaje": "Hola, bienvenido"},
        )
        self.cargar.start()

    def tearDown(self):
        self.cargar.stop()
        bienvenida_cog._canales_pendientes.clear()
        self.loop.close()

    def _run(self, coro):
        return self.loop.run_until_complete(coro)

    def _bot(self):
        bot = Mock()
        bot.user.id = BOT_ID
        return bot

    def _autor(self, uid, bot=False):
        autor = Mock()
        autor.id = uid
        autor.bot = bot
        autor.mention = f"<@{uid}>"
        return autor

    def _canal(self, cid=CANAL, categoria=CATEGORIA):
        canal = Mock(spec=discord.TextChannel)
        canal.id = cid
        canal.category_id = categoria
        canal.send = AsyncMock()
        return canal

    def _mensaje(self, canal, contenido=f"<@{CREADOR}> Welcome", mentions=None,
                 autor=None, guild=None):
        msg = Mock()
        msg.channel = canal
        msg.content = contenido
        msg.mentions = mentions if mentions is not None else []
        msg.author = autor or self._autor(TICKET_TOOL, bot=True)
        msg.guild = guild
        return msg


class TestAutoBienvenida(Base):

    def test_canal_en_categoria_queda_pendiente(self):
        canal = self._canal()
        self._run(bienvenida_cog._on_channel_create(canal))
        self.assertIn(canal.id, bienvenida_cog._canales_pendientes)

    def test_canal_en_otra_categoria_no_se_registra(self):
        canal = self._canal(categoria=123)
        self._run(bienvenida_cog._on_channel_create(canal))
        self.assertNotIn(canal.id, bienvenida_cog._canales_pendientes)

    def test_primer_mensaje_envia_bienvenida_con_mencion(self):
        canal = self._canal()
        self._run(bienvenida_cog._on_channel_create(canal))
        creador = self._autor(CREADOR)
        msg = self._mensaje(canal, mentions=[creador])
        self._run(bienvenida_cog._on_message(msg, self._bot()))
        canal.send.assert_awaited_once()
        texto = canal.send.call_args.args[0]
        self.assertTrue(texto.startswith(creador.mention))
        self.assertIn("Hola, bienvenido", texto)

    def test_sin_mencion_envia_igual_sin_arroba(self):
        canal = self._canal()
        self._run(bienvenida_cog._on_channel_create(canal))
        msg = self._mensaje(canal, contenido="Welcome", mentions=[])
        self._run(bienvenida_cog._on_message(msg, self._bot()))
        canal.send.assert_awaited_once()
        texto = canal.send.call_args.args[0]
        self.assertNotIn("<@", texto)
        self.assertIn("Hola, bienvenido", texto)

    def test_mencion_en_contenido_si_mentions_vacio(self):
        canal = self._canal()
        self._run(bienvenida_cog._on_channel_create(canal))
        creador = self._autor(CREADOR)
        guild = Mock()
        guild.get_member = Mock(return_value=creador)
        msg = self._mensaje(canal, mentions=[], guild=guild)
        self._run(bienvenida_cog._on_message(msg, self._bot()))
        texto = canal.send.call_args.args[0]
        self.assertTrue(texto.startswith(creador.mention))

    def test_mencion_de_bot_se_ignora(self):
        canal = self._canal()
        self._run(bienvenida_cog._on_channel_create(canal))
        otro_bot = self._autor(777, bot=True)
        msg = self._mensaje(canal, contenido="Welcome", mentions=[otro_bot])
        self._run(bienvenida_cog._on_message(msg, self._bot()))
        canal.send.assert_awaited_once()
        self.assertNotIn("<@", canal.send.call_args.args[0])

    def test_solo_una_vez_por_canal(self):
        canal = self._canal()
        self._run(bienvenida_cog._on_channel_create(canal))
        creador = self._autor(CREADOR)
        self._run(bienvenida_cog._on_message(
            self._mensaje(canal, mentions=[creador]), self._bot()
        ))
        self._run(bienvenida_cog._on_message(
            self._mensaje(canal, mentions=[creador]), self._bot()
        ))
        canal.send.assert_awaited_once()

    def test_mensaje_del_propio_bot_no_consume(self):
        canal = self._canal()
        self._run(bienvenida_cog._on_channel_create(canal))
        msg = self._mensaje(canal, autor=self._autor(BOT_ID, bot=True))
        self._run(bienvenida_cog._on_message(msg, self._bot()))
        canal.send.assert_not_awaited()
        self.assertIn(canal.id, bienvenida_cog._canales_pendientes)

    def test_pendiente_expirado_no_envia(self):
        canal = self._canal()
        self._run(bienvenida_cog._on_channel_create(canal))
        bienvenida_cog._canales_pendientes[canal.id] = time.time() - 2000
        self._run(bienvenida_cog._on_message(
            self._mensaje(canal), self._bot()
        ))
        canal.send.assert_not_awaited()

    def test_sin_mensaje_configurado_no_envia(self):
        canal = self._canal()
        self._run(bienvenida_cog._on_channel_create(canal))
        with patch.object(
            bienvenida_cog.config_manager, "load_bienvenida_config",
            return_value={"mensaje": ""},
        ):
            self._run(bienvenida_cog._on_message(
                self._mensaje(canal), self._bot()
            ))
        canal.send.assert_not_awaited()
