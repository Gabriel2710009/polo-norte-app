import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils import config_manager
from database import config_db


class TestDefaults(unittest.TestCase):

    def test_valores_definidos(self):
        c = config_manager.DEFAULT_AI_APPLICATIONS_CONFIG
        self.assertTrue(c["enabled"])
        self.assertEqual(c["mode"], "live")
        self.assertEqual(c["model"], "nvidia/nemotron-3.5-lightning-30b-a3b")
        self.assertEqual(c["fallback_models"], [
            "nvidia/nemotron-3.5-lightning-30b-a3b",
            "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
            "poolside/laguna-xs-2.1",
        ])
        self.assertEqual(c["model_routing"], {
            "dificil": "nvidia/nemotron-3.5-lightning-30b-a3b",
            "media": "nvidia/nemotron-3.5-lightning-30b-a3b",
            "facil": "nvidia/nemotron-3.5-lightning-30b-a3b",
        })
        # bolt-e4b no respondía nunca en NIM y ultra da 404 en la cuenta:
        # ningún rol los puede nombrar.
        modelos = [c["model"]] + list(c["model_routing"].values()) + list(c["fallback_models"])
        self.assertFalse(any("bolt" in m for m in modelos))
        self.assertFalse(any("ultra" in m for m in modelos))
        self.assertTrue(c["thinking_enabled"])
        self.assertEqual(c["max_output_tokens"], 4000)
        self.assertEqual(c["request_timeout_seconds"], 60)
        self.assertEqual(c["max_retries"], 1)
        self.assertEqual(c["provider_failure_limit"], 3)
        self.assertTrue(c["typing_enabled"])
        self.assertEqual(c["role_temporal_id"], 1352785931131813930)
        self.assertEqual(c["supervisor_channel_id"], 1414583118198870026)
        self.assertEqual(c["approved_channel_name"], "espera-entrevista")
        self.assertEqual(c["max_clarifications"], 8)
        self.assertEqual(c["max_questions_per_round"], 3)

    def test_no_incluye_config_del_modulo_antiguo(self):
        c = config_manager.DEFAULT_AI_APPLICATIONS_CONFIG
        self.assertNotIn("AI_SCORE_THRESHOLD", c)
        self.assertNotIn("AI_CONFIDENCE_LEVELS", c)
        self.assertFalse(any("score" in k.lower() for k in c))


class TestCarga(unittest.TestCase):

    def test_completa_claves_ausentes_y_respeta_mode_live(self):
        guardada = {"enabled": True, "mode": "live", "supervisor_channel_id": 999}
        with patch.object(config_db, "cargar_ai_applications", return_value=guardada):
            c = config_manager.load_ai_applications_config()
        self.assertTrue(c["enabled"])
        self.assertEqual(c["mode"], "live")
        # max_clarifications va forzada desde código (ignora la guardada).
        self.assertEqual(c["max_clarifications"], 8)
        self.assertEqual(c["supervisor_channel_id"], 999)

    def test_claves_de_proveedor_ignoran_la_config_guardada(self):
        guardada = {
            "enabled": False,
            "request_timeout_seconds": 20,
            "max_retries": 4,
            "max_output_tokens": 2000,
            "max_clarifications": 3,
            "fallback_models": ["nvidia/nemotron-3.5-bolt-e4b"],
            "model_routing": {"facil": "nvidia/nemotron-3.5-bolt-e4b"},
        }
        with patch.object(config_db, "cargar_ai_applications", return_value=guardada):
            c = config_manager.load_ai_applications_config()
        self.assertFalse(c["enabled"])  # lo no-proveedor sí viene de DB
        d = config_manager.DEFAULT_AI_APPLICATIONS_CONFIG
        self.assertEqual(c["request_timeout_seconds"], d["request_timeout_seconds"])
        self.assertEqual(c["max_retries"], d["max_retries"])
        self.assertEqual(c["fallback_models"], d["fallback_models"])
        self.assertEqual(c["model_routing"], d["model_routing"])
        self.assertEqual(c["max_clarifications"], d["max_clarifications"])
        self.assertEqual(c["max_output_tokens"], d["max_output_tokens"])

    def test_guarda_incluye_todas_las_claves(self):
        with patch.object(config_db, "guardar_ai_applications") as guardar:
            config_manager.save_ai_applications_config({"enabled": False}, "admin")
        guardar.assert_called_once()
        config = guardar.call_args[0][0]
        self.assertFalse(config["enabled"])
        self.assertEqual(guardar.call_args[1]["actualizado_por"], "admin")


class FakeCursor:
    def __init__(self):
        self.executed = []
        self.filas = []

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchone(self):
        return self.filas[0] if self.filas else None

    def close(self):
        pass


class FakeConn:
    def __init__(self):
        self.cur = FakeCursor()

    def cursor(self):
        return self.cur

    def commit(self):
        pass

    def rollback(self):
        pass

    def closed(self):
        return False


class TestConfigDb(unittest.TestCase):

    def setUp(self):
        config_db._inicializado = True

    def tearDown(self):
        config_db._inicializado = False

    def test_tabla_config_ai_en_init(self):
        conn = FakeConn()
        config_db._inicializado = False
        with patch.object(config_db, "_get_conn", return_value=conn), \
             patch.object(config_db, "_migrar_desde_json_si_vacio"), \
             patch.object(config_db, "_migrar_notificados_json_si_vacio"):
            config_db.init()
        sqls = " ".join(sql for sql, _ in conn.cur.executed)
        self.assertIn("CREATE TABLE IF NOT EXISTS config_ai_applications", sqls)
        self.assertIn("UPDATE config_ai_applications", sqls)
        self.assertIn("init_enable_live", sqls)

    def test_cargar_y_guardar(self):
        conn = FakeConn()
        conn.cur.filas = [('{"enabled": true}',)]
        with patch.object(config_db, "_get_conn", return_value=conn):
            self.assertEqual(config_db.cargar_ai_applications(), {"enabled": True})
        with patch.object(config_db, "_get_conn", return_value=conn):
            config_db.guardar_ai_applications({"enabled": False}, "admin")
        sqls = " ".join(sql for sql, _ in conn.cur.executed)
        self.assertIn("UPDATE config_ai_applications", sqls)


if __name__ == "__main__":
    unittest.main()
