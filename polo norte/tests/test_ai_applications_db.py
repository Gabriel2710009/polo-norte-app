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
        self.description = None
        self.rowcount = 0

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        if self._resultados:
            filas, desc, rowcount = self._resultados.pop(0)
            self._rows = list(filas)
            self.description = desc
            self.rowcount = rowcount
        else:
            self._rows, self.description, self.rowcount = [], None, 0

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows

    def close(self):
        pass


class FakeConn:
    def __init__(self, resultados=None):
        self.cur = FakeCursor(resultados)
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return self.cur

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def closed(self):
        return True


def _patch(resultados=None):
    conn = FakeConn(resultados)
    return patch.object(adb, "_get_conn", return_value=conn), conn


class TestInit(unittest.TestCase):

    def test_crea_tablas_e_indices(self):
        p, conn = _patch()
        with p:
            adb.init()
        sqls = " ".join(sql for sql, _ in conn.cur.executed)
        self.assertIn("CREATE TABLE IF NOT EXISTS ai_applications", sqls)
        self.assertIn("CREATE TABLE IF NOT EXISTS ai_application_events", sqls)
        self.assertIn("dedup_key TEXT NOT NULL UNIQUE", sqls)
        self.assertIn("WHERE processed_at IS NULL", sqls)
        self.assertEqual(conn.commits, 1)


class TestAplicacion(unittest.TestCase):

    def test_asegurar_aplicacion_es_idempotente(self):
        desc = [("id",), ("channel_id",), ("guild_id",)]
        p, conn = _patch([([(1, "5001", "1")], desc, 0)])
        with p:
            fila = adb.asegurar_aplicacion(1, 5001, mode="dry_run")
        self.assertEqual(fila["id"], 1)
        sql, params = conn.cur.executed[0]
        self.assertIn("ON CONFLICT (channel_id) DO UPDATE", sql)
        self.assertEqual(params[1], "5001")
        self.assertEqual(params[3], "dry_run")


class TestEventos(unittest.TestCase):

    def test_registrar_evento_nuevo(self):
        p, conn = _patch([([(7,)], None, 0), ([], None, 0)])
        with p:
            event_id = adb.registrar_evento(
                1, "100", "CREATE", "5001:100:CREATE:-:abc", "abc",
                occurred_at=None,
            )
        self.assertEqual(event_id, 7)
        sql, params = conn.cur.executed[0]
        self.assertIn("ON CONFLICT (dedup_key) DO NOTHING", sql)
        self.assertEqual(params[3], "5001:100:CREATE:-:abc")
        self.assertIn("UPDATE ai_applications", conn.cur.executed[1][0])

    def test_registrar_evento_duplicado_devuelve_none(self):
        p, _ = _patch([([], None, 0)])
        with p:
            event_id = adb.registrar_evento(1, "100", "CREATE", "k", "abc")
        self.assertIsNone(event_id)

    def test_tipo_invalido(self):
        with self.assertRaises(ValueError):
            adb.registrar_evento(1, "1", "OTRO", "k")

    def test_marcar_procesados(self):
        p, conn = _patch([([], None, 2)])
        with p:
            total = adb.marcar_procesados([1, 2])
        self.assertEqual(total, 2)
        self.assertIn("ANY(%s)", conn.cur.executed[0][0])

    def test_marcar_lista_vacia_no_consulta(self):
        p, conn = _patch()
        with p:
            self.assertEqual(adb.marcar_procesados([]), 0)
        self.assertEqual(conn.cur.executed, [])


class TestResumen(unittest.TestCase):

    def test_estado_resumen(self):
        desc = [("aplicaciones",), ("eventos",), ("pendientes",), ("ultimo_evento",)]
        p, _ = _patch([([(2, 9, 1, None)], desc, 0)])
        with p:
            res = adb.estado_resumen()
        self.assertEqual(res["aplicaciones"], 2)
        self.assertEqual(res["eventos"], 9)
        self.assertEqual(res["pendientes"], 1)


if __name__ == "__main__":
    unittest.main()
