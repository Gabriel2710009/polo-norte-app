"""Recordatorio 24/48 hs tras rechazo oral: solo avisos, sin cerrar ticket.

Verifica la ventana de 24 hs (aviso al postulante), la de 48 hs (renombre a
`espera-entrevista-48h` + aviso al entrevistador con recomendación de cierre),
la idempotencia (un aviso por ventana) y que nada cambia de estado: no se
archiva, no se restablecen intentos ni se tocan sesiones.
"""

import asyncio
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import discord

from cogs import entrevistas_cog as cog
from database import entrevistas_db
from services.ai_applications import messages

AHORA = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
CONFIG = {
    "recordatorio_48h_enabled": True,
    "recordatorio_48h_hours": 48,
    "recordatorio_48h_channel_name": "espera-entrevista-48h",
    "interviewer_role_id": 1307612928211554386,
}


def _fila(horas_atras, aviso24=None, aviso48=None):
    return {
        "usuario_id": "111",
        "cantidad_intentos": 1,
        "ultimo_intento": AHORA - timedelta(hours=horas_atras),
        "canal_id": "5001",
        "staff_id": "999",
        "aviso_24h_at": aviso24,
        "aviso_48h_at": aviso48,
    }


class Base(unittest.TestCase):
    def setUp(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        cog.active_interviews.clear()

    def tearDown(self):
        cog.active_interviews.clear()
        self.loop.close()

    def _run(self, coro):
        return self.loop.run_until_complete(coro)

    def _canal(self, nombre="espera-entrevista"):
        canal = Mock(spec=discord.TextChannel)
        canal.name = nombre
        canal.send = AsyncMock()
        canal.edit = AsyncMock()
        canal.permissions_for.return_value = Mock(manage_channels=True)
        return canal

    def _revisar(self, fila, canal, config=None, sesion=None):
        bot = Mock()
        bot.get_channel.return_value = canal
        with patch.object(entrevistas_db, "listar_intentos_para_recordatorio",
                          return_value=[fila]) as listar, \
             patch.object(entrevistas_db, "recuperar_sesion_entrevista",
                          return_value=sesion), \
             patch.object(entrevistas_db, "marcar_aviso_recordatorio") as marcar, \
             patch.object(entrevistas_db, "restablecer_intentos") as restablecer, \
             patch("utils.config_manager.load_ai_applications_config",
                   return_value=config or CONFIG):
            enviados = self._run(cog._revisar_recordatorios(bot))
        return enviados, listar, marcar, restablecer


class TestAccionPura(unittest.TestCase):
    def test_ventanas(self):
        self.assertIsNone(cog._accion_recordatorio(_fila(1), AHORA))
        self.assertIsNone(cog._accion_recordatorio(_fila(23), AHORA))
        self.assertEqual(cog._accion_recordatorio(_fila(24), AHORA), "24h")
        self.assertEqual(cog._accion_recordatorio(_fila(47), AHORA), "24h")
        self.assertEqual(cog._accion_recordatorio(_fila(48), AHORA), "48h")
        # Pasado de largo: saltea el aviso de 24 hs, va directo al de 48 hs.
        self.assertEqual(cog._accion_recordatorio(_fila(72), AHORA), "48h")

    def test_ya_avisado_no_repite(self):
        self.assertIsNone(cog._accion_recordatorio(
            _fila(30, aviso24=AHORA), AHORA))
        self.assertIsNone(cog._accion_recordatorio(
            _fila(72, aviso24=AHORA, aviso48=AHORA), AHORA))

    def test_sin_reloj_no_actua(self):
        fila = _fila(72)
        fila["ultimo_intento"] = None
        self.assertIsNone(cog._accion_recordatorio(fila, AHORA))


class TestRevisar(Base):
    def test_aviso_24h_al_postulante_sin_renombrar(self):
        canal = self._canal()
        fila = _fila(30)
        fila["ultimo_intento"] = datetime.now(timezone.utc) - timedelta(hours=30)
        enviados, _listar, marcar, restablecer = self._revisar(fila, canal)
        self.assertEqual(enviados, 1)
        canal.edit.assert_not_called()
        contenido = canal.send.call_args.args[0]
        self.assertIn("<@111>", contenido)
        self.assertIn("18 hs", contenido)
        self.assertNotIn("<@&", contenido)
        marcar.assert_called_once_with("111", "24h")
        restablecer.assert_not_called()

    def test_aviso_48h_renombra_y_recomienda_sin_cerrar(self):
        canal = self._canal()
        fila = _fila(50)
        fila["ultimo_intento"] = datetime.now(timezone.utc) - timedelta(hours=50)
        enviados, _listar, marcar, restablecer = self._revisar(fila, canal)
        self.assertEqual(enviados, 1)
        canal.edit.assert_called_once()
        self.assertEqual(canal.edit.call_args.kwargs["name"],
                         "espera-entrevista-48h")
        contenido = canal.send.call_args.args[0]
        self.assertIn("<@&1307612928211554386>", contenido)
        self.assertIn("Recomendación", contenido)
        self.assertIn("no lo cierra automáticamente", contenido)
        marcar.assert_called_once_with("111", "48h")
        restablecer.assert_not_called()

    def test_48h_ya_renombrado_no_repite_renombre(self):
        canal = self._canal(nombre="espera-entrevista-48h")
        fila = _fila(50)
        fila["ultimo_intento"] = datetime.now(timezone.utc) - timedelta(hours=50)
        enviados, _listar, marcar, _r = self._revisar(fila, canal)
        self.assertEqual(enviados, 1)
        canal.edit.assert_not_called()
        marcar.assert_called_once_with("111", "48h")

    def test_sesion_activa_no_avisa(self):
        canal = self._canal()
        fila = _fila(50)
        fila["ultimo_intento"] = datetime.now(timezone.utc) - timedelta(hours=50)
        enviados, _l, marcar, _r = self._revisar(
            fila, canal, sesion={"estado": "ACTIVA"})
        self.assertEqual(enviados, 0)
        canal.send.assert_not_called()
        canal.edit.assert_not_called()
        marcar.assert_not_called()

    def test_deshabilitado_no_revisa(self):
        canal = self._canal()
        enviados, listar, marcar, _r = self._revisar(
            _fila(72), canal,
            config={**CONFIG, "recordatorio_48h_enabled": False})
        self.assertEqual(enviados, 0)
        listar.assert_not_called()
        canal.send.assert_not_called()
        marcar.assert_not_called()


class TestMensajes(unittest.TestCase):
    def test_24h_valida_con_mencion_del_postulante(self):
        texto = messages.compose_recordatorio_24h("111", 18)
        ok, motivo = messages.validar_mensaje(
            texto, "RECORDATORIO_24H", {"recordatorio_user_id": "111"})
        self.assertTrue(ok, motivo)

    def test_48h_valida_con_mencion_del_rol(self):
        texto = messages.compose_recordatorio_48h(CONFIG)
        ok, motivo = messages.validar_mensaje(texto, "RECORDATORIO_48H", CONFIG)
        self.assertTrue(ok, motivo)

    def test_48h_sin_rol_en_config_no_autoriza(self):
        texto = messages.compose_recordatorio_48h(CONFIG)
        ok, _motivo = messages.validar_mensaje(
            texto, "RECORDATORIO_48H", {"interviewer_role_id": 1})
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
