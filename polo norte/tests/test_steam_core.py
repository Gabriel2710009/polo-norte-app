import sys
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch, Mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import database as db
from services import steam_resolver
from utils.items import normalizar_clave_steam
from utils.parser import parse_embed
from utils.validator import validate


NUEVO_GUARDADO = (
    "Armario: objeto guardado\n"
    "**Negocio:** armeroconce\n"
    "**Jugador:** [#1754 | src 1771] stevendeathkill\n"
    "**Acción:** metió\n"
    "**Objeto:** x82 Agua (`water`)\n"
    "**Armario:** Armario Local"
)

NUEVO_RETIRADO = (
    "Armario: objeto retirado\n"
    "**Negocio:** armeroconce\n"
    "**Jugador:** [#1078 | src 1172] MONO-QUE VUELVA CN\n"
    "**Acción:** sacó\n"
    "**Objeto:** x1 Agua (`water`)\n"
    "**Armario:** Armario Local"
)

VIEJO = (
    "GUARDAR ÍTEM EN STASH\n"
    "`😊` **Jugador**: [1082] Maui\n"
    "`🎮` **Identificador**: char1:11000015d77a992\n"
    "`💬` **Discord**: <@517179995911880705> (517179995911880705)\n"
    "`🔢` **ID**: job_stash_399\n"
    "`🔫` **Item**: x1 WEAPON_STUNGUN\n"
    "`📍` **Coordenadas**: `vec3(4.56, -1105.77, 29.79)`"
)


class TestParserDual(unittest.TestCase):
    def test_nuevo_guardado(self):
        p = parse_embed(NUEVO_GUARDADO)
        self.assertEqual(p["action"], "STASH")
        self.assertEqual(p["player"], "stevendeathkill")
        self.assertEqual(p["player_tag"], "1754")
        self.assertEqual(p["player_src"], "1771")
        self.assertEqual(p["negocio"], "armeroconce")
        self.assertEqual(p["armario"], "Armario Local")
        self.assertEqual(p["stash_id"], "armeroconce:Armario Local")
        self.assertEqual(p["items"], [{"name": "water", "quantity": 82}])
        self.assertIsNone(p["discord_id"])

    def test_nuevo_retirado(self):
        p = parse_embed(NUEVO_RETIRADO)
        self.assertEqual(p["action"], "RETRIEVE")
        self.assertEqual(p["player"], "MONO-QUE VUELVA CN")
        self.assertEqual(p["player_tag"], "1078")
        self.assertEqual(p["items"], [{"name": "water", "quantity": 1}])

    def test_nuevo_nombre_con_simbolos(self):
        txt = NUEVO_RETIRADO.replace("MONO-QUE VUELVA CN", "Ari G <3")
        p = parse_embed(txt)
        self.assertEqual(p["player"], "Ari G <3")

    def test_viejo_sigue_andando(self):
        p = parse_embed(VIEJO)
        self.assertEqual(p["action"], "STASH")
        self.assertEqual(p["player"], "Maui")
        self.assertEqual(p["player_tag"], "1082")
        self.assertEqual(p["identifier"], "char1:11000015d77a992")
        self.assertEqual(p["discord_id"], "517179995911880705")
        self.assertEqual(p["stash_id"], "job_stash_399")
        self.assertEqual(p["items"], [{"name": "WEAPON_STUNGUN", "quantity": 1}])

    def test_aviso_activados_no_es_movimiento(self):
        txt = "Logs de armarios activados\nAquí llegarán los movimientos de los armarios de **armeroconce**."
        p = parse_embed(txt)
        self.assertIsNone(p["action"])
        self.assertEqual(p["items"], [])

    def test_validador_alerta_ilegal_en_formato_nuevo(self):
        txt = NUEVO_GUARDADO.replace("x82 Agua (`water`)", "x30 Balas (`ammo-9`)")
        resultado = validate(txt)
        self.assertIn("ALERT: true", resultado)
        self.assertIn("ILLEGAL_ITEMS: ammo-9 x30", resultado)


def _u(discord_id, **kwargs):
    base = {
        "discord_id": str(discord_id),
        "steam_url": "",
        "steam_vanity": "",
        "steam_id64": "",
        "steam_name": "",
        "player_name": "",
        "player_tag": "",
        "steam_identifier": "",
    }
    base.update(kwargs)
    return base


