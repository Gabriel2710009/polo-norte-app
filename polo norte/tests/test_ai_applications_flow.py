"""Flujo conversacional completo dentro de un ticket, en memoria.

Turno 1: plantilla completa salvo roleplay -> pregunta.
Turno 2: el postulante responde -> aprobación de la etapa escrita.
Verifica un solo mensaje por turno, sin preguntas repetidas y sin tocar
`ejecutar_aprobacion`.
"""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.ai_applications import decision, extraction, pipeline
from tests.test_ai_applications_pipeline import Base, CONFIG

PLANTILLA = """→ Edad OOC:16
→ Tiempo en el servidor: 2 años
→ Disponibilidad en horas (semanales): 7
→ Tres cualidades del por qué deberíamos elegirte: amable, social y compañero
→Estás en alguna mafia/banda? no
→Nombre IC: Gabriel Lozano
→Horario en el que puedas trabajar (España/Latam): LATAM
"""

RESPUESTA_ROLEPLAY = (
    "Sí, tengo experiencia en roleplay. He interpretado personajes en varios "
    "servidores de RP, me adapto bien a distintas situaciones y me gusta "
    "trabajar en equipo."
)


class TestFlujoConversacional(Base):

    def _mensajes(self):
        return [a for a in self.acciones if a["type"] == "SEND_TICKET_MESSAGE"]

    def test_conversacion_completa_hasta_aprobar_escrito(self):
        # Turno 1: plantilla completa salvo roleplay.
        self.eventos = [self._evento(PLANTILLA, mid="100")]
        turno1 = self._run(pipeline.procesar(1, CONFIG))

        self.assertEqual(turno1["verdict"], "NEEDS_CLARIFICATION")
        mensajes1 = self._mensajes()
        self.assertEqual(len(mensajes1), 1)
        self.assertIn("roleplay", mensajes1[0]["payload"].lower())
        self.assertEqual(self.app.get("clarification_attempts", 0), 1)

        # Turno 2: responde lo que faltaba.
        self.eventos.append(self._evento(RESPUESTA_ROLEPLAY, mid="101"))
        turno2 = self._run(pipeline.procesar(1, CONFIG))

        self.assertEqual(turno2["verdict"], "APPROVED")
        mensajes2 = [a for a in self.acciones if a["type"] == "SEND_TICKET_MESSAGE"]
        nuevos = [a for a in mensajes2 if a not in mensajes1]
        self.assertEqual(len(nuevos), 1)
        self.assertIn("Postulación escrita aprobada", nuevos[0]["payload"])
        self.assertIn("1381196984324456458", nuevos[0]["payload"])

        # Nunca se llama a la aceptación final.
        self.assertEqual(self.aprobacion.await_count, 0)

        # Las preguntas del turno 1 no se repiten en el turno 2.
        preguntas = [p["question_text"] for p in self.preguntas]
        self.assertEqual(len(preguntas), len(set(preguntas)))

        # Acciones de aprobación preparadas y simuladas.
        tipos = [a["type"] for a in self.acciones if a["type"] != "SEND_TICKET_MESSAGE"]
        for esperado in ("ASSIGN_ROLE", "RENAME_CHANNEL", "LOG_RESULT"):
            self.assertIn(esperado, tipos)
        self.assertNotIn("NOTIFY_STAFF", tipos)

        # Un mensaje posterior no vuelve a aprobar ni duplica avisos.
        total_antes = len(self.acciones)
        self.eventos.append(self._evento("hola", mid="102"))
        self._run(pipeline.procesar(1, CONFIG))
        nuevas = self.acciones[total_antes:]
        self.assertFalse(any(
            a["type"] in ("ASSIGN_ROLE", "RENAME_CHANNEL", "LOG_RESULT")
            for a in nuevas
        ))

    def test_no_duplica_respuesta_ante_mismo_evento(self):
        self.eventos = [self._evento("hola", mid="200")]

        def existe(clave):
            return any(a["clave"] == clave for a in self.acciones)

        with patch.object(pipeline.actions.db, "existe_accion", side_effect=existe):
            self._run(pipeline.procesar(1, CONFIG))
            self._run(pipeline.procesar(1, CONFIG))
        nuevas = [a["clave"] for a in self.acciones if a["type"] == "SEND_TICKET_MESSAGE"]
        self.assertEqual(len(nuevas), len(set(nuevas)))


if __name__ == "__main__":
    unittest.main()
