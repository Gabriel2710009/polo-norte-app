import asyncio
import os
import sys
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.ai_applications import events


class TestNormalizacion(unittest.TestCase):

    def test_hash_igual_para_igual_contenido(self):
        self.assertEqual(events.content_hash("hola"), events.content_hash("hola"))
        self.assertNotEqual(events.content_hash("hola"), events.content_hash("chau"))
        self.assertEqual(events.content_hash(""), "")

    def test_mensajes_distintos_con_mismo_contenido_tienen_clave_distinta(self):
        ahora = datetime.now(timezone.utc)
        c1 = events.content_hash("texto igual")
        c2 = events.content_hash("texto igual")
        k1 = events.dedup_key("5001", "100", "CREATE", ahora.isoformat(), c1)
        k2 = events.dedup_key("5001", "101", "CREATE", ahora.isoformat(), c2)
        self.assertNotEqual(k1, k2)

    def test_edicion_genera_clave_distinta_y_conserva_original(self):
        creado = datetime(2026, 1, 1, tzinfo=timezone.utc)
        editado = datetime(2026, 1, 2, tzinfo=timezone.utc)
        h1 = events.content_hash("original")
        h2 = events.content_hash("corregido")
        original = events.dedup_key("1", "10", "CREATE", creado.isoformat(), h1)
        update = events.dedup_key("1", "10", "UPDATE", editado.isoformat(), h2)
        self.assertNotEqual(original, update)

    def test_version_toma_edited_at_para_updates(self):
        msg = Mock()
        msg.created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        msg.edited_at = datetime(2026, 1, 2, tzinfo=timezone.utc)
        self.assertEqual(
            events.event_version(msg, "UPDATE"), msg.edited_at.isoformat()
        )
        self.assertEqual(
            events.event_version(msg, "CREATE"), msg.created_at.isoformat()
        )


class TestDebouncer(unittest.TestCase):

    def setUp(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.flushes = []
        self.debouncers = []

    def tearDown(self):
        for d in self.debouncers:
            self.loop.run_until_complete(d.close())
        self.loop.close()

    def _debouncer(self, delay):
        d = events.Debouncer(delay, self._flush)
        self.debouncers.append(d)
        return d

    async def _flush(self, channel_id, ids):
        self.flushes.append((channel_id, set(ids)))

    def test_agrupa_eventos_del_mismo_canal_en_un_solo_flush(self):
        d = self._debouncer(0.01)
        self.loop.run_until_complete(d.schedule("1", 10))
        self.loop.run_until_complete(d.schedule("1", 11))
        self.loop.run_until_complete(asyncio.sleep(0.08))
        self.assertEqual(len(self.flushes), 1)
        self.assertEqual(self.flushes[0], ("1", {10, 11}))

    def test_canales_distintos_no_se_mezclan(self):
        d = self._debouncer(0.01)
        self.loop.run_until_complete(d.schedule("1", 10))
        self.loop.run_until_complete(d.schedule("2", 20))
        self.loop.run_until_complete(asyncio.sleep(0.08))
        self.assertEqual(len(self.flushes), 2)

    def test_concurrencia_no_pierde_eventos(self):
        d = self._debouncer(0.01)

        async def lanzar_muchos():
            await asyncio.gather(*[d.schedule("1", i) for i in range(30)])
            await asyncio.sleep(0.08)

        self.loop.run_until_complete(lanzar_muchos())
        self.assertEqual(len(self.flushes), 1)
        self.assertEqual(self.flushes[0][1], set(range(30)))

    def test_delay_cero_flushea_inmediatamente(self):
        d = self._debouncer(0)
        self.loop.run_until_complete(d.schedule("1", 99))
        self.loop.run_until_complete(asyncio.sleep(0.01))
        self.assertEqual(self.flushes, [("1", {99})])


if __name__ == "__main__":
    unittest.main()
