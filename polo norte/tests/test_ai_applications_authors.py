import asyncio
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import discord

from services.ai_applications import authors, observer, pipeline

VERIFICADO = 1306131425304514611
BOT_ID = 999
CANAL_ID = 5001
POSTULANTE = "111"
APP = {
    "id": 1, "channel_id": str(CANAL_ID), "user_id": POSTULANTE,
    "state": "OBSERVANDO",
}


class Base(unittest.TestCase):

    def setUp(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.eventos = []
        self.respuestas = []
        self.notificar_logs = AsyncMock()
        self.bot = Mock()
        self.bot.user.id = BOT_ID
        self._config_original = observer._config
        observer._config = dict(observer._config, analysis_enabled=False)
        observer._confirmaciones_pendientes.clear()

        self._cat_original = None

        def registrar(**kwargs):
            self.eventos.append(kwargs)
            return len(self.eventos)

        async def responder(app_id, canal, config, texto, proposito,
                            aprobacion_validada=False, referencia=None,
                            reply_to=None, bot=None):
            self.respuestas.append({
                "proposito": proposito, "texto": texto,
                "referencia": referencia, "app_id": app_id,
                "reply_to": reply_to,
                "aprobacion_validada": aprobacion_validada,
            })
            return {"status": "SIMULADO"}

        self.parches = [
            patch.object(observer, "_active", return_value=True),
            patch.object(observer, "_bot", self.bot),
            patch.object(observer, "_app_del_canal", return_value=dict(APP)),
            patch.object(observer, "observe_channel", return_value=1),
            patch.object(observer.ai_applications_db, "registrar_evento",
                         side_effect=registrar),
            patch.object(observer.notifications, "enviar_mensaje_ticket",
                         side_effect=responder),
            patch.object(observer.ai_applications_db, "registrar_incidente",
                         return_value=1),
            patch.object(observer.ai_applications_db, "listar_incidentes",
                         return_value=[]),
            patch.object(observer.ai_applications_db, "actualizar_aplicacion"),
            patch.object(observer.ai_applications_db, "registrar_accion",
                         return_value=1),
            patch.object(observer.notifications, "notificar_logs",
                         self.notificar_logs),
            patch.object(observer.ai_applications_db, "obtener_campos",
                         return_value={}),
            patch.object(observer.ai_applications_db, "obtener_preguntas",
                         return_value=[]),
            patch.object(observer.ai_applications_db, "ultima_decision",
                         return_value=None),
            patch.object(observer.ai_applications_db, "obtener_eventos",
                         return_value=[]),
            patch.object(observer.ai_applications_db, "listar_acciones",
                         return_value=[]),
            patch.object(observer.pipeline, "_verificar_blacklist",
                         return_value=(False, True)),
        ]
        for p in self.parches:
            p.start()

    def tearDown(self):
        for p in reversed(self.parches):
            p.stop()
        observer._config = self._config_original
        observer._confirmaciones_pendientes.clear()
        self.loop.close()

    def _run(self, coro):
        return self.loop.run_until_complete(coro)

    def _rol(self, rid):
        return SimpleNamespace(id=rid)

    def _autor(self, uid, roles=None, admin=False, manage_roles=False, bot=False):
        autor = Mock(spec=discord.Member)
        autor.id = uid
        autor.bot = bot
        autor.display_name = f"user{uid}"
        autor.roles = roles or []
        autor.guild_permissions = Mock()
        autor.guild_permissions.administrator = admin
        autor.guild_permissions.manage_roles = manage_roles
        return autor

    def _mensaje(self, autor, mencion=False, contenido="Edad OOC: 20"):
        msg = Mock()
        msg.id = 123
        msg.content = contenido
        msg.author = autor
        msg.mentions = [SimpleNamespace(id=BOT_ID)] if mencion else []
        msg.reference = None
        msg.channel = Mock()
        msg.channel.id = CANAL_ID
        msg.channel.category_id = 1
        msg.channel.guild = Mock()
        msg.channel.guild.id = 1
        msg.created_at = None
        return msg

    def _procesar(self, mensaje, es_staff=None):
        return self._run(observer.observe_message(
            mensaje, self.bot, es_staff=es_staff
        ))


class TestPoliticaAutor(Base):

    def test_01_postulante_sin_verificado_responde(self):
        self._procesar(self._mensaje(self._autor(int(POSTULANTE))))
        self.assertEqual(len(self.eventos), 1)
        self.assertEqual(self.eventos[0]["autor_categoria"], "POSTULANTE")
        self.assertEqual(self.respuestas, [])

    def test_02_usuario_verificado_responde(self):
        autor = self._autor(222, roles=[self._rol(VERIFICADO)])
        self._procesar(self._mensaje(autor))
        self.assertEqual(len(self.eventos), 1)
        self.assertEqual(self.eventos[0]["autor_categoria"], "VERIFICADO")

    def test_03_administrador_sin_mencion_no_responde(self):
        autor = self._autor(333, admin=True)
        self._procesar(self._mensaje(autor), es_staff=True)
        self.assertEqual(self.eventos, [])
        self.assertEqual(self.respuestas, [])

    def test_04_administrador_con_mencion_responde_puntualmente(self):
        autor = self._autor(333, admin=True)
        self._procesar(self._mensaje(autor, mencion=True), es_staff=True)
        self.assertEqual(self.eventos, [])
        self.assertEqual(len(self.respuestas), 1)
        self.assertEqual(self.respuestas[0]["proposito"], "ANSWER")
        self.assertIn("mencion:123", self.respuestas[0]["referencia"])

    def test_05_staff_sin_mencion_no_responde(self):
        autor = self._autor(444, manage_roles=True)
        self._procesar(self._mensaje(autor), es_staff=True)
        self.assertEqual(self.eventos, [])
        self.assertEqual(self.respuestas, [])

    def test_06_staff_con_mencion_responde_puntualmente(self):
        autor = self._autor(444, manage_roles=True)
        self._procesar(self._mensaje(autor, mencion=True), es_staff=True)
        self.assertEqual(self.eventos, [])
        self.assertEqual(len(self.respuestas), 1)

    def test_07_usuario_comun_sin_mencion_no_responde(self):
        self._procesar(self._mensaje(self._autor(555)))
        self.assertEqual(self.eventos, [])
        self.assertEqual(self.respuestas, [])

    def test_08_usuario_comun_con_mencion_responde_puntualmente(self):
        self._procesar(self._mensaje(self._autor(555), mencion=True))
        self.assertEqual(self.eventos, [])
        self.assertEqual(len(self.respuestas), 1)
        self.assertEqual(self.respuestas[0]["app_id"], 1)

    def test_09_nombre_escrito_no_cuenta_como_mencion(self):
        mensaje = self._mensaje(
            self._autor(555), contenido="PoloLogsBot, ¿cuáles son los requisitos?"
        )
        self._procesar(mensaje)
        self.assertEqual(self.eventos, [])
        self.assertEqual(self.respuestas, [])

    def test_10_tercero_nunca_modifica_datos_del_postulante(self):
        autor = self._autor(555, admin=True)
        with patch.object(observer, "observe_channel") as observar, \
             patch.object(observer.ai_applications_db, "actualizar_aplicacion") as actualizar:
            self._procesar(self._mensaje(autor, mencion=True), es_staff=True)
        observar.assert_not_called()
        actualizar.assert_not_called()
        self.assertEqual(self.eventos, [])

    def test_11_mensaje_del_propio_bot_no_genera_respuesta(self):
        autor = self._autor(BOT_ID, bot=True)
        self._procesar(self._mensaje(autor, mencion=True))
        self.assertEqual(self.eventos, [])
        self.assertEqual(self.respuestas, [])

    def test_postulante_con_otros_roles_sigue_conversando(self):
        autor = self._autor(int(POSTULANTE), admin=True,
                            roles=[self._rol(VERIFICADO)])
        self._procesar(self._mensaje(autor), es_staff=True)
        self.assertEqual(len(self.eventos), 1)
        self.assertEqual(self.eventos[0]["autor_categoria"], "POSTULANTE")

    def test_verificado_no_es_administrador(self):
        clasificacion = authors.clasificar(
            self._mensaje(self._autor(222, roles=[self._rol(VERIFICADO)])),
            self.bot, APP, {}
        )
        self.assertTrue(clasificacion["es_verificado"])
        self.assertFalse(clasificacion["es_staff"])
        self.assertFalse(clasificacion["es_postulante"])


class TestActivacionYDerivacion(Base):

    def test_intencion_de_aprobacion(self):
        self.assertTrue(authors.es_orden_de_aprobacion("Aprueba la entrevista escrita"))
        self.assertTrue(authors.es_orden_de_aprobacion("aprobá la postulación"))
        self.assertFalse(authors.es_orden_de_aprobacion("¿Está aprobada?"))
        self.assertFalse(authors.es_orden_de_aprobacion("no apruebes nada"))

    def test_intencion_de_rechazo_y_blacklist(self):
        self.assertTrue(authors.es_orden_de_rechazo("Rechaza la postulación"))
        self.assertTrue(authors.es_orden_de_rechazo("cerrá la postulación"))
        self.assertTrue(authors.es_orden_de_rechazo("cerra la postulacion"))
        self.assertTrue(authors.es_orden_de_rechazo("cerrar la entrevista"))
        self.assertFalse(authors.es_orden_de_rechazo("cerrá el ticket"))
        self.assertFalse(authors.es_orden_de_rechazo("no cierres la postulación"))
        self.assertFalse(authors.es_orden_de_rechazo("¿cierro la postulación?"))
        self.assertFalse(authors.es_orden_de_rechazo("¿Lo rechazamos?"))
        self.assertTrue(authors.es_orden_de_blacklist("Ponelo en blacklist por scam"))
        self.assertFalse(authors.es_orden_de_blacklist("¿Lo pongo en blacklist?"))
        self.assertFalse(authors.es_orden_de_blacklist("no lo blacklistees"))
        self.assertTrue(authors.es_orden_de_desblacklist("Sacalo de la blacklist"))
        self.assertFalse(authors.es_orden_de_desblacklist("Ponelo en blacklist"))
        self.assertFalse(
            authors.es_orden_de_desblacklist("no lo saques de la blacklist")
        )

    def _referencia_al_bot(self, mensaje):
        mensaje.reference = SimpleNamespace(
            resolved=SimpleNamespace(author=SimpleNamespace(id=BOT_ID))
        )
        return mensaje

    def test_responder_al_bot_activa_a_administrador(self):
        mensaje = self._referencia_al_bot(
            self._mensaje(self._autor(333, admin=True), contenido="¿cómo va?")
        )
        self._procesar(mensaje, es_staff=True)
        self.assertEqual(self.eventos, [])
        self.assertEqual(len(self.respuestas), 1)
        self.assertEqual(self.respuestas[0]["proposito"], "ANSWER")

    def test_responder_al_bot_activa_a_staff(self):
        mensaje = self._referencia_al_bot(
            self._mensaje(self._autor(444, manage_roles=True), contenido="¿estado?")
        )
        self._procesar(mensaje, es_staff=True)
        self.assertEqual(self.eventos, [])
        self.assertEqual(len(self.respuestas), 1)

    def test_responder_al_bot_activa_a_usuario_comun(self):
        mensaje = self._referencia_al_bot(self._mensaje(self._autor(555)))
        self._procesar(mensaje)
        self.assertEqual(self.eventos, [])
        self.assertEqual(len(self.respuestas), 1)

    def test_toma_de_control_humana_frena_y_audita(self):
        mensaje = self._mensaje(
            self._autor(333, admin=True),
            mencion=True,
            contenido="@PoloLogs me encargo yo a partir de aquí",
        )
        self._procesar(mensaje, es_staff=True)
        self.assertEqual(self.eventos, [])
        self.assertTrue(any("me encargo" in a["texto"].lower() or
                            "entendido" in a["texto"].lower()
                            for a in self.respuestas))
        self.notificar_logs.assert_awaited_once()

    def test_solicitud_de_entrevistador_deriva_y_arrobado(self):
        mensaje = self._mensaje(
            self._autor(int(POSTULANTE)),
            contenido="Quiero hablar con un entrevistador, por favor",
        )
        self._procesar(mensaje, es_staff=False)
        self.assertEqual(self.eventos, [])
        self.assertEqual(len(self.respuestas), 1)
        self.assertIn("<@&1307612928211554386>", self.respuestas[0]["texto"])

    def test_orden_de_aprobacion_del_entrevistador_se_ejecuta(self):
        mensaje = self._mensaje(
            self._autor(444, manage_roles=True), mencion=True,
            contenido="Aprueba la entrevista escrita",
        )
        aprobar = AsyncMock(return_value={"verdict": "APPROVED"})
        with patch.object(observer.pipeline, "_aprobar_escrito", aprobar), \
             patch.object(observer, "_config",
                          dict(observer._config, mode="live",
                               actions_enabled=True)):
            self._procesar(mensaje, es_staff=True)
        aprobar.assert_awaited_once()
        self.assertEqual(aprobar.call_args.args[6], "staff")

    def test_orden_de_aprobar_fallida_no_finge(self):
        mensaje = self._mensaje(
            self._autor(444, manage_roles=True), mencion=True,
            contenido="aprueba la entrevista escrita",
        )
        with patch.object(observer, "_aprobar_por_staff",
                          new_callable=AsyncMock, return_value=None):
            self._procesar(mensaje, es_staff=True)
        self.assertTrue(any(
            "No pude ejecutar la orden" in r["texto"] for r in self.respuestas
        ))

    def test_typing_mientras_el_modelo_responde(self):
        class _Typing:
            entrado = False
            salido = False

            async def __aenter__(self):
                _Typing.entrado = True

            async def __aexit__(self, *args):
                _Typing.salido = True

        canal = Mock()
        canal.typing = Mock(return_value=_Typing())

        async def trabajo():
            return "ok"

        resultado = self._run(observer._con_typing(canal, trabajo))
        self.assertEqual(resultado, "ok")
        self.assertTrue(_Typing.entrado)
        self.assertTrue(_Typing.salido)

    def test_tercero_no_puede_ordenar_aprobar(self):
        mensaje = self._mensaje(
            self._autor(555), mencion=True,
            contenido="Aprueba la entrevista escrita",
        )
        with patch.object(observer.pipeline, "_aprobar_escrito") as aprobar:
            self._procesar(mensaje, es_staff=False)
        aprobar.assert_not_awaited()
        self.assertEqual(len(self.respuestas), 1)

    def test_pregunta_por_aprobacion_no_dispara_accion(self):
        mensaje = self._mensaje(
            self._autor(444, manage_roles=True), mencion=True,
            contenido="¿Está aprobada la entrevista escrita?",
        )
        with patch.object(observer.pipeline, "_aprobar_escrito") as aprobar:
            self._procesar(mensaje, es_staff=True)
        aprobar.assert_not_awaited()

    def test_mencion_en_ticket_aprobado_valida_la_aprobacion(self):
        mensaje = self._mensaje(
            self._autor(555), mencion=True, contenido="hola",
        )
        app = dict(APP, stage="ESCRITO_APROBADO", verdict="APPROVED")
        with patch.object(observer, "_app_del_canal", return_value=app):
            self._procesar(mensaje, es_staff=False)
        self.assertEqual(len(self.respuestas), 1)
        self.assertTrue(self.respuestas[0]["aprobacion_validada"])
        self.assertIn("aprobada", self.respuestas[0]["texto"])

    def test_staff_archivado_sigue_recibiendo_chat(self):
        app = dict(APP, state="ARCHIVADO")
        mensaje = self._mensaje(
            self._autor(444, manage_roles=True), mencion=True, contenido="hola"
        )
        with patch.object(observer, "_app_del_canal", return_value=app):
            self._procesar(mensaje, es_staff=True)
        self.assertEqual(len(self.respuestas), 1)

    def _chat(self, contenido, accion, cita=None, nombre_canal=None):
        observer._config = dict(observer._config, analysis_enabled=True)
        mensaje = self._mensaje(
            self._autor(444, manage_roles=True), mencion=True, contenido=contenido
        )
        chat = AsyncMock(return_value={
            "ok": True, "reply": "ok", "error": None,
            "data": {"staff_action": {
                "name": accion, "motivo": None, "cita": cita or contenido,
                "nombre_canal": nombre_canal,
            }},
        })
        return mensaje, chat

    def test_modelo_propone_rechazo_y_pide_confirmacion(self):
        mensaje, chat = self._chat("mandalo a volar", "rechazar")
        with patch.object(observer.provider, "disponible", return_value=True), \
             patch.object(observer.provider, "chat", new=chat), \
             patch.object(observer.lifecycle, "al_rechazar_por_staff",
                          new_callable=AsyncMock) as rechazar:
            self._procesar(mensaje, es_staff=True)
        rechazar.assert_not_awaited()
        self.assertIn("rechaza la postulación", self.respuestas[0]["texto"])

    def test_modelo_propone_aprobar_y_ejecuta(self):
        mensaje, chat = self._chat("dale luz verde al pibe", "aprobar")
        with patch.object(observer.provider, "disponible", return_value=True), \
             patch.object(observer.provider, "chat", new=chat), \
             patch.object(observer, "_config",
                          dict(observer._config, mode="live",
                               actions_enabled=True)), \
             patch.object(observer.pipeline, "_aprobar_escrito",
                          new_callable=AsyncMock,
                          return_value={"verdict": "APPROVED"}) as aprobar:
            self._procesar(mensaje, es_staff=True)
        aprobar.assert_awaited_once()

    def test_staff_pregunta_que_falta_sin_modelo_y_en_tercera_persona(self):
        # Regresión 2026-12-26: el staff recibía la lista como postulante
        # y con campos ya cargados contados como faltantes.
        observer._config = dict(observer._config, analysis_enabled=True)
        mensaje = self._mensaje(
            self._autor(444, manage_roles=True), mencion=True,
            contenido="¿qué le falta?",
        )
        campos = {
            "edad_ooc": {"normalized_value": "17"},
            "cualidades": {"normalized_value": "activo y paciente"},
            "mafia_banda": {"normalized_value": "no"},
            "tiempo_servidor": {"normalized_value": "365"},
        }
        chat = AsyncMock(return_value={
            "ok": True, "reply": "te falta todo", "error": None, "data": {},
        })
        with patch.object(observer.provider, "disponible", return_value=True), \
             patch.object(observer.provider, "chat", new=chat), \
             patch.object(observer.ai_applications_db, "obtener_campos",
                          return_value=campos):
            self._procesar(mensaje, es_staff=True)
        chat.assert_not_awaited()
        self.assertEqual(len(self.respuestas), 1)
        texto = self.respuestas[0]["texto"]
        self.assertIn("al postulante le falta", texto)
        self.assertIn("nombre IC", texto)
        self.assertNotIn("Te falta", texto)
        self.assertNotIn("edad fuera de personaje", texto)

    def test_orden_de_renombrar_canal_se_ejecuta(self):
        mensaje, chat = self._chat(
            "cambiale el nombre a Test Closed", "ninguna",
            nombre_canal="Test Closed",
        )
        mensaje.channel.name = "ticket-123"
        mensaje.channel.edit = AsyncMock()
        with patch.object(observer.provider, "disponible", return_value=True), \
             patch.object(observer.provider, "chat", new=chat), \
             patch.object(observer, "_config",
                          dict(observer._config, mode="live",
                               actions_enabled=True)):
            self._procesar(mensaje, es_staff=True)
        mensaje.channel.edit.assert_awaited_once_with(
            name="test-closed", reason="Orden de staff"
        )
        self.assertTrue(any(
            "renombrado a `test-closed`" in r["texto"] for r in self.respuestas
        ))

    def test_orden_de_rechazar_y_renombrar_canal(self):
        mensaje, chat = self._chat(
            "Rechaza la postu y cambia el ticket a, test-completado",
            "rechazar", nombre_canal="test-completado",
        )
        mensaje.channel.name = "ticket-123"
        mensaje.channel.edit = AsyncMock()
        with patch.object(observer.provider, "disponible", return_value=True), \
             patch.object(observer.provider, "chat", new=chat), \
             patch.object(observer, "_config",
                          dict(observer._config, mode="live",
                               actions_enabled=True)), \
             patch.object(observer.lifecycle, "al_rechazar_por_staff",
                          new_callable=AsyncMock,
                          return_value={"rol": {"status": "SIMULADO"}}) as rechazar:
            self._procesar(mensaje, es_staff=True)
        mensaje.channel.edit.assert_awaited_once_with(
            name="test-completado", reason="Orden de staff"
        )
        rechazar.assert_awaited_once()
        self.assertTrue(any(
            "postulación quedó cerrada" in r["texto"] for r in self.respuestas
        ))

    def test_rename_fallido_avisa_sin_fingir(self):
        mensaje, chat = self._chat(
            "cambiale el nombre a test-closed", "ninguna",
            nombre_canal="test-closed",
        )
        mensaje.channel.name = "ticket-123"
        mensaje.channel.edit = AsyncMock(side_effect=Exception("sin permisos"))
        with patch.object(observer.provider, "disponible", return_value=True), \
             patch.object(observer.provider, "chat", new=chat), \
             patch.object(observer, "_config",
                          dict(observer._config, mode="live",
                               actions_enabled=True)):
            self._procesar(mensaje, es_staff=True)
        self.assertTrue(any(
            "No pude renombrar el canal" in r["texto"] for r in self.respuestas
        ))

    def test_contexto_reciente_se_incluye_en_payload(self):
        mensaje, chat = self._chat("quitalo", "ninguna")
        recientes = [
            {"content": "hola", "author_id": "999"},
            {"content": "mis datos", "author_id": str(POSTULANTE)},
            {"content": "blacklist al pibe", "author_id": "444"},
        ]
        with patch.object(observer.provider, "disponible", return_value=True), \
             patch.object(observer.provider, "chat", new=chat), \
             patch.object(observer.ai_applications_db, "obtener_eventos",
                          return_value=recientes):
            self._procesar(mensaje, es_staff=True)
        payload = chat.call_args.args[0]
        autores = [m["autor"] for m in payload["conversacion_reciente"]]
        self.assertEqual(autores, ["PoloLogs", "Postulante", "Otro"])

    def test_modelo_puede_proponer_unblacklist_por_contexto(self):
        mensaje, chat = self._chat("quitalo", "unblacklist")
        quitar = AsyncMock(return_value={
            "eliminado": True, "tenia_rol": False, "rol_ok": True,
        })
        with patch.object(observer.provider, "disponible", return_value=True), \
             patch.object(observer.provider, "chat", new=chat), \
             patch.object(observer, "_config",
                          dict(observer._config, mode="live",
                               actions_enabled=True)), \
             patch("cogs.blacklist_cog.quitar_blacklist", quitar):
            self._procesar(mensaje, es_staff=True)
        quitar.assert_awaited_once()
        self.assertTrue(any(
            "registro quedó retirado" in r["texto"] for r in self.respuestas
        ))

    def test_aprobar_en_ticket_archivado_lo_reabre(self):
        app = dict(APP, state="ARCHIVADO", stage="ESCRITO_APROBADO")
        mensaje = self._mensaje(
            self._autor(444, manage_roles=True), mencion=True,
            contenido="Aprobá la etapa escrita",
        )
        with patch.object(observer, "_app_del_canal", return_value=app), \
             patch.object(observer, "_config",
                          dict(observer._config, mode="live",
                               actions_enabled=True)), \
             patch.object(observer.pipeline, "_aprobar_escrito",
                          new_callable=AsyncMock,
                          return_value={"verdict": "APPROVED"}) as aprobar:
            self._procesar(mensaje, es_staff=True)
        aprobar.assert_awaited_once()
        self.assertEqual(app["state"], "OBSERVANDO")
        self.assertIsNone(app.get("stage"))

    def test_confirmacion_generica_si_el_texto_es_rechazado(self):
        mensaje = self._mensaje(self._autor(444), mencion=True, contenido="x")
        enviar = AsyncMock(side_effect=[
            Exception("mensaje_invalido:aprobacion_no_validada"),
            {"status": "SIMULADO"},
        ])
        with patch.object(observer.notifications, "enviar_mensaje_ticket",
                          enviar):
            res = self._run(observer._confirmar_staff(
                dict(APP), mensaje, "ya está aprobada", "prueba"
            ))
        self.assertEqual(res, {"status": "SIMULADO"})
        self.assertEqual(enviar.await_count, 2)
        self.assertIn("No pude ejecutar la acción", enviar.call_args.args[3])

    def test_propuesta_del_modelo_ignorada_si_es_pregunta(self):
        mensaje, chat = self._chat("¿lo rechazo?", "rechazar", cita="lo rechazo")
        with patch.object(observer.provider, "disponible", return_value=True), \
             patch.object(observer.provider, "chat", new=chat), \
             patch.object(observer.lifecycle, "al_rechazar_por_staff",
                          new_callable=AsyncMock) as rechazar:
            self._procesar(mensaje, es_staff=True)
        rechazar.assert_not_awaited()
        self.assertNotIn("rechaza la postulación", self.respuestas[0]["texto"])

    def test_propuesta_del_modelo_ignorada_sin_cita_real(self):
        mensaje, chat = self._chat(
            "hola que tal", "blacklist", cita="ponelo en blacklist"
        )
        with patch.object(observer.provider, "disponible", return_value=True), \
             patch.object(observer.provider, "chat", new=chat), \
             patch("cogs.blacklist_cog.aplicar_blacklist",
                   new_callable=AsyncMock) as aplicar:
            self._procesar(mensaje, es_staff=True)
        aplicar.assert_not_awaited()

    def test_mientras_espera_confirmacion_no_responde_otros_mensajes(self):
        mensaje, chat = self._chat("mandalo a la lista negra", "blacklist")
        aplicar = AsyncMock(return_value={
            "creado": True, "es_member": True, "rol_ok": True,
        })
        with patch.object(observer.provider, "disponible", return_value=True), \
             patch.object(observer.provider, "chat", new=chat), \
             patch.object(observer, "_config",
                          dict(observer._config, mode="live",
                               actions_enabled=True)), \
             patch("cogs.blacklist_cog.aplicar_blacklist", aplicar):
            self._procesar(mensaje, es_staff=True)
            self.assertEqual(len(self.respuestas), 1)

            otro = self._mensaje(
                self._autor(444, manage_roles=True), mencion=True,
                contenido="hola",
            )
            self._procesar(otro, es_staff=True)
            self.assertEqual(len(self.respuestas), 1)  # silencio

            confirmacion = self._mensaje(
                self._autor(444, manage_roles=True), mencion=True,
                contenido="blacklist",
            )
            self._procesar(confirmacion, es_staff=True)
        aplicar.assert_awaited_once()
        self.assertEqual(len(self.respuestas), 2)  # confirmación + acuse
        self.assertNotIn(5001, observer._confirmaciones_pendientes)

    def test_staff_ordena_blacklist_y_se_aplica(self):
        autor = self._autor(444, manage_roles=True)
        mensaje = self._mensaje(
            autor, mencion=True, contenido="Ponelo en blacklist por scam"
        )
        miembro = Mock(id=int(POSTULANTE))
        mensaje.channel.guild.get_member = Mock(return_value=miembro)
        aplicar = AsyncMock(return_value={
            "creado": True, "es_member": True, "rol_ok": True,
        })
        with patch.object(observer, "_config",
                          dict(observer._config, mode="live",
                               actions_enabled=True)), \
             patch.object(observer.ai_applications_db, "obtener_campos",
                          return_value={"nombre_ic": {
                              "normalized_value": "lolete perez"}}), \
             patch.object(observer.ai_applications_db, "obtener_eventos",
                          return_value=[{"message_id": "1",
                                         "content": "Nombre IC: lolete perez"}]), \
             patch("cogs.blacklist_cog.aplicar_blacklist", aplicar):
            self._procesar(mensaje, es_staff=True)
        aplicar.assert_awaited_once()
        args = aplicar.call_args.args
        self.assertEqual(args[3], POSTULANTE)
        self.assertEqual(args[5], "scam")
        self.assertEqual(args[6], "lolete perez")
        self.assertTrue(any(
            "registro quedó aplicado" in r["texto"] for r in self.respuestas
        ))

    def test_staff_ordena_blacklist_en_ticket_archivado(self):
        autor = self._autor(444, manage_roles=True)
        mensaje = self._mensaje(
            autor, mencion=True, contenido="Blacklist al pibe por prueba"
        )
        mensaje.channel.guild.get_member = Mock(
            return_value=Mock(id=int(POSTULANTE))
        )
        aplicar = AsyncMock(return_value={
            "creado": True, "es_member": True, "rol_ok": True,
        })
        with patch.object(observer, "_config",
                          dict(observer._config, mode="live",
                               actions_enabled=True)), \
             patch.object(observer, "_app_del_canal",
                          return_value=dict(APP, state="ARCHIVADO")), \
             patch("cogs.blacklist_cog.aplicar_blacklist", aplicar):
            self._procesar(mensaje, es_staff=True)
        aplicar.assert_awaited_once()

    def test_staff_ordena_desblacklist_y_se_ejecuta(self):
        mensaje = self._mensaje(
            self._autor(444, manage_roles=True), mencion=True,
            contenido="Sacalo de la blacklist",
        )
        quitar = AsyncMock(return_value={
            "eliminado": True, "tenia_rol": True, "rol_ok": True,
        })
        with patch.object(observer, "_config",
                          dict(observer._config, mode="live",
                               actions_enabled=True)), \
             patch("cogs.blacklist_cog.quitar_blacklist", quitar):
            self._procesar(mensaje, es_staff=True)
        quitar.assert_awaited_once()
        self.assertTrue(any(
            "registro quedó retirado" in r["texto"] for r in self.respuestas
        ))

    def test_pendiente_de_blacklist_se_cancela_si_pide_sacar(self):
        mensaje, chat = self._chat("mandalo a la lista negra", "blacklist")
        quitar = AsyncMock(return_value={
            "eliminado": True, "tenia_rol": True, "rol_ok": True,
        })
        with patch.object(observer.provider, "disponible", return_value=True), \
             patch.object(observer.provider, "chat", new=chat), \
             patch.object(observer, "_config",
                          dict(observer._config, mode="live",
                               actions_enabled=True)), \
             patch("cogs.blacklist_cog.quitar_blacklist", quitar), \
             patch("cogs.blacklist_cog.aplicar_blacklist") as aplicar:
            self._procesar(mensaje, es_staff=True)
            otro = self._mensaje(
                self._autor(444, manage_roles=True), mencion=True,
                contenido="saca la blacklist",
            )
            self._procesar(otro, es_staff=True)
        quitar.assert_awaited_once()
        aplicar.assert_not_awaited()

    def test_staff_ordena_rechazar_y_se_ejecuta(self):
        mensaje = self._mensaje(
            self._autor(444, manage_roles=True), mencion=True,
            contenido="Rechaza la postulación",
        )
        rechazar = AsyncMock(return_value={"rol": {"status": "SIMULADO"}})
        with patch.object(observer, "_config",
                          dict(observer._config, mode="live",
                               actions_enabled=True)), \
             patch.object(observer.lifecycle, "al_rechazar_por_staff", rechazar):
            self._procesar(mensaje, es_staff=True)
        rechazar.assert_awaited_once()
        self.assertEqual(
            self.respuestas[0]["texto"], observer.messages.compose_rejection()
        )
        self.assertTrue(any(
            "postulación quedó cerrada" in r["texto"] for r in self.respuestas
        ))

    def test_reanudar_deshace_archivado(self):
        app = {"id": 1, "state": "ARCHIVADO", "channel_id": "5001",
               "stage": "ESCRITO_APROBADO"}
        actualizar = Mock()
        with patch.object(observer.ai_applications_db, "actualizar_aplicacion",
                          actualizar), \
             patch.object(observer.ai_applications_db, "listar_incidentes",
                          return_value=[]), \
             patch.object(observer.ai_applications_db, "registrar_accion"), \
             patch.object(observer.notifications, "enviar_mensaje_ticket",
                          AsyncMock()), \
             patch.object(observer.notifications, "notificar_logs", AsyncMock()):
            ok = self._run(observer.reanudar_ticket(
                app, 333, None, canal=Mock()
            ))
        self.assertTrue(ok)
        kwargs = actualizar.call_args.kwargs
        self.assertEqual(kwargs["state"], "OBSERVANDO")
        self.assertIsNone(kwargs["archived_at"])
        self.assertIsNone(kwargs["purge_after"])
        # Reabrir invalida la etapa del ciclo cerrado.
        self.assertIsNone(kwargs["stage"])

    def test_reanudar_pausado_conserva_etapa(self):
        app = {"id": 1, "state": "PAUSADO", "channel_id": "5001",
               "stage": "ESCRITO_APROBADO"}
        actualizar = Mock()
        with patch.object(observer.ai_applications_db, "actualizar_aplicacion",
                          actualizar), \
             patch.object(observer.ai_applications_db, "listar_incidentes",
                          return_value=[]), \
             patch.object(observer.ai_applications_db, "registrar_accion"), \
             patch.object(observer.notifications, "enviar_mensaje_ticket",
                          AsyncMock()), \
             patch.object(observer.notifications, "notificar_logs", AsyncMock()):
            ok = self._run(observer.reanudar_ticket(
                app, 333, None, canal=Mock()
            ))
        self.assertTrue(ok)
        # Despausar no invalida una aprobación vigente.
        self.assertNotIn("stage", actualizar.call_args.kwargs)

    def test_blacklist_invalida_etapa_aprobada(self):
        mensaje = self._mensaje(
            self._autor(444, manage_roles=True), mencion=True,
            contenido="Ponelo en blacklist por scam",
        )
        mensaje.channel.guild.get_member = Mock(
            return_value=Mock(id=int(POSTULANTE))
        )
        aplicar = AsyncMock(return_value={
            "creado": True, "es_member": True, "rol_ok": True,
        })
        actualizar = Mock()
        with patch.object(observer, "_config",
                          dict(observer._config, mode="live",
                               actions_enabled=True)), \
             patch.object(observer, "_app_del_canal",
                          return_value=dict(APP, stage="ESCRITO_APROBADO")), \
             patch.object(observer.ai_applications_db, "actualizar_aplicacion",
                          actualizar), \
             patch("cogs.blacklist_cog.aplicar_blacklist", aplicar):
            self._procesar(mensaje, es_staff=True)
        aplicar.assert_awaited_once()
        self.assertIsNone(actualizar.call_args.kwargs.get("stage"))

    def test_no_aprueba_si_esta_en_blacklist(self):
        mensaje = self._mensaje(
            self._autor(444, manage_roles=True), mencion=True,
            contenido="Aprobá la postulación",
        )
        with patch.object(observer.pipeline, "_verificar_blacklist",
                          return_value=(True, True)), \
             patch.object(observer, "_config",
                          dict(observer._config, mode="live",
                               actions_enabled=True)), \
             patch.object(observer.pipeline, "_aprobar_escrito",
                          new_callable=AsyncMock) as aprobar:
            self._procesar(mensaje, es_staff=True)
        aprobar.assert_not_awaited()
        self.assertTrue(any(
            "blacklist" in r["texto"] for r in self.respuestas
        ))

    def test_staff_entrevistador_puede_reanudar_escribiendo_al_bot(self):
        rol_id = int(observer._config.get(
            "interviewer_role_id", 1307612928211554386
        ))
        mensaje = self._mensaje(
            self._autor(444, roles=[self._rol(rol_id)]), mencion=True,
            contenido="@PoloLogs reanudar, seguí por favor",
        )
        with patch.object(
            observer, "_app_del_canal",
            return_value={"id": 1, "channel_id": "5001",
                          "user_id": POSTULANTE, "state": "ARCHIVADO"},
        ), patch.object(observer, "reanudar_ticket",
                        new_callable=AsyncMock) as reanudar:
            self._procesar(mensaje, es_staff=True)
        reanudar.assert_awaited_once()

    def test_admin_puede_reanudar_escribiendo_al_bot(self):
        mensaje = self._mensaje(
            self._autor(333, admin=True), mencion=True,
            contenido="@PoloLogs reanudar, seguí por favor",
        )
        with patch.object(
            observer, "_app_del_canal",
            return_value={"id": 1, "channel_id": "5001",
                          "user_id": POSTULANTE, "state": "BLOQUEADO"},
        ), patch.object(observer, "reanudar_ticket",
                        new_callable=AsyncMock) as reanudar:
            self._procesar(mensaje, es_staff=True)
        reanudar.assert_awaited_once()
        self.assertEqual(self.eventos, [])

    def test_staff_recibe_contexto_del_ticket_al_mencionar(self):
        mensaje = self._mensaje(
            self._autor(444, manage_roles=True), mencion=True,
            contenido="¿cómo viene este ticket?",
        )
        with patch.object(observer.ai_applications_db, "obtener_campos",
                          return_value={"edad_ooc": {"normalized_value": "20"}}), \
             patch.object(observer.ai_applications_db, "obtener_preguntas",
                          return_value=[{"question_text": "¿Tu horario?",
                                         "answered_at": None}]):
            self._procesar(mensaje, es_staff=True)
        texto = self.respuestas[0]["texto"]
        self.assertIn("Mirá", texto)
        self.assertIn("edad", texto)
        self.assertIn("¿Tu horario?", texto)
        self.assertNotIn("OBSERVANDO", texto)
        self.assertEqual(self.eventos, [])

    def _contexto_derivado(self):
        return [
            patch.object(observer, "_app_del_canal",
                         return_value=dict(APP, state="HUMAN_REVIEW",
                                           verdict="HUMAN_REVIEW")),
            patch.object(observer.ai_applications_db, "ultima_decision",
                         return_value={"reasons":
                                       ["incidente de seguridad: INSULT"]}),
            patch.object(observer.ai_applications_db, "listar_incidentes",
                         return_value=[{"kind": "INSULT"}]),
            patch.object(observer.ai_applications_db, "obtener_campos",
                         return_value={}),
            patch.object(observer.ai_applications_db, "obtener_preguntas",
                         return_value=[{"question_text": "¿Tu horario?",
                                        "answered_at": None}]),
        ]

    def test_staff_en_revision_recibe_motivo_real_y_no_las_preguntas_del_postulante(self):
        observer._config["analysis_enabled"] = True
        mensaje = self._mensaje(
            self._autor(444, manage_roles=True), mencion=True,
            contenido="¿por qué lo derivaste?",
        )
        chat = AsyncMock(return_value={
            "ok": True, "error": None, "reply": "Te pregunto por tu horario."
        })
        parches = self._contexto_derivado() + [
            patch.object(observer.provider, "disponible", return_value=True),
            patch.object(observer.provider, "chat", new=chat),
        ]
        for p in parches:
            p.start()
        try:
            self._procesar(mensaje, es_staff=True)
        finally:
            for p in reversed(parches):
                p.stop()
        chat.assert_not_awaited()
        texto = self.respuestas[0]["texto"]
        self.assertIn("INSULT", texto)
        self.assertNotIn("¿Tu horario?", texto)

    def test_staff_en_revision_payload_no_es_postulante(self):
        observer._config["analysis_enabled"] = True
        mensaje = self._mensaje(
            self._autor(444, manage_roles=True), mencion=True,
            contenido="¿cómo va el ticket?",
        )
        chat = AsyncMock(return_value={
            "ok": True, "error": None, "reply": "Sigue en revisión."
        })
        parches = self._contexto_derivado() + [
            patch.object(observer.provider, "disponible", return_value=True),
            patch.object(observer.provider, "chat", new=chat),
        ]
        for p in parches:
            p.start()
        try:
            self._procesar(mensaje, es_staff=True)
        finally:
            for p in reversed(parches):
                p.stop()
        payload = chat.call_args.args[0]
        self.assertEqual(payload["interlocutor"]["categoria"], "STAFF")
        self.assertFalse(payload["interlocutor"]["es_postulante"])
        self.assertIn("preguntas_pendientes_del_postulante", payload["contexto"])
        self.assertNotIn("preguntas", payload["contexto"])
        self.assertIn("INSULT", payload["contexto"]["motivo_derivacion"])

    def test_tercero_en_revision_no_recibe_respuesta(self):
        app = dict(APP, state="HUMAN_REVIEW", verdict="HUMAN_REVIEW")
        with patch.object(observer, "_app_del_canal", return_value=app):
            self._procesar(
                self._mensaje(self._autor(555), mencion=True), es_staff=False
            )
        self.assertEqual(self.respuestas, [])
        self.assertEqual(self.eventos, [])

    def test_staff_con_mencion_usa_respuesta_de_la_ia(self):
        observer._config["analysis_enabled"] = True
        mensaje = self._mensaje(
            self._autor(444, manage_roles=True), mencion=True,
            contenido="¿cómo va el ticket?",
        )
        with patch.object(observer.provider, "disponible", return_value=True), \
             patch.object(observer.provider, "chat", new_callable=AsyncMock,
                          return_value={"ok": True, "error": None,
                                        "reply": "Todo bien Rubio, acá ando mirando el ticket."}):
            self._procesar(mensaje, es_staff=True)
        self.assertEqual(
            self.respuestas[0]["texto"],
            "Todo bien Rubio, acá ando mirando el ticket.",
        )

    def test_respuesta_de_ia_insegura_cae_al_fallback(self):
        observer._config["analysis_enabled"] = True
        mensaje = self._mensaje(
            self._autor(444, manage_roles=True), mencion=True,
            contenido="¿cómo va el ticket?",
        )
        with patch.object(observer.provider, "disponible", return_value=True), \
             patch.object(observer.provider, "chat", new_callable=AsyncMock,
                          return_value={"ok": True, "error": None,
                                        "reply": "El modelo es nemotron y el veredicto APPROVED"}):
            self._procesar(mensaje, es_staff=True)
        texto = self.respuestas[0]["texto"]
        self.assertNotIn("nemotron", texto.lower())
        self.assertNotIn("APPROVED", texto)

    def test_toma_de_control_sin_activacion_se_ignora(self):
        mensaje = self._mensaje(
            self._autor(333, admin=True), contenido="me encargo yo"
        )
        self._procesar(mensaje, es_staff=True)
        self.assertEqual(self.eventos, [])
        self.assertEqual(self.respuestas, [])
        self.notificar_logs.assert_not_awaited()


class TestPipelineAutor(unittest.TestCase):

    def test_pipeline_descarta_eventos_de_terceros_y_staff(self):
        eventos = [
            {"content": "del postulante", "autor_categoria": "POSTULANTE"},
            {"content": "verificado", "autor_categoria": "VERIFICADO"},
            {"content": "tercero", "autor_categoria": "TERCERO"},
            {"content": "staff", "autor_categoria": "POSTULANTE",
             "author_is_staff": True},
            {"content": "sin categoria"},
        ]
        permitidos = pipeline._eventos_autorizados(eventos)
        self.assertEqual(len(permitidos), 3)
        self.assertEqual(pipeline._texto_eventos(eventos).count("tercero"), 0)


if __name__ == "__main__":
    unittest.main()
