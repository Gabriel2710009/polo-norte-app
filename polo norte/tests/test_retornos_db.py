import os
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from database import blacklist_db as db


def _conn(row=None, rowcount=1, description=None):
    cur = Mock()
    cur.fetchone.return_value = row
    cur.rowcount = rowcount
    cur.description = description
    conn = Mock()
    conn.cursor.return_value = cur
    return conn, cur


class TestRetornosDB(unittest.TestCase):
    def _patch(self, conn):
        return (
            patch.object(db, "_get_conn", return_value=conn),
            patch.object(db, "_close_conn"),
        )

    def test_registrar_retorno_hace_upsert_y_reactiva(self):
        conn, cur = _conn()
        p1, p2 = self._patch(conn)
        with p1, p2:
            self.assertTrue(db.registrar_retorno("111", "999", "5"))
        sql = cur.execute.call_args.args[0]
        self.assertIn("ON CONFLICT (discord_id)", sql)
        self.assertIn("usado_en = NULL", sql)
        self.assertEqual(cur.execute.call_args.args[1], ("111", "999", "5"))
        conn.commit.assert_called_once()

    def test_registrar_retorno_error_hace_rollback(self):
        conn, cur = _conn()
        cur.execute.side_effect = Exception("boom")
        p1, p2 = self._patch(conn)
        with p1, p2:
            self.assertFalse(db.registrar_retorno("111"))
        conn.rollback.assert_called_once()

    def test_obtener_retorno_mapea_columnas(self):
        cols = [("discord_id",), ("staff_id",), ("rol_id",), ("fecha",), ("usado_en",)]
        conn, cur = _conn(row=("111", "999", "5", "2026-01-01", None), description=cols)
        p1, p2 = self._patch(conn)
        with p1, p2:
            res = db.obtener_retorno("111")
        self.assertEqual(res["discord_id"], "111")
        self.assertIsNone(res["usado_en"])

    def test_obtener_retorno_inexistente(self):
        conn, cur = _conn(row=None)
        p1, p2 = self._patch(conn)
        with p1, p2:
            self.assertIsNone(db.obtener_retorno("999"))

    def test_retorno_pendiente_solo_si_no_usado(self):
        conn, cur = _conn(row=(1,))
        p1, p2 = self._patch(conn)
        with p1, p2:
            self.assertTrue(db.retorno_pendiente("111"))
        self.assertIn("usado_en IS NULL", cur.execute.call_args.args[0])

    def test_marcar_retorno_usado(self):
        conn, cur = _conn(rowcount=1)
        p1, p2 = self._patch(conn)
        with p1, p2:
            self.assertTrue(db.marcar_retorno_usado("111"))
        self.assertIn("SET usado_en = NOW()", cur.execute.call_args.args[0])
        conn.commit.assert_called_once()

    def test_marcar_retorno_usado_sin_registro(self):
        conn, cur = _conn(rowcount=0)
        p1, p2 = self._patch(conn)
        with p1, p2:
            self.assertFalse(db.marcar_retorno_usado("111"))


if __name__ == "__main__":
    unittest.main()
