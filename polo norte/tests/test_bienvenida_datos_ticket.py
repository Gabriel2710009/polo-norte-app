import asyncio
import os
import sys
import unittest
from unittest.mock import AsyncMock, Mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import discord

from cogs import bienvenida_cog

CATEGORIA = bienvenida_cog.AUTO_WELCOME_CATEGORY_ID
CANAL = 5001
CREADOR = 111


class Base(unittest.TestCase):

    def setUp(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        bienvenida_cog._canales_pendientes.clear()
        bienvenida_cog._ultimo_fijado.clear()

    def tearDown(self):
        bienvenida_cog._canales_pendientes.clear()
        bienvenida_cog._ultimo_fijado.clear()
        self.loop.close()

    def _run(self, coro):
        return self.loop.run_until_complete(coro)

    def _autor(self, uid=CREADOR, bot=False, name="gabi2710", admin=False):
        autor = Mock()
        autor.id = uid
        autor.bot = bot
        autor.name = name
        autor.nick = None
        autor.guild_permissions.administrator = admin
        autor.guild_permissions.manage_roles = False
        autor.roles = []
        autor.edit = AsyncMock()
        return autor

    def _canal(self, cid=CANAL, categoria=CATEGORIA, name="ticket-0001"):
        canal = Mock(spec=discord.TextChannel)
        canal.id = cid
        canal.category_id = categoria
        canal.name = name
        canal.edit = AsyncMock()
        canal.fetch_message = AsyncMock()
        return canal

    def _mensaje(self, canal, contenido="", autor=None, mid=900):
        msg = Mock()
        msg.id = mid
        msg.channel = canal
        msg.author = autor or self._autor()
        msg.content = contenido
        msg.embeds = []
        msg.pin = AsyncMock()
        return msg

    def _embed(self, titulo=None, descripcion=None, campos=None):
        embed = Mock()
        embed.title = titulo
        embed.description = descripcion
        embed.fields = campos or []
        return embed


class TestDatosTicket(Base):

    def test_sin_nombre_ic_no_hace_nada(self):
        canal = self._canal()
        autor = self._autor()
        msg = self._mensaje(canal, "Hola, vengo a trabajar", autor)
        self.assertFalse(self._run(bienvenida_cog._procesar_datos_ticket(msg)))
        msg.pin.assert_not_awaited()
        canal.edit.assert_not_awaited()
        autor.edit.assert_not_awaited()

    def test_frase_comun_con_nombre_no_dispara(self):
        canal = self._canal()
        msg = self._mensaje(canal, "mi nombre es Juan y quiero el turno")
        self.assertFalse(self._run(bienvenida_cog._procesar_datos_ticket(msg)))
        canal.edit.assert_not_awaited()

    def test_nombre_ic_vacio_no_dispara(self):
        canal = self._canal()
        msg = self._mensaje(canal, "Nombre IC:\nNumero IC: 123")
        self.assertFalse(self._run(bienvenida_cog._procesar_datos_ticket(msg)))
        msg.pin.assert_not_awaited()
        canal.edit.assert_not_awaited()

    def test_fija_renombra_y_apoda(self):
        canal = self._canal()
        autor = self._autor(name="gabi2710")
        msg = self._mensaje(
            canal, "Nombre IC: Juan Pérez\nNumero IC: 123", autor
        )
        self.assertTrue(self._run(bienvenida_cog._procesar_datos_ticket(msg)))
        msg.pin.assert_awaited_once()
        canal.edit.assert_awaited_once()
        self.assertEqual(
            canal.edit.call_args.kwargs["name"], "\U0001f52b15-gabi2710"
        )
        autor.edit.assert_awaited_once()
        self.assertEqual(autor.edit.call_args.kwargs["nick"], "Juan Pérez")

    def test_acepta_markdown_y_nombre_solo(self):
        canal = self._canal()
        autor = self._autor()
        msg = self._mensaje(canal, "**Nombre IC:** Ana\n**Numero IC:** 99", autor)
        self.assertTrue(self._run(bienvenida_cog._procesar_datos_ticket(msg)))
        self.assertEqual(autor.edit.call_args.kwargs["nick"], "Ana")

    def test_lee_nombre_ic_de_embed(self):
        canal = self._canal()
        autor = self._autor()
        msg = self._mensaje(canal, "", autor)
        msg.embeds = [self._embed(descripcion="Nombre IC: Pedro")]
        self.assertTrue(self._run(bienvenida_cog._procesar_datos_ticket(msg)))
        self.assertEqual(autor.edit.call_args.kwargs["nick"], "Pedro")

    def test_bot_ignorado(self):
        canal = self._canal()
        autor = self._autor(bot=True)
        msg = self._mensaje(canal, "Nombre IC: Bot", autor)
        self.assertFalse(self._run(bienvenida_cog._procesar_datos_ticket(msg)))
        msg.pin.assert_not_awaited()
        canal.edit.assert_not_awaited()

    def test_staff_ignorado(self):
        canal = self._canal()
        autor = self._autor(admin=True)
        msg = self._mensaje(canal, "Nombre IC: Staff", autor)
        self.assertFalse(self._run(bienvenida_cog._procesar_datos_ticket(msg)))
        msg.pin.assert_not_awaited()
        canal.edit.assert_not_awaited()
        autor.edit.assert_not_awaited()

    def test_otra_categoria_ignorada(self):
        canal = self._canal(categoria=123)
        autor = self._autor()
        msg = self._mensaje(canal, "Nombre IC: Juan", autor)
        self.assertFalse(self._run(bienvenida_cog._procesar_datos_ticket(msg)))
        canal.edit.assert_not_awaited()

    def test_error_al_fijar_no_rompe(self):
        canal = self._canal()
        autor = self._autor()
        msg = self._mensaje(canal, "Nombre IC: Juan", autor)
        msg.pin.side_effect = Exception("sin permisos")
        self.assertTrue(self._run(bienvenida_cog._procesar_datos_ticket(msg)))
        canal.edit.assert_awaited_once()
        autor.edit.assert_awaited_once()

    def test_error_al_renombrar_no_rompe(self):
        canal = self._canal()
        autor = self._autor()
        canal.edit.side_effect = Exception("sin permisos")
        msg = self._mensaje(canal, "Nombre IC: Juan", autor)
        self.assertTrue(self._run(bienvenida_cog._procesar_datos_ticket(msg)))
        msg.pin.assert_awaited_once()
        autor.edit.assert_awaited_once()

    def test_actualiza_apodo_si_corrige(self):
        canal = self._canal()
        autor = self._autor()
        autor.nick = "Juan"
        msg = self._mensaje(canal, "Nombre IC: Juan Carlos", autor)
        self._run(bienvenida_cog._procesar_datos_ticket(msg))
        self.assertEqual(autor.edit.call_args.kwargs["nick"], "Juan Carlos")

    def test_edicion_reprocesa(self):
        canal = self._canal()
        autor = self._autor()
        msg = self._mensaje(canal, "Nombre IC: Juan", autor)
        self._run(bienvenida_cog._on_message_edit(None, msg))
        canal.edit.assert_awaited_once()
        autor.edit.assert_awaited_once()

    def test_desfija_el_anterior(self):
        canal = self._canal()
        autor = self._autor()
        primero = self._mensaje(canal, "Nombre IC: Juan", autor, mid=900)
        self._run(bienvenida_cog._procesar_datos_ticket(primero))

        anterior = Mock()
        anterior.unpin = AsyncMock()
        canal.fetch_message.return_value = anterior
        segundo = self._mensaje(canal, "Nombre IC: Juan Pérez", autor, mid=901)
        self._run(bienvenida_cog._procesar_datos_ticket(segundo))

        canal.fetch_message.assert_awaited_once_with(900)
        anterior.unpin.assert_awaited_once()
        self.assertEqual(bienvenida_cog._ultimo_fijado[canal.id], 901)


if __name__ == "__main__":
    unittest.main()
