import sys
import os
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch, Mock, AsyncMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import database as db
from services import control_stash


USER_ID = 123456789012345678


def _permiso(leer=True, escribir=True):
    return SimpleNamespace(read_messages=leer, send_messages=escribir)


class _Miembro:
    def __init__(self, uid):
        self.id = uid


def _mensaje(autor_id, bot=False, contenido="", menciones=(), mid=0):
    return SimpleNamespace(
        id=mid,
        author=SimpleNamespace(id=autor_id, bot=bot),
        content=contenido,
        mentions=[SimpleNamespace(id=m) for m in menciones],
        embeds=[],
    )


class FakeCanal:
    def __init__(self, canal_id, mensajes=(), overwrites=None, categoria_id=111):
        self.id = canal_id
        self.category_id = categoria_id
        self.overwrites = overwrites or {}
        self._mensajes = list(mensajes)
        self.enviados = []

    def history(self, limit=10, oldest_first=True):
        mensajes = list(self._mensajes)
        if not oldest_first:
            mensajes = list(reversed(mensajes))
        mensajes = mensajes[:limit]

        async def _generar():
            for mensaje in mensajes:
                yield mensaje

        return _generar()

    async def send(self, content=None, **kwargs):
        self.enviados.append(content)
        return SimpleNamespace(id=900000000000000001)


class FakeCategoria:
    def __init__(self, canales):
        self.channels = canales


class FakeGuild:
    def __init__(self, categoria_id, canales):
        self._canales = {c.id: c for c in canales}
        self._categorias = {categoria_id: FakeCategoria(canales)}

    def get_channel(self, canal_id):
        if canal_id in self._categorias:
            return self._categorias[canal_id]
        return self._canales.get(canal_id)


class FakeBot:
    def __init__(self, guild):
        self.guilds = [guild]
        self.user = SimpleNamespace(id=424242424242424242, bot=True)


def _parsed(items, user_id=USER_ID):
    return {
        "action": "STASH",
        "discord_id": str(user_id),
        "stash_id": "job_stash_1",
        "items": items,
    }


class TestItemsIlegales(unittest.TestCase):
    def test_detecta_ilegales_y_excluye_permitidos(self):
        items = [
            {"name": "ammo-9", "quantity": 30},
            {"name": "weapon_pistol", "quantity": 1},
            {"name": "medikit", "quantity": 2},
            {"name": "radio", "quantity": 1},
            {"name": "weapon_stungun", "quantity": 1},
        ]
        resultado = control_stash.items_ilegales(items)
        self.assertEqual(resultado, [
            {"name": "ammo-9", "quantity": 30},
            {"name": "weapon_pistol", "quantity": 1},
        ])

    def test_taser_nunca_ilegal(self):
        self.assertFalse(control_stash.es_ilegal("taser"))
        self.assertFalse(control_stash.es_ilegal("weapon_taser"))
        self.assertFalse(control_stash.es_ilegal("Weapon Stungun"))

    def test_pregunta_sin_instrucciones_automaticas(self):
        texto = control_stash.construir_pregunta(USER_ID, [{"name": "ammo-9", "quantity": 30}])
        self.assertIn("`ammo-9` x30", texto)
        self.assertIn("¿Por qué dejaste esto en el stash?", texto)
        self.assertNotIn("vender", texto.lower())
        self.assertNotIn("quemen", texto.lower())
        self.assertNotIn("reportar", texto.lower())


