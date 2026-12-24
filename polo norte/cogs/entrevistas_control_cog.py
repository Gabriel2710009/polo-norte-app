"""Control de entrevistas por lenguaje natural.

Escucha mensajes que mencionan al bot en cualquier canal. Solo un
administrador real de Discord puede dar la orden; la IA la interpreta y el
backend la valida y persiste. También anuncia los cambios y reabre solo al
vencer el plazo.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone

from services import entrevistas_control as control
from services import entrevistas_control_ia as control_ia
from services import log_actions
from utils import config_manager

logger = logging.getLogger("EntrevistasControlCog")

_TEMA_RE = re.compile(r"entrevista|postulaci", re.IGNORECASE)

_FALLBACK_NO_ENTENDI = (
    "Uh, no te entendí 😅 ¿Me lo repetís? Por ejemplo: "
    "«cerrá las entrevistas 7 días» o «abrí las entrevistas»."
)

_reapertura_task: asyncio.Task | None = None
_reapertura_wake: asyncio.Event | None = None


def _wake_event() -> asyncio.Event:
    global _reapertura_wake
    if _reapertura_wake is None:
        _reapertura_wake = asyncio.Event()
    return _reapertura_wake


def _categoria_tickets() -> int:
    """Categoría de los tickets de postulación, definida por el módulo de blacklist."""
    try:
        from cogs import blacklist_cog
        return int(getattr(blacklist_cog, "POSTULACIONES_CATEGORY_ID", 0) or 0)
    except Exception:
        return 0


def es_ticket_de_postulacion(message) -> bool:
    """True si el mensaje viene de un ticket de postulación.

    Dentro de un ticket las órdenes de abrir/cerrar postulaciones no se
    interpretan: «cerrá la postulación» ahí significa cerrar ESA postulación,
    no todas. De eso se encarga el bot del ticket.
    """
    canal = getattr(message, "channel", None)
    if canal is None:
        return False
    categoria = _categoria_tickets()
    return bool(categoria) and getattr(canal, "category_id", None) == categoria


def _menciona_en_contenido(message, bot_user) -> bool:
    """El bot aparece escrito en el texto, no solo como ping de respuesta."""
    user_id = getattr(bot_user, "id", None)
    if user_id is None:
        return False
    contenido = getattr(message, "content", "") or ""
    return f"<@{user_id}>" in contenido or f"<@!{user_id}>" in contenido


def menciona_al_bot(message, bot_user) -> bool:
    user_id = getattr(bot_user, "id", None)
    if user_id is None:
        return False
    for usuario in getattr(message, "mentions", None) or []:
        if getattr(usuario, "id", None) == user_id:
            return True
    return _menciona_en_contenido(message, bot_user)


def es_administrador(member) -> bool:
    """Solo el permiso real de Administrador de Discord."""
    permisos = getattr(member, "guild_permissions", None)
    return (
        member is not None
        and not getattr(member, "bot", False)
        and getattr(permisos, "administrator", False) is True
    )


async def _responder(message, texto: str):
    try:
        await message.reply(texto, mention_author=False)
    except Exception as e:
        logger.warning("No se pudo responder la orden de entrevistas: %s", e)


async def _anunciar(bot, texto: str, origen_channel_id=None):
    """Publica en el canal de anuncios, salvo que el origen sea ese mismo."""
    if origen_channel_id == control.CANAL_ANUNCIOS_ENTREVISTAS_ID:
        return
    canal = bot.get_channel(control.CANAL_ANUNCIOS_ENTREVISTAS_ID) if bot else None
    if canal is None:
        logger.warning(
            "Canal de anuncios de entrevistas no disponible: %s",
            control.CANAL_ANUNCIOS_ENTREVISTAS_ID,
        )
        return
    try:
        await canal.send(texto)
    except Exception as e:
        logger.warning("No se pudo anunciar el estado de entrevistas: %s", e)


def _cambio_relevante(antes, despues) -> bool:
    a = control.estado_efectivo(antes)
    d = control.estado_efectivo(despues)
    return (a["abiertas"], a.get("hasta")) != (d["abiertas"], d.get("hasta"))


async def _registrar_log(accion: str, estado: dict, autor_id: str | None = None):
    """Deja constancia en el log del servidor y en el canal de logs de Discord."""
    efectivo = control.estado_efectivo(estado)
    quien = f"<@{autor_id}> (`{autor_id}`)" if autor_id else "Automático"
    detalle = (
        f"**Por:** {quien}\n"
        f"**Acción:** {accion}\n"
        f"**Estado:** {'abiertas' if efectivo['abiertas'] else 'cerradas'}"
    )
    hasta = efectivo.get("hasta")
    if hasta is not None:
        detalle += f"\n**Reapertura:** <t:{int(hasta.timestamp())}:f>"
    try:
        await log_actions.log_info_discord("🎤 Control de entrevistas", detalle)
    except Exception as e:
        logger.warning("No se pudo registrar el cambio de entrevistas: %s", e)


async def manejar_orden(message, bot, config: dict | None = None) -> bool:
    """Procesa el mensaje si corresponde. Devuelve True si lo atendió."""
    if getattr(message, "guild", None) is None:
        return False
    autor = getattr(message, "author", None)
    if autor is None or getattr(autor, "bot", False):
        return False
    if es_ticket_de_postulacion(message):
        logger.info(
            "Orden de entrevistas ignorada dentro de un ticket de postulación: canal=%s autor=%s",
            getattr(getattr(message, "channel", None), "id", None),
            getattr(autor, "id", None),
        )
        return False
    bot_user = getattr(bot, "user", None)
    mencionado = menciona_al_bot(message, bot_user)
    en_anuncios = (
        getattr(getattr(message, "channel", None), "id", None)
        == control.CANAL_ANUNCIOS_ENTREVISTAS_ID
    )
    # El ping que Discord agrega al responder un mensaje del bot no es una
    # orden dirigida al bot: sin mención escrita en el texto se exige que el
    # mensaje hable del tema (en anuncios, o como respuesta a un mensaje).
    explicita = _menciona_en_contenido(message, bot_user)
    tema = bool(_TEMA_RE.search(getattr(message, "content", "") or ""))
    if not explicita and not (tema and (mencionado or en_anuncios)):
        return False
    if not es_administrador(autor):
        logger.info(
            "Orden de entrevistas ignorada (sin Administrador): autor=%s",
            getattr(autor, "id", None),
        )
        return False

    texto = (getattr(message, "content", "") or "").strip()
    if not texto:
        return False

    if config is None:
        try:
            config = config_manager.load_ai_applications_config()
        except Exception as e:
            logger.warning("No se pudo cargar la config de IA: %s", e)
            config = {}

    estado = control.cargar_estado()
    resultado = await control_ia.interpretar(
        texto, estado, config, contexto_anuncios=en_anuncios
    )
    if not resultado.get("ok"):
        await _responder(message, _FALLBACK_NO_ENTENDI)
        return True

    orden = resultado.get("orden") or {}
    accion = orden.get("accion")
    nuevo = None
    try:
        if accion == "cerrar":
            nuevo = control.cerrar_entrevistas(
                hasta=orden.get("hasta"),
                motivo=orden.get("motivo") or "",
                actualizado_por=str(getattr(autor, "id", "")),
            )
            respuesta = control.confirmacion_cierre(nuevo)
        elif accion == "abrir":
            nuevo = control.abrir_entrevistas(
                actualizado_por=str(getattr(autor, "id", ""))
            )
            respuesta = control.confirmacion_apertura()
        elif accion == "consultar":
            respuesta = control.mensaje_estado(estado)
        else:
            respuesta = orden.get("reply") or _FALLBACK_NO_ENTENDI
    except Exception:
        logger.exception("Error aplicando la orden de entrevistas")
        await _responder(
            message,
            "No pude guardar el cambio 😔 Probá de nuevo en un ratito.",
        )
        return True

    await _responder(message, respuesta)
    if nuevo is not None:
        await _registrar_log(
            accion, nuevo, str(getattr(autor, "id", ""))
        )
    if nuevo is not None and _cambio_relevante(estado, nuevo):
        anuncio = (
            control.mensaje_cierre(nuevo)
            if accion == "cerrar"
            else control.mensaje_reapertura()
        )
        await _anunciar(
            bot, anuncio,
            origen_channel_id=getattr(getattr(message, "channel", None), "id", None),
        )
        # El task de reapertura recalcula su espera con el estado nuevo.
        _wake_event().set()
    logger.info(
        "Orden de entrevistas aplicada: accion=%s por=%s",
        accion, getattr(autor, "id", None),
    )
    return True


async def _revisar_reapertura(bot) -> bool:
    """Reabre y anuncia si el plazo venció. Devuelve True si reabrió."""
    estado = control.cargar_estado()
    if not control.necesita_reapertura(estado):
        return False
    nuevo = control.abrir_entrevistas(actualizado_por="reapertura_automatica")
    await _anunciar(bot, control.mensaje_reapertura())
    await _registrar_log("reapertura_automatica", nuevo)
    logger.info("Entrevistas reabiertas automáticamente al vencer el plazo")
    return True


def _timeout_revision(estado, ahora=None):
    """Segundos hasta la próxima revisión: exacto al plazo, o None (sin sondeo).

    Abierto, o cerrado sin fecha, no se revisa solo: se espera a que una orden
    despierte al task.
    """
    if estado.get("abiertas") or estado.get("hasta") is None:
        return None
    restante = (
        estado["hasta"] - (ahora or datetime.now(timezone.utc))
    ).total_seconds()
    return max(1.0, restante + 2)


async def _esperar_siguiente_revision():
    evento = _wake_event()
    timeout = _timeout_revision(control.estado_actual())
    try:
        await asyncio.wait_for(evento.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        pass
    finally:
        evento.clear()


async def _loop_reapertura(bot):
    while True:
        try:
            await _revisar_reapertura(bot)
        except Exception:
            logger.exception("Error revisando la reapertura de entrevistas")
        await _esperar_siguiente_revision()


async def setup(bot):
    global _reapertura_task

    try:
        control.refrescar_cache()
    except Exception as e:
        logger.warning("No se pudo refrescar el estado de entrevistas: %s", e)

    async def on_message(message):
        try:
            await manejar_orden(message, bot)
        except Exception:
            logger.exception("Error no manejado en el control de entrevistas")

    bot.add_listener(on_message, "on_message")

    if _reapertura_task is None or _reapertura_task.done():
        _reapertura_task = asyncio.create_task(_loop_reapertura(bot))

    logger.info(
        "Control natural de entrevistas registrado (solo administradores); "
        "anuncios en %s",
        control.CANAL_ANUNCIOS_ENTREVISTAS_ID,
    )


async def teardown(bot):
    global _reapertura_task
    if _reapertura_task is not None and not _reapertura_task.done():
        _reapertura_task.cancel()
        try:
            await _reapertura_task
        except asyncio.CancelledError:
            pass
    _reapertura_task = None