class TestSteamResolver(unittest.TestCase):
    def test_normalizar_clave(self):
        self.assertEqual(normalizar_clave_steam("MONO-QUE VUELVA CN"), "monoquevuelvacn")
        self.assertEqual(normalizar_clave_steam("https://steamcommunity.com/id/AqYxqui/"), "aqyxqui")
        self.assertEqual(normalizar_clave_steam("Ari G <3"), "arig3")
        self.assertEqual(normalizar_clave_steam(""), "")

    def test_parsear_url_vanity(self):
        info = steam_resolver.parsear_url_steam("https://steamcommunity.com/id/AqYxqui/")
        self.assertEqual(info["steam_vanity"], "AqYxqui")
        self.assertEqual(info["steam_id64"], "")

    def test_parsear_url_profiles(self):
        info = steam_resolver.parsear_url_steam("https://steamcommunity.com/profiles/76561198870570365/")
        self.assertEqual(info["steam_id64"], "76561198870570365")
        self.assertEqual(info["steam_vanity"], "")

    def test_extraer_de_pin_solo_steam(self):
        contenido = (
            "Nombre IC: Chloe Deathkill Guzsie\n"
            "Numero IC: (520) 398-2211\n"
            "IBAN IC: NX14 0975 2865 6157 0713\n"
            "Steam URL/Nombre: https://steamcommunity.com/id/AqYxqui/"
        )
        info = steam_resolver.extraer_steam_de_texto(contenido)
        self.assertEqual(info["steam_vanity"], "AqYxqui")
        self.assertNotIn("IBAN", str(info))

    def test_resuelve_por_identificador_primero(self):
        usuarios = [
            _u(111, steam_vanity="maui"),
            _u(222, steam_identifier="char1:11000015d77a992"),
        ]
        self.assertEqual(
            steam_resolver.resolver_en_lista(usuarios, "Maui", "", "char1:11000015d77a992"),
            "222",
        )

    def test_resuelve_por_vanity_normalizado(self):
        usuarios = [_u(111, steam_vanity="AqYxqui"), _u(222, player_name="otro")]
        self.assertEqual(steam_resolver.resolver_en_lista(usuarios, "aqyxqui"), "111")

    def test_resuelve_por_nombre_observado(self):
        usuarios = [_u(111, player_name="MONO-QUE VUELVA CN")]
        self.assertEqual(
            steam_resolver.resolver_en_lista(usuarios, "mono que vuelva cn"),
            "111",
        )

    def test_tag_solo_no_resuelve(self):
        usuarios = [_u(111, player_name="stevendeathkill", player_tag="1754")]
        self.assertIsNone(steam_resolver.resolver_en_lista(usuarios, "nombre-distinto", "1754"))

    def test_tag_solo_desenpata_entre_mismo_nombre(self):
        usuarios = [
            _u(111, player_name="Maximo", player_tag="111"),
            _u(222, player_name="Maximo", player_tag="999"),
        ]
        self.assertEqual(steam_resolver.resolver_en_lista(usuarios, "Maximo", "999"), "222")

    def test_sin_match_none(self):
        usuarios = [_u(111, steam_vanity="aqyxqui")]
        self.assertIsNone(steam_resolver.resolver_en_lista(usuarios, "nadie"))


class _CanalPins:
    def __init__(self, pins):
        self._pins = pins

    async def pins(self):
        return self._pins


class _Categoria:
    def __init__(self, canales):
        self.channels = canales


class _GuildPins:
    def __init__(self, categorias):
        self._categorias = categorias

    def get_channel(self, canal_id):
        return self._categorias.get(canal_id)


def _pin(autor_id, contenido, titulo_embed=None):
    embeds = []
    if titulo_embed:
        embeds = [SimpleNamespace(title=titulo_embed)]
    return SimpleNamespace(
        author=SimpleNamespace(id=autor_id, bot=False),
        content=contenido,
        embeds=embeds,
    )


class TestPoblarDesdePins(unittest.IsolatedAsyncioTestCase):
    async def test_pobla_vanity_e_id64(self):
        canal1 = _CanalPins([
            _pin(616002099246792724,
                 "Nombre IC: Chloe Deathkill Guzsie\nSteam URL/Nombre: https://steamcommunity.com/id/AqYxqui/",
                 "Steam Community :: AqYxqui"),
            _pin(999, "mensaje sin steam"),
        ])
        canal2 = _CanalPins([
            _pin(399650912391528461,
                 "Steam URL: https://steamcommunity.com/profiles/76561198870570365/"),
        ])
        guild = _GuildPins({111: _Categoria([canal1]), 222: _Categoria([canal2])})
        bot = SimpleNamespace(guilds=[guild])
        guardados = []

        def fake_upsert(discord_id, **kwargs):
            guardados.append((str(discord_id), kwargs))
            return 1

        with patch.object(db, "upsert_steam_usuario", side_effect=fake_upsert):
            total = await steam_resolver.poblar_desde_pins(bot, categorias=(111, 222))

        self.assertEqual(total, 2)
        self.assertEqual(guardados[0][0], "616002099246792724")
        self.assertEqual(guardados[0][1]["steam_vanity"], "AqYxqui")
        self.assertEqual(guardados[0][1]["steam_name"], "AqYxqui")
        self.assertNotIn("iban", str(guardados[0][1]).lower())
        self.assertEqual(guardados[1][1]["steam_id64"], "76561198870570365")


class TestSteamUsuariosDb(unittest.TestCase):
    def _fake_conn(self, fetchone=(), fetchall=()):
        conn = Mock()
        cur = Mock()
        cur.fetchone.return_value = fetchone or None
        cur.fetchall.return_value = list(fetchall)
        conn.cursor.return_value = cur
        return conn, cur

    def test_upsert_on_conflict(self):
        conn, cur = self._fake_conn(fetchone=(7,))
        with patch.object(db, "_try_conn", return_value=conn), \
             patch.object(db, "close_conn"):
            resultado = db.upsert_steam_usuario("111", steam_vanity="aqyxqui", player_tag="1754")

        self.assertEqual(resultado, 7)
        sql = cur.execute.call_args[0][0]
        self.assertIn("ON CONFLICT (discord_id)", sql)
        self.assertIn("INSERT INTO steam_usuarios", sql)

    def test_contar(self):
        conn, cur = self._fake_conn(fetchone=(3,))
        with patch.object(db, "_try_conn", return_value=conn), \
             patch.object(db, "close_conn"):
            self.assertEqual(db.contar_steam_usuarios(), 3)

    def test_listar(self):
        fila = ("111", "https://steamcommunity.com/id/AqYxqui/", "AqYxqui", "", "AqYxqui", "steven", "1754", "")
        conn, cur = self._fake_conn(fetchall=[fila])
        with patch.object(db, "_try_conn", return_value=conn), \
             patch.object(db, "close_conn"):
            usuarios = db.listar_steam_usuarios()

        self.assertEqual(len(usuarios), 1)
        self.assertEqual(usuarios[0]["steam_vanity"], "AqYxqui")
        self.assertEqual(usuarios[0]["discord_id"], "111")


if __name__ == "__main__":
    unittest.main()
