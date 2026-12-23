"""Política de autor para la conversación automática.

Solo el postulante dueño del ticket y los miembros con el rol Verificado
por ID pueden conversar sin mencionar al bot. Cualquier otro usuario
(incluidos administradores, moderadores y staff) necesita una mención real
de Discord al usuario del bot o responder al mensaje del bot con el botón
"Responder" de Discord; cualquiera de las dos habilita una respuesta puntual.
"""

import re

import discord

VERIFICADO_ROLE_ID = 1306131425304514611

CATEGORIAS = ("POSTULANTE", "VERIFICADO", "TERCERO", "BOT")

_TOMA_CONTROL = re.compile(
    r"(?:yo\s+)?me\s+hago\s+cargo|me\s+encargo\s+(?:yo|de)|yo\s+me\s+encargo|"
    r"(?:yo\s+)?lo\s+tomo\s+yo|yo\s+lo\s+atiendo|a\s+partir\s+de\s+(?:aqu[ií]|ahora)|"
    r"sigo\s+yo\s+(?:desde|en)|intervengo\s+yo|me\s+encargo\s+yo",
    re.IGNORECASE,
)


_REANUDACION = re.compile(
    r"(?:reanud[aá]|segu[ií]|contin[uú][aá]|sigue|volver\s+a\s+hablar|"
    r"retom[aá]|activ[aá]\s+la\s+ia)\b",
    re.IGNORECASE,
)


def es_reanudacion(texto):
    """Un administrador pide explícitamente que la IA vuelva a intervenir."""
    return bool(_REANUDACION.search(texto or ""))


_SOLICITUD_ENTREVISTADOR = re.compile(
    r"(?:quiero|necesito|puedo|deseo|hace falta|manda|trae|llam[aá]|pasame|pasa)\s+"
    r"(?:hablar|conversation|conversar|ver|atender|alguien|un|una)?\s*"
    r"(?:con\s+)?(?:un\s+)?(?:entrevistador|encargado|staff|humano|persona|miembro\s+del\s+equipo|administrador)",
    re.IGNORECASE,
)


def es_solicitud_entrevistador(texto):
    """El postulante pide explícitamente intervención humana."""
    return bool(_SOLICITUD_ENTREVISTADOR.search(texto or ""))


def es_toma_de_control(texto):
    """Detecta que un humano declara que asume el ticket desde ahora."""
    return bool(_TOMA_CONTROL.search(texto or ""))


_ORDEN_APROBAR = re.compile(
    r"\b(?:aprob[aá]|aprueb[aá]|aprobar|acept[aá])\b", re.IGNORECASE
)
_ORDEN_RECHAZAR = re.compile(
    r"\b(?:rechaz[aá]|rechazar|deneg[aá]|denegar)\b", re.IGNORECASE
)
_ORDEN_CERRAR_POSTULACION = re.compile(
    r"\b(?:cerr[aá]|cerrar|cierr[aá]|cierren|finaliz[aá]|finalizar)\b"
    r"[^\n]{0,40}\b(?:postulaci[oó]n|entrevista)\b",
    re.IGNORECASE,
)
_ORDEN_BLACKLIST = re.compile(
    r"\bblacklist\b|\bblackliste[aá]\b", re.IGNORECASE
)
_ORDEN_DESBLACKLIST = re.compile(
    r"\b(?:sac\w*|quit\w*|remov\w*|borr\w*|limpi\w*|unblacklist|desblacklist\w*)"
    r"\b[^\n]{0,60}\bblacklist\b"
    r"|\bunblacklist\b|\bdesblacklist\w*",
    re.IGNORECASE,
)
_NEGACION_ORDEN = re.compile(
    r"\bno\s+(?:lo\s+|la\s+|le\s+)?(?:aprueb|aprob|rechac|deneg|blacklist|"
    r"saqu|sac|quit|remov|borr|limpi|cerr|cierr|finalic)",
    re.IGNORECASE,
)


def hay_negacion(texto):
    return bool(_NEGACION_ORDEN.search(texto or ""))


