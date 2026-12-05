import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from database import ai_applications_db as adb


class FakeCursor:
    def __init__(self, resultados=None):
        self.executed = []
        self._resultados = list(resultados or [])
        self._rows = []
        self.description = [("id",)]
        self.rowcount = 0

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        if self._resultados:
            filas, desc, rc = self._resultados.pop(0)
            self._rows = list(filas)
            if desc is not None:
                self.description = desc
            self.rowcount = rc

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows

    def close(self):
        pass


class FakeConn:
    def __init__(self, resultados=None):
        self.cur = FakeCursor(resultados)

    def cursor(self):
        return self.cur

    def commit(self):
        pass

    def rollback(self):
        pass

    def closed(self):
        return True


def _patch(resultados=None):
    conn = FakeConn(resultados)
    return patch.object(adb, "_get_conn", return_value=conn), conn


class TestEsquemaExtendido(unittest.TestCase):

    def test_init_crea_todas_las_tablas_y_columnas(self):
        p, conn = _patch()
        with p:
            adb.init()
        sqls = " ".join(sql for sql, _ in conn.cur.executed)
        for tabla in (
            "ai_application_fields", "ai_application_questions",
            "ai_application_decisions", "ai_application_incidents",
            "ai_application_actions",
        ):
            self.assertIn(f"CREATE TABLE IF NOT EXISTS {tabla}", sqls)
        self.assertIn("clarification_attempts", sqls)
        self.assertIn("blocked_at", sqls)
        self.assertIn("purge_after", sqls)
        self.assertIn("purged_at", sqls)
        self.assertIn("ADD COLUMN IF NOT EXISTS payload TEXT", sqls)
        self.assertIn("payload TEXT", sqls)
        self.assertIn("reply_message_id", sqls)
        indice_crear = sqls.find("CREATE TABLE IF NOT EXISTS ai_application_actions")
        indice_alter = sqls.find("ALTER TABLE ai_application_actions")
        self.assertGreater(indice_crear, -1)
        self.assertGreater(indice_alter, -1)
        self.assertLess(indice_crear, indice_alter)


class TestOperaciones(unittest.TestCase):

    def test_guardar_campo_es_upsert(self):
        p, conn = _patch()
        with p:
            adb.guardar_campo(1, "edad_ooc", "20", "20", 1.0, "Edad OOC: 20", "9")
        sql = conn.cur.executed[0][0]
        self.assertIn("ON CONFLICT (application_id, field_key) DO UPDATE", sql)

    def test_registrar_accion_idempotente(self):
        p, conn = _patch([([(5,)], None, 0)])
        with p:
            self.assertEqual(
                adb.registrar_accion(1, "ASSIGN_ROLE", "123", "1:ASSIGN_ROLE:123:"), 5
            )
        self.assertIn("ON CONFLICT (idempotency_key) DO NOTHING",
                      conn.cur.executed[0][0])

    def test_registrar_pregunta_idempotente(self):
        p, conn = _patch([([], None, 0)])
        with p:
            self.assertIsNone(adb.registrar_pregunta(1, "horario", "¿Tu horario?"))
        self.assertIn("ON CONFLICT (application_id, field_key, question_text)",
                      conn.cur.executed[0][0])

    def test_actualizar_aplicacion_filtra_columnas(self):
        p, conn = _patch()
        with p:
            adb.actualizar_aplicacion(1, state="BLOQUEADO", tabla_ajena="x")
        sql, params = conn.cur.executed[0]
        self.assertIn("state = %s", sql)
        self.assertNotIn("tabla_ajena", sql)
        self.assertEqual(params, ["BLOQUEADO", 1])

    def test_purgar_conserva_hashes(self):
        p, conn = _patch([([], None, 3)])
        with p:
            total = adb.purgar_conversacion(1)
        self.assertEqual(total, 3)
        sqls = [sql for sql, _ in conn.cur.executed]
        self.assertTrue(any("content = NULL" in s and "purged_at" in s for s in sqls))
        self.assertFalse(any("DELETE FROM ai_application_events" in s for s in sqls))

    def test_archivar_define_purge_after(self):
        p, conn = _patch()
        with p:
            adb.archivar_aplicacion(1, purge_days=7)
        sql = conn.cur.executed[0][0]
        self.assertIn("purge_after", sql)
        self.assertIn("state = 'ARCHIVADO'", sql)


if __name__ == "__main__":
    unittest.main()
