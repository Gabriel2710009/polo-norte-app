import asyncio
import os
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.ai_applications import actions

DRY = {"mode": "dry_run", "actions_enabled": False,
       "role_temporal_id": 1352785931131813930,
       "approved_channel_name": "espera-entrevista",
       "supervisor_channel_id": 1414583118198870026}
LIVE = dict(DRY, mode="live", actions_enabled=True)


class _Rol:
    def __ge__(self, other):
        return False



class Base(unittest.TestCase):
    def setUp(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.existe_patch = patch.object(
            actions.db, "existe_accion", return_value=False
        )
        self.existe_patch.start()
        self.existe_respuesta_patch = patch.object(
            actions.db, "existe_respuesta_para_mensaje", return_value=False
        )
        self.existe_respuesta_patch.start()

    def tearDown(self):
        self.existe_respuesta_patch.stop()
        self.existe_patch.stop()
        self.loop.close()

    def _run(self, coro):
        return self.loop.run_until_complete(coro)


class TestAcciones(Base):

    def test_allowlist_rechaza_accion_desconocida(self):
        with self.assertRaises(actions.AccionNoPermitida):
            self._run(actions.ejecutar(
                {"action_type": "BAN_USER", "target_id": "1"}, 1, DRY
            ))

    def test_aviso_de_aprobacion_va_al_canal_de_logs(self):
        with patch.dict(os.environ, {"LOG_CHANNEL_ID": "777"}, clear=False):
            planes = actions.preparar_aprobacion(1, DRY)
        destinos = {p["action_type"]: p["target_id"] for p in planes}
        self.assertEqual(destinos["LOG_RESULT"], "777")
        self.assertNotIn("NOTIFY_STAFF", destinos)

    def test_dry_run_no_toca_discord(self):
        member = Mock()
        member.add_roles = AsyncMock()
        channel = Mock()
        channel.edit = AsyncMock()
        channel.send = AsyncMock()
        with patch.object(actions.db, "registrar_accion", return_value=1) as registrar:
            for plan in actions.preparar_aprobacion(1, DRY):
                res = self._run(actions.ejecutar(
                    plan, 1, DRY, member=member, channel=channel,
                    embed=Mock(), motivo="prueba",
                ))
                self.assertEqual(res["status"], "SIMULADO")
        self.assertEqual(registrar.call_count, 3)
        member.add_roles.assert_not_awaited()
        channel.edit.assert_not_awaited()
        channel.send.assert_not_awaited()

    def test_live_asigna_rol_con_jerarquia(self):
        guild = Mock()
        rol = _Rol()
        guild.get_role.return_value = rol
        guild.me.top_role = object()
        miembro = Mock()
        miembro.guild = guild
        miembro.roles = []
        miembro.add_roles = AsyncMock()
        with patch.object(actions.db, "registrar_accion", return_value=1), \
             patch.object(actions.db, "actualizar_accion"):
            res = self._run(actions.ejecutar(
                {"action_type": "ASSIGN_ROLE", "target_id": str(DRY["role_temporal_id"])},
                1, LIVE, member=miembro,
            ))
        self.assertEqual(res["status"], "EJECUTADO")
        miembro.add_roles.assert_awaited_once()

    def test_live_renombra_canal(self):
        canal = Mock()
        canal.name = "postulacion-1"
        permisos = Mock()
        permisos.manage_channels = True
        canal.permissions_for.return_value = permisos
        canal.edit = AsyncMock()
        with patch.object(actions.db, "registrar_accion", return_value=1), \
             patch.object(actions.db, "actualizar_accion"):
            res = self._run(actions.ejecutar(
                {"action_type": "RENAME_CHANNEL", "target_id": "espera-entrevista"},
                1, LIVE, channel=canal,
            ))
        self.assertEqual(res["status"], "EJECUTADO")
        canal.edit.assert_awaited_once()
        self.assertEqual(canal.edit.call_args.kwargs["name"], "espera-entrevista")

    def test_live_sin_manage_channels_no_renombra(self):
        canal = Mock()
        permisos = Mock()
        permisos.manage_channels = False
        canal.permissions_for.return_value = permisos
        with self.assertRaises(actions.AccionNoPermitida):
            self._run(actions.ejecutar(
                {"action_type": "RENAME_CHANNEL", "target_id": "espera-entrevista"},
                1, LIVE, channel=canal,
            ))
        canal.edit.assert_not_called()

    def test_idempotencia(self):
        with patch.object(actions.db, "registrar_accion", return_value=None):
            res = self._run(actions.ejecutar(
                {"action_type": "LOG_RESULT", "target_id": "1"}, 1, DRY
            ))
        self.assertEqual(res["status"], "SIMULADO")
        self.assertIsNone(res["id"])


class TestRolTemporal(Base):

    def test_dry_run_no_retira_rol(self):
        miembro = Mock()
        miembro.remove_roles = AsyncMock()
        res = self._run(actions.retirar_rol_temporal(miembro, DRY, "prueba"))
        self.assertEqual(res["status"], "SIMULADO")
        miembro.remove_roles.assert_not_awaited()

    def test_live_solo_retira_si_presente_y_jerarquia_ok(self):
        guild = Mock()
        rol = _Rol()
        guild.get_role.return_value = rol
        guild.me.top_role = object()
        miembro = Mock()
        miembro.guild = guild
        miembro.roles = [rol]
        miembro.remove_roles = AsyncMock()
        res = self._run(actions.retirar_rol_temporal(miembro, LIVE, "cierre"))
        self.assertEqual(res["status"], "EJECUTADO")
        miembro.remove_roles.assert_awaited_once()

    def test_rechazo_no_retira_rol_verificado(self):
        temporal = _Rol()
        verificado = _Rol()
        guild = Mock()
        guild.get_role.side_effect = lambda rid: (
            temporal if rid == LIVE["role_temporal_id"] else verificado
        )
        guild.me.top_role = object()
        miembro = Mock()
        miembro.guild = guild
        miembro.roles = [temporal, verificado]
        miembro.remove_roles = AsyncMock()
        res = self._run(actions.retirar_rol_temporal(miembro, LIVE, "rechazo"))
        self.assertEqual(res["status"], "EJECUTADO")
        miembro.remove_roles.assert_awaited_once_with(temporal, reason="rechazo")

    def test_live_sin_rol_no_hace_nada(self):
        guild = Mock()
        guild.get_role.return_value = Mock()
        miembro = Mock()
        miembro.guild = guild
        miembro.roles = []
        miembro.remove_roles = AsyncMock()
        res = self._run(actions.retirar_rol_temporal(miembro, LIVE, "cierre"))
        self.assertEqual(res["status"], "OMITIDO")
        miembro.remove_roles.assert_not_awaited()

    def test_live_restituye_verificado_al_retirar_temporal(self):
        temporal, verificado = _Rol(), _Rol()
        guild = Mock()
        guild.get_role.side_effect = lambda rid: (
            temporal if rid == LIVE["role_temporal_id"] else verificado
        )
        guild.me.top_role = object()
        miembro = Mock()
        miembro.guild = guild
        miembro.roles = [temporal]
        miembro.remove_roles = AsyncMock()
        miembro.add_roles = AsyncMock()
        config = dict(LIVE, verified_role_id=1306131425304514611)
        res = self._run(actions.retirar_rol_temporal(miembro, config, "rechazo"))
        self.assertEqual(res["status"], "EJECUTADO")
        self.assertEqual(res["verified"]["status"], "EJECUTADO")
        miembro.add_roles.assert_awaited_once_with(verificado, reason="rechazo")

    def test_no_duplica_verificado_si_ya_lo_tiene(self):
        temporal, verificado = _Rol(), _Rol()
        guild = Mock()
        guild.get_role.side_effect = lambda rid: (
            temporal if rid == LIVE["role_temporal_id"] else verificado
        )
        guild.me.top_role = object()
        miembro = Mock()
        miembro.guild = guild
        miembro.roles = [temporal, verificado]
        miembro.remove_roles = AsyncMock()
        miembro.add_roles = AsyncMock()
        config = dict(LIVE, verified_role_id=1306131425304514611)
        res = self._run(actions.retirar_rol_temporal(miembro, config, "rechazo"))
        self.assertEqual(res["verified"]["status"], "OMITIDO")
        miembro.add_roles.assert_not_awaited()

    def test_dry_run_no_restituye_verificado(self):
        miembro = Mock()
        miembro.add_roles = AsyncMock()
        config = dict(DRY, verified_role_id=1306131425304514611)
        res = self._run(actions.retirar_rol_temporal(miembro, config, "prueba"))
        self.assertEqual(res["verified"]["status"], "SIMULADO")
        miembro.add_roles.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