def _es_orden(texto, patron):
    texto = texto or ""
    if "?" in texto or hay_negacion(texto):
        return False
    return bool(patron.search(texto))


def es_orden_de_aprobacion(texto):
    """Un entrevistador ordena aprobar (no pregunta por el estado)."""
    return _es_orden(texto, _ORDEN_APROBAR)


def es_orden_de_rechazo(texto):
    """Un entrevistador ordena rechazar o cerrar la postulación."""
    return (
        _es_orden(texto, _ORDEN_RECHAZAR)
        or _es_orden(texto, _ORDEN_CERRAR_POSTULACION)
    )


def es_orden_de_blacklist(texto):
    """Un entrevistador ordena poner al usuario en la blacklist."""
    return _es_orden(texto, _ORDEN_BLACKLIST)


def es_orden_de_desblacklist(texto):
    """Un entrevistador ordena sacar al usuario de la blacklist."""
    return _es_orden(texto, _ORDEN_DESBLACKLIST)


def mencion_real(message, bot=None):
    """Detecta menciones reales por ID. Nunca busca el nombre en el texto."""
    bot_id = getattr(getattr(bot, "user", None), "id", None)
    if bot_id is None:
        return False
    menciones = getattr(message, "mentions", None) or []
    if isinstance(menciones, (list, tuple, set)):
        for mencion in menciones:
            if getattr(mencion, "id", None) == bot_id:
                return True
            if isinstance(mencion, dict) and mencion.get("id") == bot_id:
                return True
    return False


def es_administrador_real(author):
    permisos = getattr(author, "guild_permissions", None)
    return bool(permisos and getattr(permisos, "administrator", False) is True)


def es_verificado(author, config=None):
    """Comprueba el rol por ID, nunca por nombre."""
    rol_id = int((config or {}).get("verified_role_id", VERIFICADO_ROLE_ID))
    roles = getattr(author, "roles", None) or []
    try:
        iterable = iter(roles)
    except TypeError:
        return False
    return any(getattr(rol, "id", None) == rol_id for rol in iterable)


def es_staff(author):
    if es_administrador_real(author):
        return True
    if not isinstance(author, discord.Member):
        return False
    try:
        from cogs import blacklist_cog
        return bool(blacklist_cog._es_staff(author))
    except Exception:
        return False


def clasificar(message, bot=None, app=None, config=None, respondiendo_al_bot=False):
    """Devuelve la categoría del autor y si puede intervenir."""
    author = getattr(message, "author", None)
    bot_id = getattr(getattr(bot, "user", None), "id", None)
    author_id = getattr(author, "id", None)
    mencion = mencion_real(message, bot) or bool(respondiendo_al_bot)
    activacion_explicita = bool(mencion)

    if author is None or getattr(author, "bot", False) or (
        bot_id is not None and author_id == bot_id
    ):
        return {
            "categoria": "BOT", "autor_id": author_id,
            "mencion": mencion, "activacion_explicita": activacion_explicita,
            "puede_observar": False,
            "puede_responder": False, "es_postulante": False,
            "es_verificado": False, "es_staff": False,
        }

    user_id = (app or {}).get("user_id")
    es_postulante = bool(user_id is not None and str(user_id) == str(author_id))
    verificado = es_verificado(author, config)
    staff = es_staff(author)

    # El dueño del ticket conserva su capacidad aunque tenga otros roles.
    if es_postulante:
        categoria = "POSTULANTE"
        puede_observar = True
        puede_responder = True
    elif staff:
        # La intervención humana tiene prioridad: requiere mención explícita.
        categoria = "TERCERO"
        puede_observar = False
        puede_responder = mencion
    elif verificado:
        categoria = "VERIFICADO"
        puede_observar = True
        puede_responder = True
    else:
        categoria = "TERCERO"
        puede_observar = False
        puede_responder = mencion

    return {
        "categoria": categoria,
        "autor_id": author_id,
        "mencion": mencion,
        "activacion_explicita": activacion_explicita,
        "puede_observar": puede_observar,
        "puede_responder": puede_responder,
        "es_postulante": es_postulante,
        "es_verificado": verificado,
        "es_staff": staff,
    }
