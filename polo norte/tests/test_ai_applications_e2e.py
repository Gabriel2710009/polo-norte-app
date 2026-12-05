"""End-to-end del ciclo de una postulación, en memoria.

Escrito aprobado por el pipeline -> desenlace de la entrevista oral:
  * no aprobada: retira el rol temporal (simulado) y archiva;
  * aprobada: el flujo existente ya retira el rol, no se duplica;
  * sesión expirada: deriva a revisión SIN retirar el rol.
"""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.ai_applications import lifecycle, pipeline, retention
from tests.test_ai_applications_pipeline import Base, CONFIG, MENSAJE_LIMPIO


class TestCicloCompleto(Base):

    def setUp(self):
        super().setUp()
        self.session = SimpleNamespace(
            user_id=111, channel_id=5001, guild_id=1, estado="FINALIZADA"
        )

    def _escribir_aprobado(self):
        self.eventos = [self._evento(MENSAJE_LIMPIO, mid="100")]
        res = self._run(pipeline.procesar(1, CONFIG))
        self.assertEqual(res["verdict"], "APPROVED")
        self.assertEqual(self.aprobacion.await_count, 0)

    def _oral(self, resultado):
        with patch.object(lifecycle.db, "obtener_aplicacion",
                          return_value={"id": 1, "channel_id": "5001",
                                        "user_id": "111"}):
            with patch.object(lifecycle.db, "archivar_aplicacion") as archivar, \
                 patch.object(lifecycle.actions, "retirar_rol_temporal",
                              new_callable=AsyncMock,
                              return_value={"status": "SIMULADO"}) as retirar:
                salida = self._run(lifecycle.al_finalizar_entrevista(
                    self.session, {"resultado": resultado}, CONFIG
                ))
        return salida, retirar, archivar

    def test_escrito_aprobado_y_oral_no_aprobada_retira_rol(self):
        self._escribir_aprobado()
        salida, retirar, archivar = self._oral("NO_APROBADO")
        retirar.assert_awaited_once()
        archivar.assert_called_once()
        self.assertEqual(salida["rol"]["status"], "SIMULADO")

    def test_escrito_aprobado_y_oral_aprobada_no_duplica_retiro(self):
        self._escribir_aprobado()
        salida, retirar, archivar = self._oral("APROBADO")
        retirar.assert_not_awaited()
        archivar.assert_called_once()
        self.assertEqual(salida["rol"], "YA_RETIRADO_POR_FLUJO_APROBADO")

    def test_sesion_expirada_deriva_sin_retirar_rol(self):
        app = {"id": 1, "channel_id": "5001", "user_id": "111",
               "verdict": "APPROVED", "state": "OBSERVANDO"}
        with patch.object(retention.db, "listar_activas", return_value=[app]), \
             patch.object(retention.db, "actualizar_aplicacion") as actualizar, \
             patch.object(retention.notifications, "enviar_mensaje_ticket",
                          new_callable=AsyncMock) as avisar, \
             patch("database.entrevistas_db.recuperar_sesion_entrevista",
                   return_value={"estado": "EXPIRADA"}), \
             patch.object(lifecycle.actions, "retirar_rol_temporal",
                          new_callable=AsyncMock) as retirar:
            total = self._run(retention.reconcile(None, CONFIG))
        self.assertEqual(total, 1)
        self.assertEqual(actualizar.call_args.kwargs["state"], "HUMAN_REVIEW")
        avisar.assert_awaited_once()
        retirar.assert_not_awaited()

    def test_cancelacion_explicita_retira_rol(self):
        with patch.object(lifecycle.db, "obtener_aplicacion",
                          return_value={"id": 1}), \
             patch.object(lifecycle.db, "archivar_aplicacion") as archivar, \
             patch.object(lifecycle.actions, "retirar_rol_temporal",
                          new_callable=AsyncMock,
                          return_value={"status": "SIMULADO"}) as retirar:
            self._run(lifecycle.al_cancelar_entrevista(self.session, CONFIG))
        retirar.assert_awaited_once()
        archivar.assert_called_once()


if __name__ == "__main__":
    unittest.main()
