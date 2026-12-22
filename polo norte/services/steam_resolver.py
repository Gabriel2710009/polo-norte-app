"""Resolución Steam -> Discord para los embeds de armario.

El formato nuevo de armario no trae Discord: solo trae el nombre de Steam
del jugador (y un #número que no garantiza estabilidad, porque el servidor
tuvo muchos cambios). La fuente fuerte es la Steam URL fijada en el canal
privado de cada trabajador (vanity `/id/Nombre/` o SteamID64 `/profiles/.../`),
complementada con lo que se aprende de los embeds viejos que sí traían
Discord + identificador + nombre en el mismo mensaje.

Del mensaje fijado solo se lee la línea de Steam URL. Nunca se guardan
IBAN, teléfono ni nombre IC.
"""

import logging
import re

import database as db
from utils.items import normalizar_clave_steam

logger = logging.getLogger("SteamResolver")

# Las mismas tres categorías de trabajadores que usa el resto del bot.
CATEGORIAS_TRABAJADORES = (
    1307135109132189766,
    1338628970467426344,
    1338630902099607594,
)


def parsear_url_steam(valor) -> dict:
    texto = str(valor or "").strip().strip("<>,.;")
    resultado = {"steam_url": "", "steam_vanity": "", "steam_id64": ""}
    if not texto:
        return resultado
    resultado["steam_url"] = texto
    m = re.search(r"steamcommunity\.com/(?:id|profiles)/([^/\s]+)", texto, re.IGNORECASE)
    segmento = m.group(1) if m else texto.split("/")[0]
    segmento = segmento.strip()
    if segmento.isdigit() and len(segmento) >= 10:
        resultado["steam_id64"] = segmento
    elif segmento:
        resultado["steam_vanity"] = segmento
    return resultado


def extraer_steam_de_texto(contenido):
    m = re.search(r"steam\s*url(?:/nombre)?\s*:\s*(\S+)", str(contenido or ""), re.IGNORECASE)
    if not m:
        return None
    return parsear_url_steam(m.group(1))


def _clave(valor) -> str:
    return normalizar_clave_steam(valor or "")


def resolver_en_lista(usuarios, player_name="", player_tag="", identifier=""):
    """Primer nivel con candidatos gana; el #tag solo desempataba dentro del nivel."""
    usuarios = list(usuarios or [])

    def elegir(candidatos):
        if not candidatos:
            return None

        def puntaje_tag(u):
            return 1 if str(player_tag or "") and str(u.get("player_tag") or "") == str(player_tag) else 0

        candidatos.sort(key=puntaje_tag, reverse=True)
        return candidatos[0].get("discord_id")

    ident = str(identifier or "").strip().lower()
    if ident:
        exactos = [
            u for u in usuarios
            if str(u.get("steam_identifier") or "").strip().lower() == ident
            or str(u.get("steam_id64") or "").strip() == ident
        ]
        discord_id = elegir(exactos)
        if discord_id:
            return discord_id

    clave_nombre = _clave(player_name)
    if clave_nombre:
        for campo in ("steam_vanity", "steam_name", "player_name"):
            candidatos = [
                u for u in usuarios
                if _clave(u.get(campo)) and _clave(u.get(campo)) == clave_nombre
            ]
            discord_id = elegir(candidatos)
            if discord_id:
                return discord_id
    return None


def resolver_discord_id(player_name="", player_tag="", identifier=""):
    try:
        usuarios = db.listar_steam_usuarios()
    except Exception as exc:
        logger.warning("No se pudo listar steam_usuarios: %s", exc)
        return None
    return resolver_en_lista(usuarios, player_name, player_tag, identifier)


def aprender_desde_stash(parsed):
    """Aprende el mapeo cuando un embed trae Discord + nombre Steam juntos."""
    if not parsed or not parsed.get("discord_id"):
        return None
    try:
        return db.upsert_steam_usuario(
            discord_id=parsed.get("discord_id"),
            player_name=parsed.get("player") or "",
            player_tag=parsed.get("player_tag") or "",
            steam_identifier=parsed.get("identifier") or "",
        )
    except Exception as exc:
        logger.warning("No se pudo aprender mapeo Steam: %s", exc)
        return None


async def poblar_desde_pins(bot, categorias=None):
    """Lee la Steam URL fijada en cada canal privado y la guarda por Discord.

    El autor del mensaje fijado es el propio trabajador.
    """
    guilds = getattr(bot, "guilds", []) or []
    if not guilds:
        return 0
    guild = guilds[0]
    categorias = tuple(categorias or CATEGORIAS_TRABAJADORES)
    guardados = 0

    for categoria_id in categorias:
        categoria = guild.get_channel(int(categoria_id))
        if categoria is None:
            continue
        for canal in getattr(categoria, "channels", []) or []:
            if not hasattr(canal, "pins"):
                continue
            try:
                pins = await canal.pins()
            except Exception as exc:
                logger.debug("Sin pins legibles en canal %s: %s", getattr(canal, "id", "?"), exc)
                continue
            for mensaje in pins or []:
                autor = getattr(mensaje, "author", None)
                if autor is None or getattr(autor, "bot", False):
                    continue
                info = extraer_steam_de_texto(getattr(mensaje, "content", ""))
                if not info:
                    continue
                steam_name = ""
                for embed in getattr(mensaje, "embeds", []) or []:
                    m = re.search(r"Steam Community ::\s*(.+)", getattr(embed, "title", "") or "")
                    if m:
                        steam_name = m.group(1).strip()
                        break
                db.upsert_steam_usuario(
                    discord_id=autor.id,
                    steam_name=steam_name,
                    **info,
                )
                guardados += 1
    logger.info("Steam sync desde pins: %s usuarios guardados", guardados)
    return guardados
