"""Política de autor para la conversación automática.

Solo el postulante dueño del ticket y los miembros con el rol Verificado
por ID pueden conversar sin mencionar al bot. Cualquier otro usuario
(incluidos administradores, moderadores y staff) necesita una mención real
de Discord al usuario del bot, y esa mención habilita una respuesta puntual.
"""

import discord

VERIFICADO_ROLE_ID = 1306131425304514611

CATEGORIAS = ("POSTULANTE", "VERIFICADO", "TERCERO", "BOT")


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


def clasificar(message, bot=None, app=None, config=None):
    """Devuelve la categoría del autor y si puede intervenir."""
    author = getattr(message, "author", None)
    bot_id = getattr(getattr(bot, "user", None), "id", None)
    author_id = getattr(author, "id", None)
    mencion = mencion_real(message, bot)

    if author is None or getattr(author, "bot", False) or (
        bot_id is not None and author_id == bot_id
    ):
        return {
            "categoria": "BOT", "autor_id": author_id,
            "mencion": mencion, "puede_observar": False,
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
        "puede_observar": puede_observar,
        "puede_responder": puede_responder,
        "es_postulante": es_postulante,
        "es_verificado": verificado,
        "es_staff": staff,
    }
