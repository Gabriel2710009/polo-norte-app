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

POSTULANTE = 111
STAFF_ORIGINAL = 200
STAFF_NUEVO = 300


def _member(uid, admin=True, roles=None):
    member = Mock(spec=discord.Member)
    member.id = uid
    member.mention = f"<@{uid}>"
    member.roles = roles or []
    member.guild_permissions = Mock()
    member.guild_permissions.administrator = admin
    return member


class Base(unittest.TestCase):

    def setUp(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        cog.active_interviews.clear()
        cog._flow_locks.clear()
        patcher = patch.object(cog, "_persistir_sesion")
        self.persistir = patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(cog.active_interviews.clear)
        self.addCleanup(cog._flow_locks.clear)
        self.addCleanup(self.loop.close)

    def _run(self, coro):
        return self.loop.run_until_complete(coro)

    def _interaction(self, uid, admin=True, roles=None):
        interaction = Mock()
        interaction.user = _member(uid, admin=admin, roles=roles)
        interaction.client = Mock()
        interaction.response.send_message = AsyncMock()
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()
        interaction.original_response = AsyncMock(return_value=Mock(id=42))
        return interaction

    def _session(self, staff=STAFF_ORIGINAL):
        return cog.InterviewSession(
            user_id=POSTULANTE,
            staff_id=staff,
            channel_id=5001,
            guild_id=1,
            questions=[{"key": "q1", "texto": "Pregunta 1"}],
        )

    def _recuperar(self, interaction, session, frescos):
        with patch.object(entrevistas_db, "recuperar_sesion_entrevista",
                          return_value=frescos), \
             patch.object(cog, "mostrar_pregunta_actual",
                          return_value=discord.Embed(title="q")), \
             patch.object(cog, "QuestionView", return_value=Mock()):
            return self._run(cog._recuperar_sesion(
                interaction, Mock(mention="<@111>"), session
            ))

    def test_otro_staff_toma_control_de_sesion_activa(self):
        viva = self._session(staff=STAFF_ORIGINAL)
        cog.active_interviews[POSTULANTE] = viva
        otra = self._session(staff=STAFF_ORIGINAL)
        otra.session_id = viva.session_id
        interaction = self._interaction(STAFF_NUEVO)
        ok = self._recuperar(
            interaction, otra,
            {"estado": "ACTIVA", "session_id": viva.session_id},
        )
        self.assertTrue(ok)
        self.assertEqual(viva.staff_id, STAFF_NUEVO)
        self.assertIs(cog.active_interviews[POSTULANTE], viva)

    def test_staff_con_rol_autorizado_puede_tomar_control(self):
        viva = self._session(staff=STAFF_ORIGINAL)
        cog.active_interviews[POSTULANTE] = viva
        interaction = self._interaction(
            STAFF_NUEVO, admin=False,
            roles=[SimpleNamespace(id=cog.ROL_AUTORIZADO_ID)],
        )
        ok = self._recuperar(
            interaction, viva,
            {"estado": "ACTIVA", "session_id": viva.session_id},
        )
        self.assertTrue(ok)
        self.assertEqual(viva.staff_id, STAFF_NUEVO)

    def test_staff_sin_permiso_no_toma_control(self):
        viva = self._session(staff=STAFF_ORIGINAL)
        cog.active_interviews[POSTULANTE] = viva
        interaction = self._interaction(STAFF_NUEVO, admin=False)
        ok = self._recuperar(
            interaction, viva,
            {"estado": "ACTIVA", "session_id": viva.session_id},
        )
        self.assertFalse(ok)
        self.assertEqual(viva.staff_id, STAFF_ORIGINAL)
        interaction.response.send_message.assert_awaited()

    def test_sesion_desactualizada_no_se_recupera(self):
        session = self._session(staff=STAFF_ORIGINAL)
        interaction = self._interaction(STAFF_NUEVO)
        ok = self._recuperar(
            interaction, session,
            {"estado": "EXPIRADA", "session_id": "otra-sesion"},
        )
        self.assertFalse(ok)
        self.assertEqual(session.staff_id, STAFF_ORIGINAL)

    def test_vista_anterior_queda_invalidada_tras_traspaso(self):
        viva = self._session(staff=STAFF_ORIGINAL)
        cog.active_interviews[POSTULANTE] = viva
        interaction = self._interaction(STAFF_NUEVO)
        self._recuperar(
            interaction, viva,
            {"estado": "ACTIVA", "session_id": viva.session_id},
        )
        vista = cog.QuestionView(viva)
        interaction_viejo = self._interaction(STAFF_ORIGINAL)
        ok = self._run(vista.interaction_check(interaction_viejo))
        self.assertFalse(ok)

    def test_comando_recuperar_permite_a_otro_staff(self):
        interaction = self._interaction(STAFF_NUEVO)
        interaction.guild = Mock()
        usuario = Mock()
        usuario.id = POSTULANTE
        datos = {"estado": "EXPIRADA", "session_id": "s1",
                 "staff_id": str(STAFF_ORIGINAL)}
        sesion = self._session(staff=STAFF_ORIGINAL)
        with patch.object(entrevistas_db, "recuperar_sesion_entrevista",
                          return_value=datos), \
             patch.object(cog, "_datos_a_session", return_value=sesion), \
             patch.object(cog, "_recuperar_sesion",
                          new_callable=AsyncMock, return_value=True) as recuperar:
            self._run(cog.recuperar_entrevista.callback(interaction, usuario))
        recuperar.assert_awaited_once()

    def test_preguntas_ofrece_toma_de_control_si_esta_activa(self):
        viva = self._session(staff=STAFF_ORIGINAL)
        cog.active_interviews[POSTULANTE] = viva
        interaction = self._interaction(STAFF_NUEVO)
        interaction.guild = Mock()
        usuario = Mock()
        usuario.id = POSTULANTE
        usuario.bot = False
        with patch.object(cog, "tiene_permiso_entrevista", return_value=True), \
             patch.object(cog, "RecuperarSesionView") as view:
            self._run(cog.preguntas.callback(interaction, usuario))
        view.assert_called_once_with(viva, usuario)
        interaction.followup.send.assert_awaited()