class TestResolverCanalPrivado(unittest.IsolatedAsyncioTestCase):
    async def test_ticket_tools_gana_a_solo_overwrites(self):
        canal_solo_permiso = FakeCanal(
            1001,
            mensajes=[_mensaje(999)],
            overwrites={_Miembro(USER_ID): _permiso()},
        )
        canal_ticket = FakeCanal(
            1002,
            mensajes=[_mensaje(555, bot=True, menciones=(USER_ID,))],
        )
        guild = FakeGuild(111, [canal_solo_permiso, canal_ticket])

        canal = await control_stash.resolver_canal_privado(guild, USER_ID, categorias=(111,))

        self.assertIs(canal, canal_ticket)

    async def test_primer_mensaje_y_overwrites_suman(self):
        canal_combo = FakeCanal(
            2001,
            mensajes=[_mensaje(USER_ID)],
            overwrites={_Miembro(USER_ID): _permiso()},
        )
        canal_solo_ticket = FakeCanal(
            2002,
            mensajes=[_mensaje(555, bot=True, contenido=f"<@{USER_ID}> bienvenido")],
        )
        guild = FakeGuild(111, [canal_combo, canal_solo_ticket])

        canal = await control_stash.resolver_canal_privado(guild, USER_ID, categorias=(111,))

        # S3 solo (4) gana a S2+S1 (3) por el desempate acordado.
        self.assertIs(canal, canal_solo_ticket)

    async def test_sin_senales_no_hay_canal(self):
        canal = FakeCanal(3001, mensajes=[_mensaje(999), _mensaje(888)])
        guild = FakeGuild(111, [canal])

        canal_resuelto = await control_stash.resolver_canal_privado(
            guild, USER_ID, categorias=(111,)
        )

        self.assertIsNone(canal_resuelto)


