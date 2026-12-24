import asyncio
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cogs import entrevistas_control_cog as cog

BOT_ID = 999
ADMIN_ID = 123


class Base(unittest.TestCase):

    def setUp(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.addCleanup(self.loop.close)
        self.bot = Mock()
        self.bot.user = Mock()
        self.bot.user.id = BOT_ID
        cog._reapertura_wake = None

    def _run(self, coro):
        return self.loop.run_until_complete(coro)

    def _autor(self, admin=True, bot=False, uid=ADMIN_ID):
        autor = Mock()
        autor.id = uid
        autor.bot = bot
        autor.guild_permissions = Mock()
        autor.guild_permissions.administrator = admin
        return autor

    def _mensaje(self, autor=None, contenido=f"<@{BOT_ID}> cerrá las entrevistas",
                 mentions=None, guild=True):
        msg = Mock()
        msg.guild = Mock() if guild else None
        msg.channel = Mock()
        msg.channel.id = 777
        msg.author = autor or self._autor()
        msg.content = contenido
        msg.mentions = [self.bot.user] if mentions is None else mentions
        msg.reply = AsyncMock()
        return msg


class TestPermisos(Base):

    def test_menciona_por_lista(self):
        self.assertTrue(cog.menciona_al_bot(self._mensaje(), self.bot.user))

    def test_menciona_texto_crudo(self):
        msg = self._mensaje(contenido=f"<@!{BOT_ID}> abrí", mentions=[])
        self.assertTrue(cog.menciona_al_bot(msg, self.bot.user))

    def test_sin_mencion(self):
        msg = self._mensaje(contenido="hola", mentions=[])
        self.assertFalse(cog.menciona_al_bot(msg, self.bot.user))

    def test_administrador_real(self):
        self.assertTrue(cog.es_administrador(self._autor()))

    def test_rol_o_texto_no_alcanza(self):
        self.assertFalse(cog.es_administrador(self._autor(admin=False)))

    def test_bot_no_es_administrador(self):
        self.assertFalse(cog.es_administrador(self._autor(bot=True)))


class TestManejarOrden(Base):

    def _con_ia(self, orden, ok=True):
        return patch.object(
            cog.control_ia, "interpretar",
            AsyncMock(return_value={"ok": ok, "orden": orden, "error": None}),
        )

    def test_ignora_dm(self):
        self.assertFalse(self._run(cog.manejar_orden(
            self._mensaje(guild=False), self.bot, config={}
        )))

    def test_ignora_bot(self):
        self.assertFalse(self._run(cog.manejar_orden(
            self._mensaje(autor=self._autor(bot=True)), self.bot, config={}
        )))

    def test_ignora_sin_mencion(self):
        self.assertFalse(self._run(cog.manejar_orden(
            self._mensaje(contenido="hola", mentions=[]), self.bot, config={}
        )))

    def test_ping_de_respuesta_sin_tema_se_ignora(self):
        # Responder un mensaje del bot pinguea al bot, pero charlar con otra
        # persona no es darle una orden: no se interpreta ni se responde.
        msg = self._mensaje(contenido="Y quien es ese",
                            mentions=[self.bot.user])
        with patch.object(cog.control_ia, "interpretar",
                          AsyncMock()) as interpretar:
            atendido = self._run(cog.manejar_orden(msg, self.bot, config={}))
        self.assertFalse(atendido)
        interpretar.assert_not_called()
        msg.reply.assert_not_awaited()

    def test_respuesta_con_tema_sin_mencion_escrita_se_atiende(self):
        msg = self._mensaje(contenido="cerrá las entrevistas",
                            mentions=[self.bot.user])
        with self._con_ia({"accion": "consultar"}), \
             patch.object(cog.control, "cargar_estado",
                          return_value={"abiertas": True}), \
             patch.object(cog.control, "mensaje_estado", return_value="estado"):
            self.assertTrue(self._run(cog.manejar_orden(msg, self.bot, config={})))
        msg.reply.assert_awaited_once_with("estado", mention_author=False)

    def test_ignora_no_administrador(self):
        msg = self._mensaje(autor=self._autor(admin=False))
        self.assertFalse(self._run(cog.manejar_orden(msg, self.bot, config={})))
        msg.reply.assert_not_awaited()

    def test_ignora_ticket_de_postulacion(self):
        msg = self._mensaje()
        msg.channel.category_id = 4242
        with patch.object(cog, "_categoria_tickets", return_value=4242), \
             patch.object(cog.control_ia, "interpretar", AsyncMock()) as interpretar:
            atendido = self._run(cog.manejar_orden(msg, self.bot, config={}))
        self.assertFalse(atendido)
        interpretar.assert_not_called()
        msg.reply.assert_not_awaited()

    def test_fuera_de_la_categoria_de_tickets_sigue_atendiendo(self):
        msg = self._mensaje()
        msg.channel.category_id = 99
        with patch.object(cog, "_categoria_tickets", return_value=4242), \
             self._con_ia({"accion": "consultar"}), \
             patch.object(cog.control, "cargar_estado", return_value={"abiertas": True}), \
             patch.object(cog.control, "mensaje_estado", return_value="estado"):
            self.assertTrue(self._run(cog.manejar_orden(msg, self.bot, config={})))
        msg.reply.assert_awaited_once_with("estado", mention_author=False)

    def test_admin_en_canal_de_anuncios_sin_mencion(self):
        msg = self._mensaje(contenido="cierren las postulaciones", mentions=[])
        msg.channel.id = cog.control.CANAL_ANUNCIOS_ENTREVISTAS_ID
        with self._con_ia({"accion": "cerrar"}), \
             patch.object(cog.control, "cargar_estado", return_value={"abiertas": True}), \
             patch.object(cog.control, "cerrar_entrevistas",
                          return_value={"abiertas": False}), \
             patch.object(cog.control, "confirmacion_cierre", return_value="ok"), \
             patch.object(cog.log_actions, "log_info_discord", AsyncMock()):
            atendido = self._run(cog.manejar_orden(msg, self.bot, config={}))
        self.assertTrue(atendido)

    def test_anuncios_sin_tema_ni_mencion_se_ignora(self):
        msg = self._mensaje(contenido="hola equipo", mentions=[])
        msg.channel.id = cog.control.CANAL_ANUNCIOS_ENTREVISTAS_ID
        self.assertFalse(self._run(cog.manejar_orden(msg, self.bot, config={})))

    def test_registra_el_cambio_en_logs(self):
        msg = self._mensaje(contenido=f"<@{BOT_ID}> abrí las entrevistas")
        log = AsyncMock()
        with self._con_ia({"accion": "abrir"}), \
             patch.object(cog.control, "cargar_estado", return_value={"abiertas": False}), \
             patch.object(cog.control, "abrir_entrevistas",
                          return_value={"abiertas": True}), \
             patch.object(cog.control, "confirmacion_apertura", return_value="ok"), \
             patch.object(cog.log_actions, "log_info_discord", log):
            self._run(cog.manejar_orden(msg, self.bot, config={}))
        log.assert_awaited_once()

    def test_admin_cierra_con_plazo(self):
        msg = self._mensaje()
        orden = {"accion": "cerrar", "hasta": "2026-12-19", "motivo": "", "reply": ""}
        with self._con_ia(orden), \
             patch.object(cog.control, "cargar_estado", return_value={"abiertas": True}), \
             patch.object(cog.control, "cerrar_entrevistas",
                          return_value={"abiertas": False}) as cerrar, \
             patch.object(cog.control, "confirmacion_cierre", return_value="cerradas"):
            atendido = self._run(cog.manejar_orden(msg, self.bot, config={}))
        self.assertTrue(atendido)
        cerrar.assert_called_once_with(
            hasta="2026-12-19", motivo="", actualizado_por=str(ADMIN_ID)
        )
        msg.reply.assert_awaited_once_with("cerradas", mention_author=False)

    def test_admin_abre(self):
        msg = self._mensaje(contenido=f"<@{BOT_ID}> abrí las entrevistas")
        with self._con_ia({"accion": "abrir"}), \
             patch.object(cog.control, "cargar_estado", return_value={"abiertas": False}), \
             patch.object(cog.control, "abrir_entrevistas") as abrir, \
             patch.object(cog.control, "confirmacion_apertura", return_value="abiertas"):
            self._run(cog.manejar_orden(msg, self.bot, config={}))
        abrir.assert_called_once_with(actualizado_por=str(ADMIN_ID))
        msg.reply.assert_awaited_once_with("abiertas", mention_author=False)

    def test_admin_consulta(self):
        msg = self._mensaje(contenido=f"<@{BOT_ID}> ¿cómo están las entrevistas?")
        with self._con_ia({"accion": "consultar"}), \
             patch.object(cog.control, "cargar_estado", return_value={"abiertas": True}), \
             patch.object(cog.control, "mensaje_estado", return_value="están abiertas"):
            self._run(cog.manejar_orden(msg, self.bot, config={}))
        msg.reply.assert_awaited_once_with("están abiertas", mention_author=False)

    def test_accion_ninguna_usa_reply_del_modelo(self):
        msg = self._mensaje(contenido=f"<@{BOT_ID}> qué lindo día")
        with self._con_ia({"accion": "ninguna", "reply": "¿me lo repetís?"}), \
             patch.object(cog.control, "cargar_estado", return_value={"abiertas": True}):
            self._run(cog.manejar_orden(msg, self.bot, config={}))
        msg.reply.assert_awaited_once_with("¿me lo repetís?", mention_author=False)

    def test_ia_no_disponible_pide_reformular(self):
        msg = self._mensaje()
        with self._con_ia(None, ok=False), \
             patch.object(cog.control, "cargar_estado", return_value={"abiertas": True}):
            self._run(cog.manejar_orden(msg, self.bot, config={}))
        self.assertIn("no te entendí", msg.reply.call_args.args[0])

    def test_error_guardando_avisa(self):
        msg = self._mensaje()
        with self._con_ia({"accion": "cerrar"}), \
             patch.object(cog.control, "cargar_estado", return_value={"abiertas": True}), \
             patch.object(cog.control, "cerrar_entrevistas",
                          side_effect=RuntimeError("sin db")):
            self._run(cog.manejar_orden(msg, self.bot, config={}))
        self.assertIn("No pude guardar", msg.reply.call_args.args[0])

    def test_anuncia_cierre_en_canal_de_anuncios(self):
        msg = self._mensaje()
        anuncios = Mock()
        anuncios.send = AsyncMock()
        self.bot.get_channel = Mock(return_value=anuncios)
        orden = {"accion": "cerrar", "hasta": None, "motivo": "", "reply": ""}
        with self._con_ia(orden), \
             patch.object(cog.control, "cargar_estado", return_value={"abiertas": True}), \
             patch.object(cog.control, "cerrar_entrevistas",
                          return_value={"abiertas": False, "hasta": None}), \
             patch.object(cog.control, "confirmacion_cierre", return_value="ok"), \
             patch.object(cog.control, "mensaje_cierre", return_value="anuncio cierre"):
            self._run(cog.manejar_orden(msg, self.bot, config={}))
        anuncios.send.assert_awaited_once_with("anuncio cierre")

    def test_no_anuncia_en_el_mismo_canal(self):
        msg = self._mensaje()
        msg.channel.id = cog.control.CANAL_ANUNCIOS_ENTREVISTAS_ID
        self.bot.get_channel = Mock()
        orden = {"accion": "cerrar", "hasta": None, "motivo": "", "reply": ""}
        with self._con_ia(orden), \
             patch.object(cog.control, "cargar_estado", return_value={"abiertas": True}), \
             patch.object(cog.control, "cerrar_entrevistas",
                          return_value={"abiertas": False, "hasta": None}), \
             patch.object(cog.control, "confirmacion_cierre", return_value="ok"):
            self._run(cog.manejar_orden(msg, self.bot, config={}))
        self.bot.get_channel.assert_not_called()

    def test_sin_cambio_real_no_anuncia(self):
        msg = self._mensaje()
        self.bot.get_channel = Mock()
        orden = {"accion": "abrir", "reply": ""}
        with self._con_ia(orden), \
             patch.object(cog.control, "cargar_estado",
                          return_value={"abiertas": True, "hasta": None}), \
             patch.object(cog.control, "abrir_entrevistas",
                          return_value={"abiertas": True, "hasta": None}), \
             patch.object(cog.control, "confirmacion_apertura", return_value="ok"):
            self._run(cog.manejar_orden(msg, self.bot, config={}))
        self.bot.get_channel.assert_not_called()


class TestReaperturaAutomatica(Base):

    def test_reabre_y_anuncia_al_vencer(self):
        anuncios = Mock()
        anuncios.send = AsyncMock()
        self.bot.get_channel = Mock(return_value=anuncios)
        with patch.object(cog.control, "cargar_estado",
                          return_value={"abiertas": False, "hasta": "2026-12-12"}), \
             patch.object(cog.control, "necesita_reapertura", return_value=True), \
             patch.object(cog.control, "abrir_entrevistas") as abrir, \
             patch.object(cog.control, "mensaje_reapertura", return_value="reapertura"):
            reabrio = self._run(cog._revisar_reapertura(self.bot))
        self.assertTrue(reabrio)
        abrir.assert_called_once_with(actualizado_por="reapertura_automatica")
        anuncios.send.assert_awaited_once_with("reapertura")

    def test_no_reabre_si_no_vencio(self):
        with patch.object(cog.control, "cargar_estado",
                          return_value={"abiertas": False}), \
             patch.object(cog.control, "necesita_reapertura", return_value=False), \
             patch.object(cog.control, "abrir_entrevistas") as abrir:
            self.assertFalse(self._run(cog._revisar_reapertura(self.bot)))
        abrir.assert_not_called()


class TestEsperaReapertura(Base):

    def test_abierto_no_sondea(self):
        self.assertIsNone(cog._timeout_revision({"abiertas": True, "hasta": None}))

    def test_cerrado_sin_fecha_no_sondea(self):
        self.assertIsNone(cog._timeout_revision({"abiertas": False, "hasta": None}))

    def test_cerrado_con_fecha_duerme_hasta_el_plazo(self):
        ahora = datetime(2026, 12, 12, 15, 0, tzinfo=timezone.utc)
        estado = {"abiertas": False, "hasta": ahora + timedelta(minutes=10)}
        self.assertEqual(cog._timeout_revision(estado, ahora), 602.0)

    def test_plazo_vencido_revisa_de_inmediato(self):
        ahora = datetime(2026, 12, 12, 15, 0, tzinfo=timezone.utc)
        estado = {"abiertas": False, "hasta": ahora - timedelta(minutes=1)}
        self.assertEqual(cog._timeout_revision(estado, ahora), 1.0)


if __name__ == "__main__":
    unittest.main()
