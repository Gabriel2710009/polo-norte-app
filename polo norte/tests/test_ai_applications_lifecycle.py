import asyncio
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import discord

from cogs import ai_applications_cog as cog
from database import entrevistas_db
from services.ai_applications import lifecycle, retention

CONFIG = {"role_temporal_id": 1352785931131813930, "retention_days": 7}


class Base(unittest.TestCase):
    def setUp(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.session = SimpleNamespace(
            user_id=111, channel_id=5001, guild_id=1, estado="FINALIZADA"
        )

    def tearDown(self):
        self.loop.close()

    def _run(self, coro):
        return self.loop.run_until_complete(coro)


class TestCicloRol(Base):

    def test_aprobado_no_retira_rol_porque_ya_lo_hace_el_flujo_aprobado(self):
        with patch.object(lifecycle.actions, "retirar_rol_temporal",
                          new_callable=AsyncMock) as retirar, \
             patch.object(lifecycle.db, "obtener_aplicacion",
                          return_value={"id": 1, "verdict": "APPROVED"}), \
             patch.object(lifecycle.db, "archivar_aplicacion") as archivar:
            res = self._run(lifecycle.al_finalizar_entrevista(
                self.session, {"resultado": "APROBADO"}, CONFIG
            ))
        retirar.assert_not_awaited()
        archivar.assert_called_once()
        self.assertEqual(res["rol"], "YA_RETIRADO_POR_FLUJO_APROBADO")

    def test_no_aprobado_retira_rol_y_archiva(self):
        self.session.intento = entrevistas_db.MAX_INTENTOS
        with patch.object(lifecycle.actions, "retirar_rol_temporal",
                          new_callable=AsyncMock, return_value={"status": "SIMULADO"}) as retirar, \
             patch.object(lifecycle.db, "obtener_aplicacion", return_value={"id": 1}), \
             patch.object(lifecycle.db, "archivar_aplicacion"):
            res = self._run(lifecycle.al_finalizar_entrevista(
                self.session, {"resultado": "NO_APROBADO"}, CONFIG
            ))
        retirar.assert_awaited_once()
        self.assertEqual(res["rol"]["status"], "SIMULADO")

    def test_no_aprobado_con_intentos_restantes_conserva_rol_y_ticket(self):
        for intento in (1, 2):
            self.session.intento = intento
            with patch.object(lifecycle.actions, "retirar_rol_temporal",
                              new_callable=AsyncMock) as retirar, \
                 patch.object(lifecycle.db, "archivar_aplicacion") as archivar:
                res = self._run(lifecycle.al_finalizar_entrevista(
                    self.session, {"resultado": "NO_APROBADO"}, CONFIG
                ))
            retirar.assert_not_awaited()
            archivar.assert_not_called()
            self.assertEqual(res["rol"], "CONSERVADO_HASTA_AGOTAR_INTENTOS")
            self.assertEqual(res["intento"], intento)

    def test_no_aprobado_sin_intento_conocido_se_trata_como_final(self):
        with patch.object(lifecycle.actions, "retirar_rol_temporal",
                          new_callable=AsyncMock, return_value={"status": "SIMULADO"}) as retirar, \
             patch.object(lifecycle.db, "obtener_aplicacion", return_value={"id": 1}), \
             patch.object(lifecycle.db, "archivar_aplicacion"):
            self._run(lifecycle.al_finalizar_entrevista(
                self.session, {"resultado": "NO_APROBADO"}, CONFIG
            ))
        retirar.assert_awaited_once()

    def test_cancelacion_explicita_retira_rol(self):
        with patch.object(lifecycle.actions, "retirar_rol_temporal",
                          new_callable=AsyncMock, return_value={"status": "SIMULADO"}) as retirar, \
             patch.object(lifecycle.db, "obtener_aplicacion", return_value={"id": 1}), \
             patch.object(lifecycle.db, "archivar_aplicacion"):
            self._run(lifecycle.al_cancelar_entrevista(self.session, CONFIG))
        retirar.assert_awaited_once()

    def test_rechazo_por_staff_retira_rol_y_archiva(self):
        with patch.object(lifecycle.db, "obtener_aplicacion_por_id",
                          return_value={"id": 1, "user_id": "111", "guild_id": "1"}), \
             patch.object(lifecycle.actions, "retirar_rol_temporal",
                          new_callable=AsyncMock,
                          return_value={"status": "SIMULADO"}) as retirar, \
             patch.object(lifecycle.db, "archivar_aplicacion") as archivar:
            salida = self._run(lifecycle.al_rechazar_por_staff(
                1, CONFIG, handled_by=999, motivo="test"
            ))
        retirar.assert_awaited_once()
        archivar.assert_called_once()
        self.assertEqual(archivar.call_args.kwargs["verdict"], "RECHAZADO_STAFF")
        self.assertEqual(salida["rol"]["status"], "SIMULADO")

    def test_cierre_admin_retira_y_archiva(self):
        with patch.object(lifecycle.db, "obtener_aplicacion_por_id",
                          return_value={"id": 1, "user_id": "111", "guild_id": "1"}):
            with patch.object(lifecycle.actions, "retirar_rol_temporal",
                              new_callable=AsyncMock, return_value={"status": "SIMULADO"}) as retirar, \
                 patch.object(lifecycle.db, "archivar_aplicacion") as archivar:
                self._run(lifecycle.al_cerrar_por_administrador(
                    1, CONFIG, handled_by=999
                ))
        retirar.assert_awaited_once()
        archivar.assert_called_once()


class TestRetencion(Base):

    def test_sesion_expirada_deriva_sin_retirar_rol(self):
        app = {"id": 1, "channel_id": "5001", "user_id": "111",
               "verdict": "APPROVED", "state": "OBSERVANDO"}
        with patch.object(retention.db, "listar_activas", return_value=[app]), \
             patch.object(retention.db, "actualizar_aplicacion") as actualizar, \
             patch.object(retention.notifications, "enviar_mensaje_ticket",
                          new_callable=AsyncMock) as notificar, \
             patch("database.entrevistas_db.recuperar_sesion_entrevista",
                   return_value={"estado": "EXPIRADA"}), \
             patch.object(lifecycle.actions, "retirar_rol_temporal",
                          new_callable=AsyncMock) as retirar:
            total = self._run(retention.reconcile(None, CONFIG))
        self.assertEqual(total, 1)
        self.assertEqual(actualizar.call_args.kwargs["state"], "HUMAN_REVIEW")
        notificar.assert_awaited_once()
        retirar.assert_not_awaited()

    def test_sesion_activa_no_deriva(self):
        app = {"id": 1, "user_id": "111", "verdict": "APPROVED",
               "state": "OBSERVANDO"}
        with patch.object(retention.db, "listar_activas", return_value=[app]), \
             patch.object(retention.db, "actualizar_aplicacion") as actualizar, \
             patch("database.entrevistas_db.recuperar_sesion_entrevista",
                   return_value={"estado": "ACTIVA"}):
            total = self._run(retention.reconcile(None, CONFIG))
        self.assertEqual(total, 1)
        actualizar.assert_not_called()

    def test_purga_conserva_auditoria(self):
        with patch.object(retention.db, "listar_para_purgar", return_value=[1]), \
             patch.object(retention.db, "purgar_conversacion", return_value=5) as purgar:
            total = retention.purgar_vencidas()
        self.assertEqual(total, 5)
        purgar.assert_called_once_with(1)


class TestComandos(Base):

    def _interaction(self, admin=True, roles=None):
        inter = Mock()
        inter.guild = Mock()
        inter.user = Mock(spec=discord.Member)
        inter.user.id = 999
        inter.user.mention = "<@999>"
        inter.user.guild_permissions.administrator = admin
        inter.user.roles = roles or []
        inter.response.send_message = AsyncMock()
        return inter

    def test_reanudar_rechaza_no_admin(self):
        inter = self._interaction(admin=False)
        self._run(cog.ai_reanudar.callback(inter, confirmar="REANUDAR", ticket="1"))
        args = inter.response.send_message.call_args.args[0]
        self.assertIn("Administrador", args)

    def test_reanudar_permite_rol_entrevistador(self):
        rol_id = int(cog.ai_observer._config.get(
            "interviewer_role_id", 1307612928211554386
        ))
        inter = self._interaction(
            admin=False, roles=[SimpleNamespace(id=rol_id)]
        )
        app = {"id": 1, "channel_id": "5001", "state": "ARCHIVADO"}
        with patch.object(cog, "_resolver_app_interaction", return_value=app), \
             patch.object(cog.ai_observer, "reanudar_ticket",
                          new_callable=AsyncMock) as reanudar:
            self._run(cog.ai_reanudar.callback(
                inter, confirmar="REANUDAR", ticket="5001"
            ))
        reanudar.assert_awaited_once()

    def test_reanudar_exige_confirmacion_exacta(self):
        inter = self._interaction()
        self._run(cog.ai_reanudar.callback(inter, confirmar="si", ticket="1"))
        self.assertIn("REANUDAR", inter.response.send_message.call_args.args[0])

    def test_reanudar_admin_y_confirmacion(self):
        inter = self._interaction()
        app = {"id": 1, "channel_id": "5001", "state": "BLOQUEADO"}
        with patch.object(cog, "_resolver_app", return_value=app), \
             patch.object(cog.ai_observer, "reanudar_ticket",
                          new_callable=AsyncMock) as reanudar:
            self._run(cog.ai_reanudar.callback(inter, confirmar="REANUDAR", ticket="5001"))
        reanudar.assert_awaited_once()
        self.assertEqual(reanudar.await_args.args[1], 999)

    def test_pausar_con_canal_pausa_el_ticket(self):
        inter = self._interaction()
        canal = Mock()
        canal.id = 5001
        with patch.object(cog, "_resolver_app",
                          return_value={"id": 1, "channel_id": "5001"}), \
             patch.object(cog.ai_db, "actualizar_aplicacion") as actualizar, \
             patch.object(cog.ai_observer, "set_enabled") as set_enabled:
            self._run(cog.ai_pausar.callback(inter, canal=canal, motivo="prueba"))
        actualizar.assert_called_once_with(1, state="PAUSADO")
        set_enabled.assert_not_called()

    def test_pausar_sin_canal_pausa_global(self):
        inter = self._interaction()
        with patch.object(cog.ai_observer, "set_enabled") as set_enabled:
            self._run(cog.ai_pausar.callback(inter))
        set_enabled.assert_called_once_with(False, 999)

    def test_cerrar_rechaza_no_admin(self):
        inter = self._interaction(admin=False)
        self._run(cog.ai_cerrar.callback(inter, confirmar="CERRAR", ticket="1"))
        self.assertIn("Administrador", inter.response.send_message.call_args.args[0])

    def test_cerrar_admin_llama_a_lifecycle(self):
        inter = self._interaction()
        with patch.object(cog, "_resolver_app",
                          return_value={"id": 1, "channel_id": "5001"}), \
             patch.object(cog.lifecycle, "al_cerrar_por_administrador",
                          new_callable=AsyncMock,
                          return_value={"rol": {"status": "SIMULADO"}}) as cerrar:
            self._run(cog.ai_cerrar.callback(inter, confirmar="CERRAR", ticket="5001"))
        cerrar.assert_awaited_once()

    def test_setup_registra_cinco_comandos(self):
        bot = Mock()
        bot.add_listener = Mock()
        bot.get_channel.return_value = None
        bot.tree.add_command = Mock()
        with patch("cogs.ai_applications_cog.ai_observer.setup",
                   new_callable=AsyncMock):
            self._run(cog.setup(bot))
        self.assertEqual(bot.tree.add_command.call_count, 5)


if __name__ == "__main__":
    unittest.main()
