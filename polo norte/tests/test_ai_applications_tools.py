import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.ai_applications import tools


class TestDefiniciones(unittest.TestCase):

    def test_lista_cerrada(self):
        nombres = [d["name"] for d in tools.definiciones()]
        self.assertEqual(
            nombres,
            ["get_ticket_context", "get_ticket_history", "get_decision_status",
             "reply", "ask", "escalate", "approve_written"],
        )
        self.assertEqual(tuple(nombres), tools.ALLOWLIST)

    def test_prompt_menciona_limite_y_control_del_backend(self):
        texto = tools.descripcion_para_prompt()
        self.assertIn("lista cerrada", texto)
        self.assertIn(str(tools.MAX_TOOL_CALLS), texto)
        self.assertIn("backend", texto)


class TestParse(unittest.TestCase):

    def test_normaliza_llamadas_validas(self):
        llamadas = tools.parse_tool_calls({
            "tool_calls": [
                {"name": "reply", "arguments": {"text": "  hola  "}},
                {"name": "get_ticket_context", "arguments": {}},
            ]
        })
        self.assertEqual(llamadas[0], {"name": "reply", "arguments": {"text": "hola"}})
        self.assertEqual(llamadas[1]["name"], "get_ticket_context")

    def test_descarta_herramientas_desconocidas(self):
        llamadas = tools.parse_tool_calls({
            "tool_calls": [
                {"name": "ban_user", "arguments": {"id": "1"}},
                {"name": "reply", "arguments": {"text": "ok"}},
            ]
        })
        self.assertEqual([c["name"] for c in llamadas], ["reply"])

    def test_limita_cantidad(self):
        llamadas = tools.parse_tool_calls({
            "tool_calls": [
                {"name": "reply", "arguments": {"text": "a"}},
                {"name": "reply", "arguments": {"text": "b"}},
                {"name": "reply", "arguments": {"text": "c"}},
            ]
        })
        self.assertEqual(len(llamadas), tools.MAX_TOOL_CALLS)

    def test_salida_malformada_no_rompe(self):
        for valor in (None, {}, {"tool_calls": "x"}, {"tool_calls": [1, "a"]}):
            with self.subTest(valor=valor):
                self.assertEqual(tools.parse_tool_calls(valor), [])


class TestValidacion(unittest.TestCase):

    def test_texto_obligatorio(self):
        for args in ({}, {"text": ""}, {"text": "x" * 1300}, {"text": 1}):
            with self.subTest(args=args):
                valida, _, motivo = tools.validar_llamada("reply", args)
                self.assertFalse(valida)
                self.assertEqual(motivo, "texto_invalido")

    def test_desconocida_rechazada(self):
        valida, _, motivo = tools.validar_llamada("grant_admin", {})
        self.assertFalse(valida)
        self.assertEqual(motivo, "herramienta_no_permitida")


class TestEstado(unittest.TestCase):

    def test_bloqueado_no_permite_escrituras(self):
        app = {"state": "BLOQUEADO"}
        self.assertEqual(
            tools.motivo_rechazo("reply", app, {}), "ticket_bloqueado_o_archivado"
        )
        for nombre in ("get_ticket_context", "get_ticket_history",
                       "get_decision_status"):
            with self.subTest(nombre=nombre):
                self.assertIsNone(tools.motivo_rechazo(nombre, app, {}))

    def test_pausado_no_permite_escrituras(self):
        app = {"state": "PAUSADO"}
        self.assertEqual(tools.motivo_rechazo("ask", app, {}), "ticket_pausado")
        self.assertIsNone(tools.motivo_rechazo("get_ticket_history", app, {}))

    def test_aprobacion_requiere_acciones_habilitadas(self):
        app = {"state": "OBSERVANDO"}
        self.assertEqual(
            tools.motivo_rechazo("approve_written", app, {"actions_enabled": False}),
            "acciones_deshabilitadas",
        )
        self.assertIsNone(
            tools.motivo_rechazo("approve_written", app, {"actions_enabled": True})
        )


if __name__ == "__main__":
    unittest.main()