class TestRegistrarStash(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        control_stash._grupos.clear()
        control_stash._cache_canales.clear()
        control_stash.set_enabled(True)
        self._orig_segmentos = control_stash.AGRUPACION_SEGUNDOS
        self._orig_categorias = control_stash.CATEGORIAS_TRABAJADORES
        control_stash.AGRUPACION_SEGUNDOS = 0.01
        control_stash.CATEGORIAS_TRABAJADORES = (111,)

    def tearDown(self):
        control_stash.AGRUPACION_SEGUNDOS = self._orig_segmentos
        control_stash.CATEGORIAS_TRABAJADORES = self._orig_categorias
        control_stash.set_enabled(False)
        control_stash._grupos.clear()
        control_stash._cache_canales.clear()

    async def test_varios_stash_seguidos_una_sola_pregunta(self):
        canal = FakeCanal(
            4001,
            mensajes=[_mensaje(555, bot=True, menciones=(USER_ID,))],
        )
        bot = FakeBot(FakeGuild(111, [canal]))
        creados = []

        def fake_crear(user_id, channel_id=None, stash_id="", log_url="", items=None,
                       estado="pendiente", pregunta_message_id=""):
            creados.append({
                "user_id": user_id, "channel_id": channel_id,
                "items": items, "estado": estado,
            })
            return 77

        with patch.object(db, "crear_stash_reporte", side_effect=fake_crear), patch.object(db, "get_stash_reporte_pendiente", return_value=None):
            await control_stash.registrar_stash(
                bot, _parsed([{"name": "ammo-9", "quantity": 10}]), "https://log/1"
            )
            await control_stash.registrar_stash(
                bot, _parsed([{"name": "ammo-9", "quantity": 20}]), "https://log/2"
            )
            await asyncio.sleep(0.05)

        self.assertEqual(len(canal.enviados), 1)
        self.assertIn("`ammo-9` x30", canal.enviados[0])
        self.assertEqual(len(creados), 1)
        self.assertEqual(creados[0]["estado"], "pendiente")
        self.assertEqual(creados[0]["items"], [{"name": "ammo-9", "quantity": 30}])

    async def test_toggle_apagado_no_pregunta(self):
        control_stash.set_enabled(False)
        canal = FakeCanal(4002, mensajes=[_mensaje(555, bot=True, menciones=(USER_ID,))])
        bot = FakeBot(FakeGuild(111, [canal]))

        resultado = await control_stash.registrar_stash(
            bot, _parsed([{"name": "ammo-9", "quantity": 5}]), "https://log/1"
        )
        await asyncio.sleep(0.03)

        self.assertIsNone(resultado)
        self.assertEqual(canal.enviados, [])

    async def test_sin_canal_persiste_sin_canal(self):
        canal = FakeCanal(4003, mensajes=[_mensaje(999)])
        bot = FakeBot(FakeGuild(111, [canal]))
        creados = []

        def fake_crear(user_id, channel_id=None, stash_id="", log_url="", items=None,
                       estado="pendiente", pregunta_message_id=""):
            creados.append({"channel_id": channel_id, "estado": estado})
            return 78

        with patch.object(db, "crear_stash_reporte", side_effect=fake_crear), patch.object(db, "get_stash_reporte_pendiente", return_value=None):
            await control_stash.registrar_stash(
                bot, _parsed([{"name": "weapon_pistol", "quantity": 1}]), "https://log/1"
            )
            await asyncio.sleep(0.05)

        self.assertEqual(canal.enviados, [])
        self.assertEqual(creados, [{"channel_id": None, "estado": "sin_canal"}])

    async def test_solo_stash_y_solo_ilegales(self):
        canal = FakeCanal(4004, mensajes=[_mensaje(555, bot=True, menciones=(USER_ID,))])
        bot = FakeBot(FakeGuild(111, [canal]))

        parsed_retrieve = _parsed([{"name": "ammo-9", "quantity": 5}])
        parsed_retrieve["action"] = "RETRIEVE"
        self.assertIsNone(await control_stash.registrar_stash(bot, parsed_retrieve, ""))

        parsed_legal = _parsed([{"name": "medikit", "quantity": 5}])
        self.assertIsNone(await control_stash.registrar_stash(bot, parsed_legal, ""))


class TestStashReportesDb(unittest.TestCase):
    def _fake_conn(self, fetchone=(), rowcount=1):
        conn = Mock()
        cur = Mock()
        cur.fetchone.return_value = fetchone or None
        cur.rowcount = rowcount
        conn.cursor.return_value = cur
        return conn, cur

    def test_crear_devuelve_id_e_inserta(self):
        conn, cur = self._fake_conn(fetchone=(42,))
        with patch.object(db, "_try_conn", return_value=conn), \
             patch.object(db, "close_conn"):
            reporte_id = db.crear_stash_reporte(
                USER_ID, 4001, "job_stash_1", "https://log/1",
                [{"name": "ammo-9", "quantity": 30}],
            )

        self.assertEqual(reporte_id, 42)
        sql = cur.execute.call_args[0][0]
        self.assertIn("INSERT INTO stash_reportes", sql)
        params = cur.execute.call_args[0][1]
        self.assertIn('"ammo-9"', params[4])
        self.assertEqual(params[5], "pendiente")

    def test_marcar_respondido(self):
        conn, cur = self._fake_conn(rowcount=1)
        with patch.object(db, "_try_conn", return_value=conn), \
             patch.object(db, "close_conn"):
            ok = db.marcar_stash_reporte_respondido(42, "lo dejé por error")

        self.assertTrue(ok)
        sql = cur.execute.call_args[0][0]
        self.assertIn("estado = 'respondido'", sql)

    def test_pendiente_por_canal(self):
        fila = (42, str(USER_ID), "4001", "job_stash_1", "https://log/1",
                '[{"name": "ammo-9", "quantity": 30}]', "pendiente", "9001", "")
        conn, cur = self._fake_conn(fetchone=fila)
        with patch.object(db, "_try_conn", return_value=conn), \
             patch.object(db, "close_conn"):
            reporte = db.get_stash_reporte_pendiente_por_canal(4001)

        self.assertEqual(reporte["id"], 42)
        self.assertEqual(reporte["estado"], "pendiente")
        self.assertEqual(reporte["channel_id"], "4001")


BOT_ID = 424242424242424242
REPORTE_PENDIENTE = {
    "id": 42,
    "user_id": str(USER_ID),
    "channel_id": "5001",
    "stash_id": "job_stash_1",
    "log_url": "https://log/1",
    "items": '[{"name": "ammo-9", "quantity": 30}]',
    "estado": "pendiente",
    "pregunta_message_id": "9001",
    "respuesta": "",
}


def _entrante(canal, guild, autor_id, contenido="hola"):
    return SimpleNamespace(
        author=SimpleNamespace(id=autor_id, bot=False),
        channel=canal,
        guild=guild,
        content=contenido,
    )


class TestPendienteYListener(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        control_stash._grupos.clear()
        control_stash._cache_canales.clear()
        control_stash._tareas_respuesta.clear()
        control_stash.set_enabled(True)
        self._orig_espera = control_stash.RESPUESTA_ESPERA_SEGUNDOS
        self._orig_segmentos = control_stash.AGRUPACION_SEGUNDOS
        self._orig_categorias = control_stash.CATEGORIAS_TRABAJADORES
        control_stash.RESPUESTA_ESPERA_SEGUNDOS = 0.01
        control_stash.AGRUPACION_SEGUNDOS = 0.01
        control_stash.CATEGORIAS_TRABAJADORES = (111,)

    def tearDown(self):
        control_stash.RESPUESTA_ESPERA_SEGUNDOS = self._orig_espera
        control_stash.AGRUPACION_SEGUNDOS = self._orig_segmentos
        control_stash.CATEGORIAS_TRABAJADORES = self._orig_categorias
        control_stash.set_enabled(False)
        control_stash._grupos.clear()
        control_stash._cache_canales.clear()
        control_stash._tareas_respuesta.clear()

    def _escena(self, posteriores):
        pregunta = _mensaje(BOT_ID, bot=True, contenido="¿Por qué dejaste esto en el stash?", mid=9001)
        canal = FakeCanal(5001, mensajes=[pregunta, *posteriores])
        guild = FakeGuild(111, [canal])
        return canal, guild, FakeBot(guild)

    async def test_solo_justificacion_guarda_y_ia_no_responde(self):
        canal, guild, bot = self._escena([_mensaje(USER_ID, contenido="lo deje por error, perdon")])
        ia = AsyncMock(return_value={"ok": True, "data": {"reply": None}})
        with patch.object(db, "get_stash_reporte_pendiente_por_canal", return_value=dict(REPORTE_PENDIENTE)), \
             patch.object(db, "marcar_stash_reporte_respondido", return_value=True) as marcar, \
             patch.object(control_stash.config_manager, "load_ai_applications_config", return_value={}), \
             patch.object(control_stash.provider, "chat_json", ia):
            resultado = await control_stash.procesar_mensaje_canal_privado(
                bot, _entrante(canal, guild, USER_ID))
            await asyncio.sleep(0.05)

        self.assertEqual(resultado, {"programado": True, "reporte_id": 42})
        marcar.assert_called_once_with(42, "lo deje por error, perdon")
        ia.assert_awaited_once()
        self.assertEqual(canal.enviados, [])

    async def test_fragmentos_se_juntan_en_una_respuesta(self):
        canal, guild, bot = self._escena([
            _mensaje(USER_ID, contenido="lo deje"),
            _mensaje(USER_ID, contenido="por error"),
        ])
        ia = AsyncMock(return_value={"ok": True, "data": {"reply": None}})
        with patch.object(db, "get_stash_reporte_pendiente_por_canal", return_value=dict(REPORTE_PENDIENTE)), \
             patch.object(db, "marcar_stash_reporte_respondido", return_value=True) as marcar, \
             patch.object(control_stash.config_manager, "load_ai_applications_config", return_value={}), \
             patch.object(control_stash.provider, "chat_json", ia):
            await control_stash.procesar_mensaje_canal_privado(bot, _entrante(canal, guild, USER_ID, "lo deje"))
            await control_stash.procesar_mensaje_canal_privado(bot, _entrante(canal, guild, USER_ID, "por error"))
            await asyncio.sleep(0.05)

        marcar.assert_called_once_with(42, "lo deje\npor error")

    async def test_pregunta_sin_respuesta_ia_responde(self):
        canal, guild, bot = self._escena([_mensaje(USER_ID, contenido="¿que hago con las balas?")])
        ia = AsyncMock(return_value={"ok": True, "data": {"reply": "Primero intenta venderlas."}})
        with patch.object(db, "get_stash_reporte_pendiente_por_canal", return_value=dict(REPORTE_PENDIENTE)), \
             patch.object(db, "marcar_stash_reporte_respondido", return_value=True), \
             patch.object(control_stash.config_manager, "load_ai_applications_config", return_value={}), \
             patch.object(control_stash.provider, "chat_json", ia):
            await control_stash.procesar_mensaje_canal_privado(bot, _entrante(canal, guild, USER_ID))
            await asyncio.sleep(0.05)

        self.assertEqual(canal.enviados, ["Primero intenta venderlas."])

    async def test_ya_respondieron_no_ia_no_envia(self):
        canal, guild, bot = self._escena([
            _mensaje(USER_ID, contenido="¿que hago?"),
            _mensaje(777, contenido="vendelas vos"),
        ])
        ia = AsyncMock(return_value={"ok": True, "data": {"reply": "no deberia salir"}})
        with patch.object(db, "get_stash_reporte_pendiente_por_canal", return_value=dict(REPORTE_PENDIENTE)), \
             patch.object(db, "marcar_stash_reporte_respondido", return_value=True) as marcar, \
             patch.object(control_stash.config_manager, "load_ai_applications_config", return_value={}), \
             patch.object(control_stash.provider, "chat_json", ia):
            await control_stash.procesar_mensaje_canal_privado(bot, _entrante(canal, guild, USER_ID))
            await asyncio.sleep(0.05)

        marcar.assert_called_once()
        ia.assert_not_awaited()
        self.assertEqual(canal.enviados, [])

    async def test_ia_falla_guarda_y_no_envia(self):
        canal, guild, bot = self._escena([_mensaje(USER_ID, contenido="¿que hago?")])
        ia = AsyncMock(return_value={"ok": False, "data": None, "error": "PROVEEDOR_NO_DISPONIBLE"})
        with patch.object(db, "get_stash_reporte_pendiente_por_canal", return_value=dict(REPORTE_PENDIENTE)), \
             patch.object(db, "marcar_stash_reporte_respondido", return_value=True) as marcar, \
             patch.object(control_stash.config_manager, "load_ai_applications_config", return_value={}), \
             patch.object(control_stash.provider, "chat_json", ia):
            await control_stash.procesar_mensaje_canal_privado(bot, _entrante(canal, guild, USER_ID))
            await asyncio.sleep(0.05)

        marcar.assert_called_once()
        self.assertEqual(canal.enviados, [])

    async def test_no_dueno_no_programa(self):
        canal, guild, bot = self._escena([_mensaje(777, contenido="hola")])
        with patch.object(db, "get_stash_reporte_pendiente_por_canal", return_value=dict(REPORTE_PENDIENTE)), \
             patch.object(db, "marcar_stash_reporte_respondido", return_value=True) as marcar:
            resultado = await control_stash.procesar_mensaje_canal_privado(
                bot, _entrante(canal, guild, 777))
            await asyncio.sleep(0.03)

        self.assertIsNone(resultado)
        marcar.assert_not_called()

    async def test_canal_no_trabajador_no_consulta_db(self):
        canal = FakeCanal(5002, mensajes=[], categoria_id=999)
        guild = FakeGuild(111, [canal])
        bot = FakeBot(guild)
        with patch.object(db, "get_stash_reporte_pendiente_por_canal") as obtener:
            resultado = await control_stash.procesar_mensaje_canal_privado(
                bot, _entrante(canal, guild, USER_ID))

        self.assertIsNone(resultado)
        obtener.assert_not_called()

    async def test_pendiente_existente_no_manda_segunda_pregunta(self):
        canal = FakeCanal(5003, mensajes=[_mensaje(555, bot=True, menciones=(USER_ID,))])
        bot = FakeBot(FakeGuild(111, [canal]))
        creados = []

        def fake_crear(user_id, channel_id=None, stash_id="", log_url="", items=None,
                       estado="pendiente", pregunta_message_id=""):
            creados.append({"estado": estado, "items": items})
            return 99

        with patch.object(db, "crear_stash_reporte", side_effect=fake_crear), \
             patch.object(db, "get_stash_reporte_pendiente", return_value={"id": 9}):
            await control_stash.registrar_stash(
                bot, _parsed([{"name": "ammo-9", "quantity": 5}]), "https://log/9")
            await asyncio.sleep(0.05)

        self.assertEqual(canal.enviados, [])
        self.assertEqual(creados, [{"estado": "agrupado_en_pendiente",
                                     "items": [{"name": "ammo-9", "quantity": 5}]}])


if __name__ == "__main__":
    unittest.main()
