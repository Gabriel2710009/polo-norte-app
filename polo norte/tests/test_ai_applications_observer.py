import asyncio
import os
import sys
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import discord

from cogs import blacklist_cog
from database import ai_applications_db as adb
from services.ai_applications import events, observer as obs
from utils import config_manager


CAT_ID = 9999
CREADO = datetime(2026, 1, 1, tzinfo=timezone.utc)


class Base(unittest.TestCase):

    def setUp(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self._cat_original = blacklist_cog.POSTULACIONES_CATEGORY_ID
        blacklist_cog.POSTULACIONES_CATEGORY_ID = CAT_ID

        self.bot = Mock()
        self.bot.user.id = 999
        self.bot.get_channel.return_value = None
        self.bot.add_listener = Mock()

        self._reset_observer()
        obs._bot = self.bot
        self.channel = self._channel(5001, CAT_ID)
        self.status_patch = patch.object(
            adb, "estado_resumen",
            return_value={
                "aplicaciones": 0, "eventos": 0,
                "pendientes": 0, "ultimo_evento": None,
            },
        )
        self.status_patch.start()
        self.app_patch = patch.object(
            adb, "obtener_aplicacion",
            return_value={
                "id": 1, "channel_id": "5001", "user_id": "111",
                "state": "OBSERVANDO",
            },
        )
        self.app_patch.start()
        self.activas_patch = patch.object(adb, "listar_activas", return_value=[])
        self.activas_patch.start()

    def tearDown(self):
        if obs._debouncer is not None:
            self._run(obs._debouncer.close())
        self.activas_patch.stop()
        self.app_patch.stop()
        self.status_patch.stop()
        obs._initialized = False
        obs._config = dict(config_manager.DEFAULT_AI_APPLICATIONS_CONFIG)
        obs._bot = None
        obs._debouncer = None
        blacklist_cog.POSTULACIONES_CATEGORY_ID = self._cat_original
        self.loop.close()

    def _reset_observer(self):
        obs._bot = None
        obs._config = dict(config_manager.DEFAULT_AI_APPLICATIONS_CONFIG)
        obs._config["enabled"] = True
        # Los tests de observación siguen aislados del pipeline y de envíos reales.
        obs._config["analysis_enabled"] = False
        obs._config["actions_enabled"] = False
        obs._config["mode"] = "dry_run"
        obs._initialized = True
        obs._mode = "dry_run"
        obs._supervisor_status = "DESCONOCIDO"
        obs._debouncer = None
        obs._state = {
            "init_error": None,
            "errors": 0,
            "tickets_observados": 0,
            "eventos_registrados": 0,
        }

    def _channel(self, cid=5001, categoria=CAT_ID):
        ch = Mock()
        ch.id = cid
        ch.category_id = categoria
        ch.guild = Mock()
        ch.guild.id = 1
        ch.send = AsyncMock()
        return ch

    def _mensaje(self, mid=100, contenido="hola", autor=111, canal=None):
        msg = Mock()
        msg.id = mid
        msg.content = contenido
        msg.author = Mock()
        msg.author.id = autor
        msg.author.bot = False
        msg.channel = canal or self.channel
        msg.created_at = CREADO
        msg.edited_at = None
        return msg

    def _run(self, coro):
        return self.loop.run_until_complete(coro)


class TestSetup(Base):

    def test_registra_listeners_y_estado_inicial(self):
        with patch.object(config_manager, "load_ai_applications_config",
                          return_value=dict(obs._config)), \
             patch.object(adb, "init"), \
             patch.object(adb, "listar_pendientes", return_value=[]):
            self._run(obs.setup(self.bot))

        nombres = [c.args[1] for c in self.bot.add_listener.call_args_list]
        self.assertEqual(nombres, [
            "on_message_edit", "on_message_delete",
            "on_raw_message_edit", "on_raw_message_delete",
        ])
        estado = obs.status()
        self.assertTrue(estado["inicializado"])
        self.assertTrue(estado["enabled"])
        self.assertEqual(estado["mode"], "dry_run")
        self.assertEqual(estado["supervisor_status"], "NO_ENCONTRADO")

    def test_supervisor_con_permisos(self):
        ch = Mock(spec=discord.TextChannel)
        ch.id = 1414583118198870026
        ch.guild = Mock()
        ch.guild.me = Mock()
        permisos = Mock()
        permisos.view_channel = True
        permisos.send_messages = True
        ch.permissions_for.return_value = permisos
        self.bot.get_channel.return_value = ch

        with patch.object(config_manager, "load_ai_applications_config",
                          return_value=dict(obs._config)), \
             patch.object(adb, "init"), \
             patch.object(adb, "listar_pendientes", return_value=[]):
            self._run(obs.setup(self.bot))
        self.assertEqual(obs.status()["supervisor_status"], "OK")
        ch.send.assert_not_called()

    def test_init_db_error_deja_modulo_inactivo(self):
        with patch.object(config_manager, "load_ai_applications_config",
                          return_value=dict(obs._config)), \
             patch.object(adb, "init", side_effect=Exception("sin db")):
            self._run(obs.setup(self.bot))
        self.assertFalse(obs.status()["inicializado"])
        self.bot.add_listener.assert_not_called()


class TestDeteccion(Base):

    def test_enabled_false_no_registra_nada(self):
        obs._config["enabled"] = False
        with patch.object(adb, "asegurar_aplicacion") as asegurar:
            resultado = obs.observe_channel(self.channel, self.bot, origen="test")
        self.assertIsNone(resultado)
        asegurar.assert_not_called()

    def test_dentro_y_fuera_de_categoria(self):
        with patch.object(adb, "asegurar_aplicacion",
                          return_value={"id": 7, "channel_id": "5001"}) as asegurar:
            self.assertEqual(
                obs.observe_channel(self.channel, self.bot, origen="test"), 7
            )
            fuera = self._channel(5002, 1234)
            self.assertIsNone(obs.observe_channel(fuera, self.bot, origen="test"))
        asegurar.assert_called_once()


class TestEventos(Base):

    def setUp(self):
        super().setUp()
        self.eventos = []
        obs._debouncer = events.Debouncer(0, lambda c, ids: asyncio.sleep(0))

        def registrar(**kwargs):
            self.eventos.append(kwargs)
            return len(self.eventos)

        self.parches = [
            patch.object(adb, "registrar_evento", side_effect=registrar),
            patch.object(adb, "asegurar_aplicacion",
                         return_value={"id": 1, "channel_id": "5001"}),
            patch.object(adb, "marcar_procesados", return_value=1),
        ]
        for parche in self.parches:
            parche.start()

    def tearDown(self):
        for parche in reversed(self.parches):
            parche.stop()
        super().tearDown()

    def test_mensaje_nuevo_y_exclusiones(self):
        msg = self._mensaje()
        self._run(obs.observe_message(msg, self.bot, es_staff=False))
        self.assertEqual(len(self.eventos), 1)
        self.assertEqual(self.eventos[0]["event_type"], "CREATE")
        self.assertIn("100", self.eventos[0]["dedup_key"])

        msg_bot = self._mensaje(mid=101, autor=999)
        self._run(obs.observe_message(msg_bot, self.bot, es_staff=False))
        msg_staff = self._mensaje(mid=102, autor=222)
        self._run(obs.observe_message(msg_staff, self.bot, es_staff=True))
        self.assertEqual(len(self.eventos), 1)

    def test_dos_mensajes_iguales_generan_claves_distintas(self):
        self._run(obs.observe_message(self._mensaje(mid=100, contenido="igual"), self.bot,
                                      es_staff=False))
        self._run(obs.observe_message(self._mensaje(mid=101, contenido="igual"), self.bot,
                                      es_staff=False))
        self.assertEqual(len(self.eventos), 2)
        self.assertNotEqual(self.eventos[0]["dedup_key"], self.eventos[1]["dedup_key"])

    def test_edicion_y_borrado_conservan_original(self):
        self._run(obs.observe_message(self._mensaje(mid=100), self.bot, es_staff=False))
        after = self._mensaje(mid=100, contenido="corregido")
        after.edited_at = datetime(2026, 1, 2, tzinfo=timezone.utc)
        self._run(obs.on_message_edit(None, after))
        self._run(obs.on_message_delete(self._mensaje(mid=103, contenido="adios")))

        tipos = [e["event_type"] for e in self.eventos]
        self.assertEqual(tipos, ["CREATE", "UPDATE", "DELETE"])
        self.assertEqual(len({e["dedup_key"] for e in self.eventos}), 3)

    def test_raw_omite_cached_y_registra_sin_cache(self):
        payload = SimpleNamespace(
            cached_message=Mock(), message_id=100, channel_id=5001,
            member=SimpleNamespace(id=111, bot=False, roles=[]),
            data={"content": "x", "edited_at": "2026-01-02T00:00:00+00:00",
                  "mentions": []},
        )
        self.bot.get_channel.return_value = self.channel
        self._run(obs.on_raw_message_edit(payload))
        self.assertEqual(self.eventos, [])

        payload.cached_message = None
        self.channel.fetch_message = AsyncMock(side_effect=Exception("no cache"))
        self._run(obs.on_raw_message_edit(payload))
        self.assertEqual(self.eventos[0]["event_type"], "UPDATE")
        self.assertEqual(self.eventos[0]["content"], "x")
        self.assertEqual(self.eventos[0]["version"], "2026-01-02T00:00:00+00:00")

        self._run(obs.on_raw_message_delete(payload))
        self.assertEqual(self.eventos[-1]["event_type"], "DELETE")

    def test_debounce_agrupa_varios_eventos(self):
        mock_flushes = []

        async def flush(c, ids):
            mock_flushes.append((c, set(ids)))

        obs._debouncer = events.Debouncer(0.01, flush)
        for i in range(5):
            self._run(obs.observe_message(self._mensaje(mid=200 + i), self.bot,
                                          es_staff=False))
        self._run(asyncio.sleep(0.08))
        self.assertEqual(len(mock_flushes), 1)
        self.assertEqual(len(mock_flushes[0][1]), 5)


class TestRecuperacionYModo(Base):

    def test_recupera_eventos_pendientes_al_reiniciar(self):
        with patch.object(adb, "listar_pendientes",
                          return_value=[{"application_id": 1, "total": 3}]), \
             patch.object(adb, "marcar_procesados_por_aplicacion", return_value=3) as marcar:
            self._run(obs._recover_pending())
        marcar.assert_called_once_with(1)

    def test_dry_run_sin_modelo_ni_acciones(self):
        with patch.object(config_manager, "load_ai_applications_config",
                          return_value=dict(obs._config)), \
             patch.object(adb, "init"), \
             patch.object(adb, "listar_pendientes", return_value=[]), \
             patch.object(adb, "asegurar_aplicacion",
                          return_value={"id": 1, "channel_id": "5001"}), \
             patch.object(adb, "registrar_evento", return_value=1), \
             patch.object(adb, "marcar_procesados", return_value=1), \
             patch("services.aprobar.ejecutar_aprobacion", new_callable=AsyncMock) as aprobar, \
             patch("urllib.request.urlopen", side_effect=AssertionError("llamada HTTP")):
            self._run(obs.setup(self.bot))
            self._run(obs.observe_message(self._mensaje(), self.bot, es_staff=False))
        aprobar.assert_not_awaited()
        self.channel.send.assert_not_called()
        self.assertEqual(obs.status()["mode"], "dry_run")

    def test_recupera_usuario_del_ticket_tras_reinicio(self):
        app = {"id": 1, "channel_id": "5001", "user_id": None}
        self.bot.get_channel.return_value = Mock()
        with patch.object(adb, "listar_activas", return_value=[app]), \
             patch.object(adb, "actualizar_aplicacion") as actualizar, \
             patch.object(obs, "_identificar_creador", return_value=111):
            self._run(obs._recuperar_usuarios())
        actualizar.assert_called_once_with(1, user_id="111")

    def test_recuperacion_de_usuario_no_consulta_historial_discord(self):
        app = {"id": 1, "channel_id": "5001", "user_id": None}
        canal = Mock()
        canal.history = Mock(side_effect=AssertionError("NO_HISTORIAL_DISCORD"))
        self.bot.get_channel.return_value = canal
        with patch.object(adb, "listar_activas", return_value=[app]), \
             patch.object(adb, "actualizar_aplicacion"), \
             patch.object(obs, "_identificar_creador", return_value=None):
            self._run(obs._recuperar_usuarios())
        canal.history.assert_not_called()

    def test_reprocesa_pendientes_si_analysis_enabled(self):
        obs._config["analysis_enabled"] = True
        with patch.object(adb, "listar_pendientes",
                          return_value=[{"application_id": 1}]), \
             patch.object(adb, "marcar_procesados_por_aplicacion", return_value=1), \
             patch.object(adb, "obtener_aplicacion_por_id",
                          return_value={"id": 1, "channel_id": "5001",
                                        "state": "OBSERVANDO"}), \
             patch.object(obs.pipeline, "procesar", new_callable=AsyncMock) as procesar:
            self._run(obs._recover_pending())
        procesar.assert_awaited_once()

    def test_muestra_escribiendo_mientras_analiza(self):
        class _Typing:
            entrado = False

            async def __aenter__(self):
                _Typing.entrado = True
                return self

            async def __aexit__(self, *args):
                return False

        obs._config["analysis_enabled"] = True
        obs._config["typing_enabled"] = True
        canal = Mock()
        canal.typing.return_value = _Typing()
        self.bot.get_channel.return_value = canal
        with patch.object(adb, "marcar_procesados", return_value=1), \
             patch.object(adb, "obtener_aplicacion",
                          return_value={"id": 1, "state": "OBSERVANDO"}), \
             patch.object(obs.pipeline, "procesar", new_callable=AsyncMock,
                          return_value={"verdict": "APPROVED"}):
            self._run(obs._flush("5001", [1]))
        self.assertTrue(_Typing.entrado)

    def test_contexto_staff_incluye_motivo_de_derivacion(self):
        app = {"id": 1, "state": "HUMAN_REVIEW", "verdict": "HUMAN_REVIEW",
               "user_id": "111"}
        with patch.object(adb, "obtener_campos", return_value={}), \
             patch.object(adb, "obtener_preguntas", return_value=[]), \
             patch.object(adb, "obtener_eventos",
                          return_value=[{"message_id": "1", "author_id": "111",
                                         "content": "hola, ¿cómo va?"}]), \
             patch.object(adb, "listar_acciones",
                          return_value=[{"action_type": "SEND_TICKET_MESSAGE",
                                         "payload": "Estamos revisando."}]), \
             patch.object(adb, "ultima_decision",
                          return_value={"reasons":
                                        ["requisito no cumplido aún: disponibilidad"]}), \
             patch.object(adb, "listar_incidentes",
                          return_value=[{"kind": "INSULT"}]):
            contexto = obs._contexto_ticket(app)
        self.assertIn("disponibilidad", contexto["motivo_derivacion"])
        self.assertIn("INSULT", contexto["motivo_derivacion"])
        self.assertEqual(
            contexto["historial"]["mensajes"],
            [{"autor": "postulante", "texto": "hola, ¿cómo va?"}],
        )
        self.assertEqual(
            contexto["historial"]["ultimas_respuestas_de_polologs"],
            [{"texto": "Estamos revisando."}],
        )

    def test_pausar_guarda_config(self):
        with patch.object(config_manager, "save_ai_applications_config") as guardar:
            obs.set_enabled(False, "admin")
        guardar.assert_called_once()
        self.assertFalse(obs._config["enabled"])


class TestNombreCanalOrdenado(unittest.TestCase):
    """El renombrado toma solo el nombre, nunca la orden que viene detrás."""

    def test_corta_en_conjuncion(self):
        self.assertEqual(
            obs._nombre_canal_ordenado(
                "cambia el ticket a cerrado-abandono y rechaza la postulación"
            ),
            "cerrado-abandono",
        )

    def test_corta_en_salto_de_linea(self):
        self.assertEqual(
            obs._nombre_canal_ordenado(
                "cambia el ticket a cerrado-abandono\n\nY rechaza la postulación."
            ),
            "cerrado-abandono",
        )

    def test_nombre_con_guiones_se_conserva(self):
        self.assertEqual(
            obs._nombre_canal_ordenado("renombrá el canal a test-completado"),
            "test-completado",
        )

    def test_sin_orden_de_renombrar(self):
        self.assertIsNone(
            obs._nombre_canal_ordenado("rechaza la postulación")
        )


class TestRechazoStaff(Base):

    def test_rechazo_en_postulacion_ya_archivada_avisa(self):
        app = {"id": 1, "state": "ARCHIVADO", "user_id": "111"}
        message = Mock()
        message.channel = Mock()
        message.channel.id = 5001
        message.author.id = 123
        message.id = 900
        with patch.object(obs, "_config",
                          {"actions_enabled": True, "mode": "live"}), \
             patch.object(obs, "_confirmar_staff",
                          AsyncMock(return_value=None)) as avisar:
            salida = self._run(obs._rechazar_por_staff(app, message))
        self.assertEqual(salida, {"status": "YA_CERRADA"})
        avisar.assert_awaited_once()
        self.assertIn("ya estaba cerrada", avisar.call_args.args[2])


if __name__ == "__main__":
    unittest.main()
