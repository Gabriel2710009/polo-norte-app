"""Observador de tickets de postulación — Fase F1 (dry-run).

Responsabilidades:
  * integrarse con el detector existente en ``cogs/blacklist_cog.py``;
  * crear/recuperar el estado de cada ticket en PostgreSQL;
  * registrar mensajes nuevos, editados y eliminados, con deduplicación;
  * agrupar eventos con debounce y exponer métricas por ``/ai_estado``.

Este módulo NO llama a ningún modelo, NO envía mensajes a postulantes y NO
ejecuta acciones sobre Discord (roles, canales ni aprobaciones).
"""

import json
import logging
import re
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import discord

from database import ai_applications_db
from services.ai_applications import (
    authors, conversation, events, lifecycle, messages, notifications, pipeline,
    provider, retention, security,
)
from utils import config_manager

logger = logging.getLogger("AIApplications")

_bot = None
_config = {}
_initialized = False
_mode = "dry_run"
_supervisor_status = "DESCONOCIDO"
_debouncer = None
_state = {
    "init_error": None,
    "errors": 0,
    "tickets_observados": 0,
    "eventos_registrados": 0,
}


def _active():
    return bool(_initialized and _config.get("enabled", False))


def _category_id():
    """La categoría la define el módulo existente, no una copia local."""
    try:
        from cogs import blacklist_cog
        return int(getattr(blacklist_cog, "POSTULACIONES_CATEGORY_ID", 0) or 0)
    except Exception:
        return 0


def _es_staff_safe(author):
    if author is None or not isinstance(author, discord.Member):
        return False
    try:
        from cogs import blacklist_cog
        return bool(blacklist_cog._es_staff(author))
    except Exception:
        return False


def _es_bot(message, bot=None):
    author = getattr(message, "author", None)
    cliente = bot or _bot
    bot_id = getattr(getattr(cliente, "user", None), "id", None)
    author_id = getattr(author, "id", None)
    return bool(getattr(author, "bot", False)) or (
        bot_id is not None and author_id is not None and bot_id == author_id
    )


def _timestamp(message):
    for attr in ("created_at", "edited_at"):
        value = getattr(message, attr, None)
        if isinstance(value, datetime):
            return value
    return datetime.now(timezone.utc)


def _check_supervisor_channel(bot, channel_id):
    """Solo comprueba permisos. No envía mensajes de prueba en F1."""
    try:
        cid = int(channel_id)
    except (TypeError, ValueError):
        return "ID_INVALIDO"

    channel = None
    try:
        channel = bot.get_channel(cid)
    except Exception as e:
        logger.warning("[AI_F1] supervisor_channel_error id=%s error=%s", cid, e)
        return "ERROR_CONSULTA"

    if channel is None:
        logger.warning("[AI_F1] supervisor_channel_no_encontrado id=%s", cid)
        return "NO_ENCONTRADO"
    if not isinstance(channel, discord.TextChannel):
        logger.warning("[AI_F1] supervisor_channel_tipo_invalido id=%s", cid)
        return "TIPO_INVALIDO"

    try:
        me = channel.guild.me
        permisos = channel.permissions_for(me)
        if not permisos.view_channel:
            logger.warning("[AI_F1] supervisor_sin_view_channel id=%s", cid)
            return "SIN_VIEW_CHANNEL"
        if not permisos.send_messages:
            logger.warning("[AI_F1] supervisor_sin_send_messages id=%s", cid)
            return "SIN_SEND_MESSAGES"
    except Exception as e:
        logger.warning("[AI_F1] supervisor_error_permisos id=%s error=%s", cid, e)
        return "ERROR_PERMISOS"

    logger.info("[AI_F1] supervisor_channel_ok id=%s", cid)
    return "OK"


async def _flush(channel_id, event_ids):
    """Marca los eventos y, si la flag está activa, dispara el análisis."""
    global _state
    try:
        total = ai_applications_db.marcar_procesados(event_ids)
        logger.info(
            "[AI] eventos_procesados channel=%s total=%s mode=%s",
            channel_id, total, _mode,
        )
    except Exception as e:
        _state["errors"] += 1
        logger.warning(
            "[AI] error_procesando_eventos channel=%s total=%s error=%s",
            channel_id, len(event_ids), e,
        )
        return

    if not _config.get("analysis_enabled", False):
        return
    try:
        app = ai_applications_db.obtener_aplicacion(str(channel_id))
        # Toda derivación (BLOQUEADO / HUMAN_REVIEW) pausa la IA en el ticket.
        if not app or app.get("state") in (
            "BLOQUEADO", "HUMAN_REVIEW", "PAUSADO", "ARCHIVADO"
        ):
            return
        canal = _bot.get_channel(int(channel_id)) if _bot is not None else None
        if canal is not None and _config.get("typing_enabled", True):
            try:
                async with canal.typing():
                    resultado = await pipeline.procesar(
                        app["id"], _config, bot=_bot, channel=canal
                    )
            except AttributeError:
                # Canales mock o sin soporte de typing.
                resultado = await pipeline.procesar(
                    app["id"], _config, bot=_bot, channel=canal
                )
        else:
            resultado = await pipeline.procesar(
                app["id"], _config, bot=_bot, channel=canal
            )
        logger.info(
            "[AI] analisis_completado app=%s veredicto=%s origen=%s",
            app["id"], resultado.get("verdict"), resultado.get("origen"),
        )
    except Exception as e:
        _state["errors"] += 1
        logger.warning("[AI] error_analizando channel=%s error=%s", channel_id, e)


async def _chequear_seguridad(application_id, message_id, contenido, channel=None):
    """Capa determinista: corre aunque `analysis_enabled` esté apagada."""
    global _state
    flags = security.clasificar(contenido)
    if not (flags["injection"] or flags["insult"] or flags["dudoso"]):
        return False

    app = ai_applications_db.obtener_aplicacion_por_id(application_id)
    if not app or app.get("state") in ("BLOQUEADO", "ARCHIVADO"):
        return False
    ya = [
        i for i in ai_applications_db.listar_incidentes(application_id, solo_abiertos=True)
        if str(i.get("message_id")) == str(message_id)
    ]
    if ya:
        return True

    cle = "INJECTION" if flags["injection"] else (
        "INSULT" if flags["insult"] else "SUSPICIOUS"
    )
    resumen = security.resumen_incidente(flags, message_id, contenido, cle)
    ai_applications_db.registrar_incidente(
        application_id, cle, resumen["severity"], resumen["message_id"],
        resumen["content_snapshot"], resumen["evidence"],
    )
    if flags["injection"]:
        ai_applications_db.actualizar_aplicacion(
            application_id, state="BLOQUEADO", blocked_at=datetime.now(timezone.utc),
            blocked_reason=resumen["detalle"] or "prompt injection confirmado",
        )
    else:
        ai_applications_db.actualizar_aplicacion(application_id, state="HUMAN_REVIEW")
    # Aviso en el mismo ticket: se deriva al supervisor, sin revelar detalles
    # del incidente ni activar una conversación automática.
    try:
        await notifications.enviar_mensaje_ticket(
            application_id, channel, _config,
            messages.compose_security_derivation(flags["injection"]), "ESCALATION",
            referencia=f"seguridad:{message_id}", reply_to=message_id, bot=_bot,
        )
    except Exception as e:
        _state["errors"] += 1
        logger.warning("[AI] aviso_ticket_incidente_fallo app=%s error=%s", application_id, e)

    await notifications.notificar_logs(
        _bot, _config, application_id,
        notifications.embed_incidente(application_id, resumen, app.get("channel_id")),
    )
    logger.warning("[AI] incidente_registrado app=%s tipo=%s severidad=%s",
                   application_id, cle, resumen["severity"])
    return True


async def _recover_pending():
    """Tras un reinicio, marca como procesados los eventos ya persistidos."""
    try:
        pendientes = ai_applications_db.listar_pendientes()
    except Exception as e:
        _state["errors"] += 1
        logger.warning("[AI_F1] error_recuperando_pendientes error=%s", e)
        return
    for fila in pendientes:
        application_id = fila["application_id"]
        try:
            total = ai_applications_db.marcar_procesados_por_aplicacion(application_id)
            logger.info(
                "[AI] recuperacion_pendientes app=%s total=%s",
                application_id, total,
            )
        except Exception as e:
            _state["errors"] += 1
            logger.warning(
                "[AI] error_recuperando_app app=%s error=%s",
                application_id, e,
            )
            continue

        if _config.get("analysis_enabled", False):
            try:
                app = ai_applications_db.obtener_aplicacion_por_id(application_id)
                if app and app.get("state") not in (
                    "BLOQUEADO", "HUMAN_REVIEW", "ARCHIVADO"
                ):
                    canal = (
                        _bot.get_channel(int(app["channel_id"]))
                        if _bot is not None else None
                    )
                    await pipeline.procesar(
                        application_id, _config, bot=_bot, channel=canal
                    )
            except Exception as e:
                _state["errors"] += 1
                logger.warning(
                    "[AI] error_reprocesando_app app=%s error=%s",
                    application_id, e,
                )


async def setup(bot):
    """Inicializa configuración, tablas, canal supervisor y listeners."""
    global _bot, _config, _initialized, _mode, _supervisor_status, _debouncer, _state

    _bot = bot
    _initialized = False
    _state["init_error"] = None

    try:
        _config = config_manager.load_ai_applications_config()
    except Exception as e:
        _config = dict(config_manager.DEFAULT_AI_APPLICATIONS_CONFIG)
        _state["init_error"] = f"config: {e}"
        _state["errors"] += 1
        logger.warning("[AI_F1] error_cargando_config error=%s", e)

    _mode = str(_config.get("mode", "live") or "live").lower()

    try:
        ai_applications_db.init()
    except Exception as e:
        _state["init_error"] = f"db: {e}"
        _state["errors"] += 1
        logger.error("[AI_F1] init_db_error error=%s", e)
        return

    _supervisor_status = _check_supervisor_channel(
        bot, _config.get("supervisor_channel_id", 0)
    )

    try:
        _debouncer = events.Debouncer(
            _config.get("debounce_seconds", 3.0), _flush
        )
    except Exception as e:
        _debouncer = events.Debouncer(3.0, _flush)
        logger.warning("[AI_F1] debounce_default error=%s", e)

    for nombre, handler in (
        ("on_message_edit", on_message_edit),
        ("on_message_delete", on_message_delete),
        ("on_raw_message_edit", on_raw_message_edit),
        ("on_raw_message_delete", on_raw_message_delete),
    ):
        try:
            bot.add_listener(handler, nombre)
        except Exception as e:
            _state["errors"] += 1
            logger.warning("[AI_F1] listener_error nombre=%s error=%s", nombre, e)

    await _recover_pending()
    try:
        await _recuperar_usuarios()
    except Exception as e:
        _state["errors"] += 1
        logger.warning("[AI] error_recuperando_usuarios error=%s", e)
    if _config.get("maintenance_enabled", False):
        try:
            await retention.reconcile(bot, _config)
            retention.purgar_vencidas()
        except Exception as e:
            _state["errors"] += 1
            logger.warning("[AI] mantenimiento_inicial_error=%s", e)
    _initialized = True
    logger.info(
        "[AI_F1] inicializado enabled=%s mode=%s supervisor=%s category=%s",
        bool(_config.get("enabled", False)), _mode, _supervisor_status, _category_id(),
    )


def observe_channel(channel, bot=None, origen="desconocido", user_id=None):
    """Crea/recupera el ticket si pertenece a la categoría de postulaciones."""
    global _state
    if not _active() or channel is None:
        return None

    categoria = _category_id()
    if not categoria or getattr(channel, "category_id", None) != categoria:
        return None

    try:
        guild_id = getattr(getattr(channel, "guild", None), "id", 0) or 0
        fila = ai_applications_db.asegurar_aplicacion(
            guild_id=guild_id,
            channel_id=getattr(channel, "id", 0),
            user_id=user_id,
            mode=_mode,
            supervisor_status=_supervisor_status,
        )
        if fila:
            _state["tickets_observados"] += 1
            logger.info(
                "[AI_F1] ticket_observado channel=%s guild=%s origen=%s mode=%s",
                fila.get("channel_id"), guild_id, origen, _mode,
            )
        return fila.get("id") if fila else None
    except Exception as e:
        _state["errors"] += 1
        logger.warning(
            "[AI_F1] error_observando_ticket channel=%s origen=%s error=%s",
            getattr(channel, "id", None), origen, e,
        )
        return None


async def _register_event(application_id, message, event_type,
                          author_is_staff=False, autor_categoria="POSTULANTE"):
    global _state
    if application_id is None or message is None or not _active():
        return None

    channel = getattr(message, "channel", None)
    channel_id = str(getattr(channel, "id", 0) or 0)
    message_id = str(getattr(message, "id", 0) or 0)
    contenido = getattr(message, "content", "") or ""
    version = events.event_version(message, event_type)
    hash_valor = events.content_hash(contenido)
    clave = events.dedup_key(channel_id, message_id, event_type, version, hash_valor)

    try:
        event_id = ai_applications_db.registrar_evento(
            application_id=application_id,
            message_id=message_id,
            event_type=event_type,
            dedup_key=clave,
            content_hash=hash_valor,
            version=version,
            author_id=getattr(getattr(message, "author", None), "id", None),
            author_is_staff=author_is_staff,
            content=contenido,
            occurred_at=_timestamp(message),
            autor_categoria=autor_categoria,
        )
    except Exception as e:
        _state["errors"] += 1
        logger.warning(
            "[AI_F1] error_registrando_evento message=%s tipo=%s error=%s",
            message_id, event_type, e,
        )
        return None

    if event_id is None:
        logger.debug(
            "[AI_F1] evento_duplicado message=%s tipo=%s version=%s",
            message_id, event_type, version,
        )
        return None

    _state["eventos_registrados"] += 1
    logger.info(
        "[AI] evento_registrado channel=%s message=%s tipo=%s dedup=%s",
        channel_id, message_id, event_type, clave,
    )
    incidente = await _chequear_seguridad(
        application_id, message_id, contenido, channel
    )
    if incidente:
        return event_id
    if _debouncer is not None:
        await _debouncer.schedule(channel_id, event_id)
    return event_id


def _app_del_canal(message):
    canal = getattr(message, "channel", None)
    if canal is None:
        return None
    try:
        return ai_applications_db.obtener_aplicacion(str(getattr(canal, "id", 0)))
    except Exception:
        return None


def _identificar_creador(channel, bot=None):
    """Reutiliza el detector existente de creador de ticket."""
    try:
        from cogs import blacklist_cog
        return blacklist_cog._identificar_creador(channel, bot or _bot)
    except Exception:
        return None


async def _recuperar_usuarios():
    """Tras un reinicio, recupera el postulante sin consultar historial HTTP."""
    for app in ai_applications_db.listar_activas():
        if app.get("user_id"):
            continue
        try:
            canal = _bot.get_channel(int(app["channel_id"]))
        except Exception:
            canal = None
        if canal is None:
            continue
        # Solo datos ya cacheados; nunca GET /messages que puedan recibir 429.
        usuario = _identificar_creador(canal)
        if usuario:
            ai_applications_db.actualizar_aplicacion(
                app["id"], user_id=str(usuario)
            )
            logger.info(
                "[AI] usuario_recuperado app=%s user=%s", app["id"], usuario
            )


async def _es_respuesta_al_bot(message, bot=None):
    """El botón Responder de Discord también activa al bot."""
    referencia = getattr(message, "reference", None)
    if referencia is None:
        return False
    bot_id = getattr(getattr(bot, "user", None), "id", None)
    if bot_id is None:
        return False
    original = getattr(referencia, "resolved", None)
    if original is None:
        # Solo caché: nunca un GET /messages (genera 429 y satura el gateway).
        mensaje_id = getattr(referencia, "message_id", None)
        if mensaje_id is None or not hasattr(bot, "get_message"):
            return False
        original = bot.get_message(mensaje_id)
    return getattr(getattr(original, "author", None), "id", None) == bot_id


async def _registrar_toma_control(app, message, autor_id=None,
                                  motivo="toma_de_control_humana", ack_texto=None):
    """Un humano asume el ticket: se detiene la automatización y se audita."""
    if app.get("state") in ("BLOQUEADO", "HUMAN_REVIEW", "ARCHIVADO"):
        return False
    mensaje_id = getattr(message, "id", None)
    try:
        ai_applications_db.actualizar_aplicacion(
            app["id"], state="HUMAN_REVIEW", verdict="HUMAN_REVIEW",
            blocked_at=datetime.now(timezone.utc),
            blocked_by=str(autor_id) if autor_id else None,
            blocked_reason=motivo,
        )
        ai_applications_db.registrar_accion(
            app["id"], "LOG_RESULT", "TOMA_CONTROL",
            f"{app['id']}:LOG_RESULT:takeover:{mensaje_id}:{motivo}",
            status="EJECUTADO",
            payload=f"autor={autor_id} mensaje={mensaje_id} motivo={motivo}",
        )
        await notifications.enviar_mensaje_ticket(
            app["id"], getattr(message, "channel", None), _config,
            ack_texto or messages.compose_takeover_ack(), "ESCALATION",
            referencia=f"takeover:{mensaje_id}:{motivo}", reply_to=mensaje_id,
            bot=_bot,
        )
        await notifications.notificar_logs(
            _bot, _config, app["id"],
            notifications.embed_decision(
                app["id"],
                {
                    "verdict": "HUMAN_REVIEW",
                    "reasons": [f"Intervención humana ({motivo}) por <@{autor_id}>"],
                },
                app.get("channel_id"),
            ),
        )
        logger.info(
            "[AI] toma_control_humana app=%s autor=%s mensaje=%s",
            app["id"], autor_id, mensaje_id,
        )
        return True
    except Exception as e:
        _state["errors"] += 1
        logger.warning("[AI] error_registrando_toma_control app=%s error=%s", app["id"], e)
        return False


async def reanudar_ticket(app, autor_id, message, canal=None, confirmado=True,
                          mensaje_id=None):
    """Reactiva la IA de un ticket. Solo lo llama un administrador real."""
    if not confirmado or app is None:
        return False
    if app.get("state") not in ("BLOQUEADO", "HUMAN_REVIEW", "PAUSADO", "ARCHIVADO"):
        return False
    mensaje_id = (
        mensaje_id
        if mensaje_id is not None
        else (getattr(message, "id", None) if message is not None else None)
    )
    try:
        cambios = dict(
            state="OBSERVANDO", verdict=None,
            blocked_at=None, blocked_reason=None,
            blocked_by=str(autor_id) if autor_id else None,
        )
        if app.get("state") == "ARCHIVADO":
            # Deshace el archivado: sin purge_after la fila no se purga.
            # Reabrir un ciclo cerrado invalida su etapa: una aprobación
            # anterior no sobrevive a un rechazo y posterior reanudación.
            cambios.update(archived_at=None, purge_after=None, stage=None)
        ai_applications_db.actualizar_aplicacion(app["id"], **cambios)
        for inc in ai_applications_db.listar_incidentes(
            app["id"], solo_abiertos=True
        ):
            ai_applications_db.actualizar_incidente(
                inc["id"], "RESUELTO", str(autor_id) if autor_id else None
            )
        ai_applications_db.registrar_accion(
            app["id"], "LOG_RESULT", "REANUDAR",
            f"{app['id']}:LOG_RESULT:reanudar:{mensaje_id or autor_id}",
            status="EJECUTADO",
            payload=f"administrador={autor_id}",
        )
        destino = canal or (getattr(message, "channel", None) if message else None)
        if destino is not None:
            await notifications.enviar_mensaje_ticket(
                app["id"], destino, _config,
                messages.compose_resume_ack(), "ESCALATION",
                referencia=f"reanudar:{mensaje_id or autor_id}",
                reply_to=mensaje_id, bot=_bot,
            )
        await notifications.notificar_logs(
            _bot, _config, app["id"],
            notifications.embed_decision(
                app["id"],
                {
                    "verdict": "OBSERVANDO",
                    "reasons": [f"Ticket reanudado por administrador <@{autor_id}>"],
                },
                app.get("channel_id"),
            ),
        )
        logger.info("[AI] ticket_reanudado app=%s admin=%s", app["id"], autor_id)
        return True
    except Exception as e:
        _state["errors"] += 1
        logger.warning("[AI] error_reanudando app=%s error=%s", app["id"], e)
        return False


def _motivo_derivacion(app):
    """Motivo real de la derivación (decisión + incidentes), sin inventarlo."""
    motivos = []
    try:
        decision = ai_applications_db.ultima_decision(app["id"])
    except Exception as e:
        decision = None
        logger.debug("[AI] sin_ultima_decision app=%s error=%s", app.get("id"), e)
    razones = (decision or {}).get("reasons") or []
    if isinstance(razones, str):
        try:
            razones = json.loads(razones)
        except ValueError:
            razones = [razones]
    motivos.extend(str(r) for r in razones if r)
    try:
        incidentes = ai_applications_db.listar_incidentes(
            app["id"], solo_abiertos=True
        )
    except Exception:
        incidentes = []
    for inc in incidentes or []:
        kind = inc.get("kind")
        if kind:
            motivos.append(f"incidente de seguridad: {kind}")
    return "; ".join(dict.fromkeys(motivos))


def _historial_chat(app, guild=None, limite=40):
    """Memoria conversacional acotada: últimos mensajes y respuestas del bot."""
    try:
        eventos = ai_applications_db.obtener_eventos(app["id"], limite=limite)
    except Exception:
        eventos = []
    mensajes = []
    for e in eventos:
        autor_id = e.get("author_id")
        nombre = None
        if guild is not None and autor_id:
            try:
                miembro = guild.get_member(int(autor_id))
            except Exception:
                miembro = None
            if miembro is not None:
                nombre = getattr(miembro, "display_name", None)
        if not nombre:
            nombre = ("postulante" if str(autor_id) == str(app.get("user_id"))
                      else "usuario")
        mensajes.append({
            "autor": nombre,
            "texto": (e.get("content") or "")[:500],
        })
    respuestas = []
    try:
        acciones = ai_applications_db.listar_acciones(app["id"])
    except Exception:
        acciones = []
    for accion in acciones:
        if accion.get("action_type") != "SEND_TICKET_MESSAGE":
            continue
        texto = str(accion.get("payload") or "").strip()
        if texto:
            respuestas.append({"texto": texto[:500]})
    return {
        "mensajes": mensajes,
        "ultimas_respuestas_de_polologs": respuestas[-15:],
    }


def _contexto_ticket(app, guild=None):
    """Contexto operativo del ticket para staff, sin datos internos."""
    estado = app.get("state") or "OBSERVANDO"
    contexto = {
        "estado": estado,
        "veredicto": app.get("verdict") or "sin definir",
        "campos": {},
        "preguntas": [],
        "historial": _historial_chat(app, guild),
        "motivo_derivacion": (
            _motivo_derivacion(app)
            if estado in ("HUMAN_REVIEW", "PAUSADO", "BLOQUEADO")
            else ""
        ),
    }
    try:
        campos = ai_applications_db.obtener_campos(app["id"])
        preguntas = ai_applications_db.obtener_preguntas(app["id"])
    except Exception as e:
        logger.debug("[AI] no_se_pudo_leer_contexto app=%s error=%s", app["id"], e)
        contexto["resumen"] = "No pude leer los datos del ticket en este momento."
        return contexto
    contexto["campos"] = {
        clave: (fila or {}).get("normalized_value")
        for clave, fila in (campos or {}).items()
    }
    contexto["preguntas"] = [
        p.get("question_text") for p in (preguntas or [])
        if not p.get("answered_at")
    ]
    return contexto


def _conversacion_reciente(app, limite=10):
    """Últimos mensajes del ticket para resolver referencias ("quitalo")."""
    try:
        eventos = ai_applications_db.obtener_eventos(app["id"], limite=limite)
    except Exception as e:
        logger.debug(
            "[AI] sin_conversacion_reciente app=%s error=%s", app.get("id"), e
        )
        return []
    bot_id = str(getattr(getattr(_bot, "user", None), "id", ""))
    salida = []
    for evento in eventos[-limite:]:
        contenido = (evento.get("content") or "").strip()
        if not contenido:
            continue
        autor = str(evento.get("author_id") or "")
        if autor == bot_id:
            quien = "PoloLogs"
        elif autor == str(app.get("user_id")):
            quien = "Postulante"
        else:
            quien = "Otro"
        salida.append({"autor": quien, "texto": contenido[:300]})
    return salida


def _invalidar_etapa_escrita(app, motivo):
    """Una acción posterior invalida la aprobación previa.

    `stage` es el estado vigente, no un historial: si el ticket se reabre o el
    usuario entra en blacklist, dejar `ESCRITO_APROBADO` haría que el bot
    afirme algo que ya no rige. El historial queda en los logs y acciones.
    """
    if app.get("stage") != "ESCRITO_APROBADO":
        return False
    try:
        ai_applications_db.actualizar_aplicacion(app["id"], stage=None)
    except Exception as e:
        logger.warning(
            "[AI] no_se_pudo_invalidar_etapa app=%s motivo=%s error=%s",
            app.get("id"), motivo, e,
        )
        return False
    app["stage"] = None
    logger.info(
        "[AI] etapa_escrita_invalidada app=%s motivo=%s", app.get("id"), motivo
    )
    return True


async def _informar_ya_aprobada(app, message):
    """La etapa ya estaba aprobada: se informa sin repetir rol ni mensaje."""
    texto = (
        "La etapa escrita ya estaba aprobada; no hace falta repetir el rol "
        "ni el mensaje de resultado."
    )
    ok, _ = messages.validar_mensaje(
        texto, "RESULT_APPROVED", _config, aprobacion_validada=True
    )
    if not ok:
        return None
    try:
        return await notifications.enviar_mensaje_ticket(
            app["id"], getattr(message, "channel", None), _config, texto,
            "RESULT_APPROVED", True,
            referencia=f"ya-aprobada:{getattr(message, 'id', 0)}",
            reply_to=getattr(message, "id", None), bot=_bot,
        )
    except Exception as e:
        logger.warning("[AI] aviso_ya_aprobada_error app=%s error=%s",
                       app.get("id"), e)
        return None


def _puede_reabrir(author):
    """Admin o rol de entrevistador: el staff puede reabrir un ticket."""
    if authors.es_administrador_real(author):
        return True
    rol_id = int(_config.get("interviewer_role_id", 1307612928211554386))
    return any(
        getattr(rol, "id", None) == rol_id
        for rol in (getattr(author, "roles", None) or [])
    )


def _reabrir_para_aprobar(app, autor_id):
    """Devuelve un ticket cerrado/pausado a OBSERVANDO para aprobarlo."""
    estado_previo = app.get("state")
    cambios = dict(
        state="OBSERVANDO", verdict=None,
        blocked_at=None, blocked_reason=None,
        blocked_by=str(autor_id) if autor_id else None,
    )
    if estado_previo == "ARCHIVADO":
        cambios.update(archived_at=None, purge_after=None, stage=None)
    ai_applications_db.actualizar_aplicacion(app["id"], **cambios)
    app.update(cambios)
    logger.info(
        "[AI] ticket_reabierto_para_aprobar app=%s estado_previo=%s autor=%s",
        app.get("id"), estado_previo, autor_id,
    )


async def _aprobar_por_staff(app, message):
    """Un entrevistador ordenó aprobar la etapa escrita: se ejecuta ya.

    Solo se actúa en modo live con acciones habilitadas y fuera de estados
    de seguridad. Es una orden humana verificada por permisos de Discord,
    no una decisión del modelo.
    """
    estado = app.get("state")
    if estado in ("BLOQUEADO", "ARCHIVADO", "PAUSADO"):
        try:
            _reabrir_para_aprobar(
                app, getattr(getattr(message, "author", None), "id", None)
            )
        except Exception as e:
            logger.warning(
                "[AI] reabrir_para_aprobar_error app=%s error=%s",
                app.get("id"), e,
            )
            return await _no_pude(
                app, message,
                "⚠️ No pude reabrir el ticket; revisá los logs.",
                "reabrir_fallido",
            )
    # La blacklist vigente manda sobre cualquier aprobación previa: no se
    # aprueba (ni se informa "ya aprobada") a alguien registrado.
    campos = ai_applications_db.obtener_campos(app["id"])
    encontrado, _ = pipeline._verificar_blacklist(app, campos)
    if encontrado:
        await _confirmar_staff(
            app, message,
            "⚠️ No aprobé: el usuario figura en blacklist.",
            "aprobar_blacklist",
        )
        logger.info(
            "[AI] aprobacion_omitida_blacklist app=%s", app.get("id")
        )
        return {"status": "BLACKLIST"}
    if app.get("stage") == "ESCRITO_APROBADO":
        await _informar_ya_aprobada(app, message)
        return {"status": "YA_APROBADA"}
    if not _config.get("actions_enabled", False) or \
            str(_config.get("mode", "live")).lower() != "live":
        return None
    channel = getattr(message, "channel", None)
    if channel is None:
        return None
    res = {
        "verdict": "APPROVED",
        "reasons": ["Aprobación de la etapa escrita solicitada por el entrevistador"],
        "rule_results": [], "missing": [], "questions": [],
        "security_flags": {}, "issues": [],
    }
    try:
        salida = await pipeline._aprobar_escrito(
            app["id"], app, res, _config, _bot, channel, "staff",
            getattr(message, "id", None),
        )
    except Exception as e:
        _state["errors"] += 1
        logger.warning(
            "[AI] aprobacion_staff_error app=%s error=%s", app.get("id"), e
        )
        return None
    if salida.get("verdict") == "APPROVED":
        try:
            ai_applications_db.actualizar_aplicacion(
                app["id"], state="OBSERVANDO", verdict="APPROVED"
            )
        except Exception:
            pass
        logger.info(
            "[AI] aprobacion_staff app=%s autor=%s",
            app["id"], getattr(getattr(message, "author", None), "id", None),
        )
    return salida


def _motivo_orden(contenido):
    m = re.search(r"(?:motivo|por)\s*:?\s*(.+)$", contenido or "", re.IGNORECASE)
    return m.group(1).strip()[:200] if m else ""


async def _blacklist_por_staff(app, message, contenido):
    """El entrevistador ordenó blacklistear: se aplica con los datos del ticket.

    Los datos IC salen de lo ya capturado en la conversación (campos en DB y
    los parsers existentes de blacklist), no de lo que invente el modelo.
    """
    if not _config.get("actions_enabled", False) or \
            str(_config.get("mode", "live")).lower() != "live":
        return None
    uid = str(app.get("user_id") or "")
    guild = getattr(getattr(message, "channel", None), "guild", None)
    staff = getattr(message, "author", None)
    if not uid or guild is None or staff is None:
        logger.info(
            "[AI] blacklist_staff_omitida app=%s motivo=datos_faltantes uid=%s",
            app.get("id"), bool(uid),
        )
        return None
    # Sin miembro cacheado igual se registra en DB y se loguea; el rol se omite.
    member = guild.get_member(int(uid))
    try:
        from cogs import blacklist_cog
    except Exception:
        return None

    nombre_ic = "Desconocido"
    numero_ic = iban_ic = steam_url = None
    try:
        campos = ai_applications_db.obtener_campos(app["id"])
        nombre_ic = str(
            (campos.get("nombre_ic") or {}).get("normalized_value") or nombre_ic
        )
    except Exception:
        pass
    try:
        eventos = ai_applications_db.obtener_eventos(app["id"], limite=200)
        datos = blacklist_cog._extraer_datos_ic([
            SimpleNamespace(content=e.get("content") or "", embeds=[])
            for e in eventos
        ])
        if nombre_ic == "Desconocido" and datos.get("nombre_ic"):
            nombre_ic = datos["nombre_ic"]
        numero_ic = datos.get("numero_ic")
        iban_ic = datos.get("iban_ic")
        steam_url = datos.get("steam_url")
    except Exception as e:
        logger.debug("[AI] datos_ic_no_extraidos app=%s error=%s", app.get("id"), e)

    try:
        resultado = await blacklist_cog.aplicar_blacklist(
            _bot, guild, staff, uid, member,
            _motivo_orden(contenido) or "Orden del entrevistador",
            nombre_ic,
            ticket_origen_id=str(getattr(message.channel, "id", "")) or None,
            numero_ic=numero_ic, iban_ic=iban_ic, steam_url=steam_url,
        )
    except Exception as e:
        _state["errors"] += 1
        logger.warning("[AI] blacklist_staff_error app=%s error=%s", app.get("id"), e)
        return None
    logger.info(
        "[AI] blacklist_staff app=%s autor=%s creado=%s",
        app["id"], getattr(staff, "id", None), resultado.get("creado"),
    )
    _invalidar_etapa_escrita(app, "blacklist")
    await _confirmar_staff(
        app, message,
        "✅ Hecho: el registro quedó aplicado." if resultado.get("creado")
        else "ℹ️ Ese usuario ya figuraba registrado.",
        "blacklist",
    )
    return {"verdict": app.get("verdict"), "blacklist": resultado}


async def _desblacklistear_por_staff(app, message, contenido):
    """El entrevistador ordenó sacar al usuario de la blacklist."""
    if not _config.get("actions_enabled", False) or \
            str(_config.get("mode", "live")).lower() != "live":
        return None
    uid = str(app.get("user_id") or "")
    guild = getattr(getattr(message, "channel", None), "guild", None)
    staff = getattr(message, "author", None)
    if not uid or guild is None or staff is None:
        return None
    member = guild.get_member(int(uid))
    try:
        from cogs import blacklist_cog
    except Exception:
        return None
    try:
        resultado = await blacklist_cog.quitar_blacklist(
            _bot, guild, staff, uid, member
        )
    except Exception as e:
        _state["errors"] += 1
        logger.warning("[AI] unblacklist_staff_error app=%s error=%s",
                       app.get("id"), e)
        return None
    retirado = resultado.get("eliminado") or resultado.get("tenia_rol")
    await _confirmar_staff(
        app, message,
        "✅ Hecho: el registro quedó retirado." if retirado
        else "ℹ️ Ese usuario no estaba en la blacklist.",
        "unblacklist",
    )
    logger.info("[AI] unblacklist_staff app=%s autor=%s retirado=%s",
                app["id"], getattr(staff, "id", None), retirado)
    return {
        "verdict": app.get("verdict"),
        "unblacklist": {
            k: resultado.get(k) for k in ("eliminado", "tenia_rol", "rol_ok")
        },
    }


async def _rechazar_por_staff(app, message):
    """El entrevistador ordenó rechazar: se avisa y se archiva la postulación."""
    if not _config.get("actions_enabled", False) or \
            str(_config.get("mode", "live")).lower() != "live":
        return None
    if app.get("state") == "ARCHIVADO":
        await _confirmar_staff(
            app, message,
            "ℹ️ La postulación ya estaba cerrada; no hice cambios.",
            "rechazo_ya_cerrada",
        )
        return {"status": "YA_CERRADA"}
    if app.get("state") == "BLOQUEADO":
        return None
    channel = getattr(message, "channel", None)
    if channel is None:
        return None
    mensaje_id = getattr(message, "id", None)
    try:
        await notifications.enviar_mensaje_ticket(
            app["id"], channel, _config, messages.compose_rejection(), "ANSWER",
            referencia=f"rechazo:{mensaje_id}", reply_to=mensaje_id, bot=_bot,
        )
        salida = await lifecycle.al_rechazar_por_staff(
            app["id"], _config, bot=_bot,
            handled_by=getattr(getattr(message, "author", None), "id", None),
        )
    except Exception as e:
        _state["errors"] += 1
        logger.warning("[AI] rechazo_staff_error app=%s error=%s", app.get("id"), e)
        return None
    logger.info("[AI] rechazo_staff app=%s salida=%s", app["id"], salida)
    await _confirmar_staff(
        app, message, "✅ Hecho: la postulación quedó cerrada.", "rechazo"
    )
    return {"verdict": "RECHAZADO_STAFF", "lifecycle": salida}


_ACCIONES_STAFF = {"aprobar", "rechazar", "blacklist", "unblacklist"}

# Confirmaciones pendientes por canal: mientras espera la palabra exacta, la
# IA no responde a ningún otro mensaje del mismo staff.
_confirmaciones_pendientes = {}
_CONFIRMAR = {
    "blacklist": re.compile(r"\bblacklist\b|\bblackliste[aá]\b", re.IGNORECASE),
    "rechazar": re.compile(
        r"\brechaz[aá]|\brechazar\b|\bdeneg[aá]", re.IGNORECASE
    ),
}
_CANCELAR = re.compile(
    r"\bcancel(?:a|á|ar|o)\b|\bdejalo\b|\bolvidalo\b|\bno\b", re.IGNORECASE
)
_CONFIRMACION_TTL = 600
_CONTINUAR = object()


async def _resolver_pendiente(app, message, staff, contenido):
    canal_id = getattr(getattr(message, "channel", None), "id", 0)
    pendiente = _confirmaciones_pendientes.get(canal_id)
    if not pendiente:
        return _CONTINUAR
    autor_id = str(getattr(getattr(message, "author", None), "id", ""))
    if not staff or autor_id != pendiente.get("staff_id"):
        return _CONTINUAR
    if time.time() > pendiente.get("expira", 0):
        _confirmaciones_pendientes.pop(canal_id, None)
        return _CONTINUAR
    if pendiente.get("accion") == "blacklist" and \
            authors.es_orden_de_desblacklist(contenido):
        _confirmaciones_pendientes.pop(canal_id, None)
        salida = await _desblacklistear_por_staff(app, message, contenido)
        if salida is None:
            await _confirmar_staff(
                app, message,
                "⚠️ No pude ejecutar la acción; revisá los logs.",
                "accion_fallida",
            )
        return salida
    patron = _CONFIRMAR.get(pendiente.get("accion"))
    if patron and patron.search(contenido or ""):
        _confirmaciones_pendientes.pop(canal_id, None)
        if pendiente["accion"] == "blacklist":
            salida = await _blacklist_por_staff(app, message, contenido)
        else:
            salida = await _rechazar_por_staff(app, message)
        if salida is None:
            await _confirmar_staff(
                app, message,
                "⚠️ No pude ejecutar la acción; revisá los logs.",
                "accion_fallida",
            )
        return salida
    if _CANCELAR.search(contenido or ""):
        _confirmaciones_pendientes.pop(canal_id, None)
        await _confirmar_staff(app, message, "Cancelado.", "cancelado")
        return None
    # Esperando la palabra exacta: no responde a nada más.
    return None


_RENOMBRAR_CANAL = re.compile(
    r"(?:renombr\w*|cambi\w*\s+(?:el\s+)?(?:nombre|ticket|canal)|"
    r"pon\w*\s+(?:el\s+)?(?:nombre|ticket|canal)|"
    r"que\s+(?:el\s+canal\s+)?se\s+llame)"
    r"[^\n,.;]{0,25}?\b(?:a|como|en)\b[\s,;:]*[`\"']?"
    r"([\w-]+(?:[ \t]+[\w-]+){0,5})",
    re.IGNORECASE,
)

# El nombre termina donde arranca otra orden: «cerrado-abandono y rechaza…».
_CORTE_NOMBRE = re.compile(r"[ \t]+(?:y|e|and)[ \t]+", re.IGNORECASE)


def _nombre_canal_ordenado(contenido):
    """Nombre pedido en un mensaje de staff, sin depender del modelo."""
    match = _RENOMBRAR_CANAL.search(contenido or "")
    if not match:
        return None
    nombre = _CORTE_NOMBRE.split(match.group(1).strip(), maxsplit=1)[0].strip()
    if nombre.lower() in {"la", "el", "los", "las", "un", "una", "eso", "esto"}:
        return None
    return nombre


def _limpiar_nombre_canal(nombre):
    """Nombre válido para Discord: minúsculas, sin espacios ni símbolos."""
    nombre = re.sub(r"\s+", "-", str(nombre or "").strip().lower())
    nombre = re.sub(r"[^a-z0-9_-]", "", nombre)
    return nombre[:100].strip("-")


async def _renombrar_por_staff(app, message, nombre):
    """Renombra el canal por orden de staff, validando permisos."""
    if not _config.get("actions_enabled", False) or \
            str(_config.get("mode", "live")).lower() != "live":
        return None
    canal = getattr(message, "channel", None)
    if canal is None or not callable(getattr(canal, "edit", None)):
        return None
    limpio = _limpiar_nombre_canal(nombre)
    if not limpio:
        return None
    if getattr(canal, "name", None) == limpio:
        await _confirmar_staff(
            app, message, f"ℹ️ El canal ya se llama `{limpio}`.", "renombrar"
        )
        return {"status": "SIN_CAMBIO", "nombre": limpio}
    try:
        await canal.edit(name=limpio, reason="Orden de staff")
    except Exception as e:
        logger.warning(
            "[AI] renombrar_staff_error app=%s error=%s", app.get("id"), e
        )
        return None
    await _confirmar_staff(
        app, message, f"✅ Hecho: canal renombrado a `{limpio}`.", "renombrar"
    )
    logger.info(
        "[AI] renombrar_staff app=%s nombre=%s autor=%s",
        app.get("id"), limpio,
        getattr(getattr(message, "author", None), "id", None),
    )
    return {"status": "EJECUTADO", "nombre": limpio}


def _propuesta_accion(data, contenido):
    """Orden que propuso el modelo, con cita literal y sin preguntas."""
    if not isinstance(data, dict):
        return None
    item = data.get("staff_action")
    if not isinstance(item, dict):
        return None
    nombre = str(item.get("name") or "ninguna")
    nombre_canal = str(item.get("nombre_canal") or "").strip() or None
    if nombre not in _ACCIONES_STAFF and not (nombre == "ninguna" and nombre_canal):
        return None
    if "?" in (contenido or "") or authors.hay_negacion(contenido):
        return None
    cita = str(item.get("cita") or "")
    if not cita or not pipeline._coincide(cita, contenido):
        return None
    return nombre, item.get("motivo"), nombre_canal


async def _no_pude(app, message, texto, clave):
    """Una orden no se ejecutó: se dice, nunca se finge que sí."""
    await _confirmar_staff(app, message, texto, clave)
    return {"status": "NO_EJECUTADO", "motivo": clave}


async def _confirmar_staff(app, message, texto, clave):
    """Acuse visible de una acción ordenada por staff (sin datos internos)."""
    try:
        return await notifications.enviar_mensaje_ticket(
            app["id"], getattr(message, "channel", None), _config, texto,
            "ANSWER", referencia=f"confirmacion:{clave}:{getattr(message, 'id', 0)}",
            reply_to=getattr(message, "id", None), bot=_bot,
        )
    except Exception as e:
        logger.warning(
            "[AI] confirmacion_staff_error app=%s clave=%s error=%s",
            app.get("id"), clave, e,
        )
        if "mensaje_invalido" not in str(e):
            return None
        # Nunca dejar al staff sin respuesta: si el texto fue rechazado por el
        # validador, se manda un aviso mínimo que sí pasa.
        try:
            return await notifications.enviar_mensaje_ticket(
                app["id"], getattr(message, "channel", None), _config,
                "⚠️ No pude ejecutar la acción; revisá los logs.",
                "ANSWER",
                referencia=f"confirmacion_generica:{clave}:{getattr(message, 'id', 0)}",
                reply_to=getattr(message, "id", None), bot=_bot,
            )
        except Exception as e2:
            logger.warning(
                "[AI] confirmacion_generica_error app=%s clave=%s error=%s",
                app.get("id"), clave, e2,
            )
            return None


async def _pedir_confirmacion_staff(app, message, nombre):
    """Para acciones irreversibles: el staff confirma con palabras explícitas."""
    orden = "rechaza la postulación" if nombre == "rechazar" else "blacklist"
    que = ("rechazar la postulación" if nombre == "rechazar"
           else "aplicar la blacklist")
    texto = (
        f"Entendí que querés {que}. Para confirmarlo, escribí explícitamente: "
        f"\"{orden}\"."
    )
    ok, _ = messages.validar_mensaje(texto, "ANSWER", _config)
    if not ok:
        return None
    try:
        enviado = await notifications.enviar_mensaje_ticket(
            app["id"], getattr(message, "channel", None), _config, texto,
            "ANSWER", referencia=f"confirmar:{nombre}:{getattr(message, 'id', 0)}",
            reply_to=getattr(message, "id", None), bot=_bot,
        )
    except Exception as e:
        logger.warning("[AI] confirmacion_staff_error app=%s error=%s", app.get("id"), e)
        return None
    _confirmaciones_pendientes[getattr(message.channel, "id", 0)] = {
        "accion": nombre,
        "staff_id": str(getattr(getattr(message, "author", None), "id", "")),
        "expira": time.time() + _CONFIRMACION_TTL,
    }
    return enviado


async def _con_typing(canal, coro_factory):
    """Muestra "está escribiendo" mientras corre la llamada al modelo."""
    typing = getattr(canal, "typing", None) if canal is not None else None
    if not callable(typing):
        return await coro_factory()
    contexto = typing()
    if not callable(getattr(contexto, "__aenter__", None)):
        return await coro_factory()
    try:
        await contexto.__aenter__()
    except (AttributeError, TypeError):
        return await coro_factory()
    try:
        return await coro_factory()
    finally:
        await contexto.__aexit__(None, None, None)


async def _responder_mencion(app, message):
    """Respuesta puntual a un tercero que mencionó al bot. No toca el estado."""
    contenido = (getattr(message, "content", "") or "").strip()
    estado = app.get("state")
    if not contenido or estado == "BLOQUEADO":
        return None
    autor = getattr(message, "author", None)
    staff = authors.es_staff(autor) if autor is not None else False
    if estado == "ARCHIVADO" and not staff:
        return None
    pendiente = await _resolver_pendiente(app, message, staff, contenido)
    if pendiente is not _CONTINUAR:
        return pendiente
    renombrado = None
    if staff:
        nuevo_nombre = _nombre_canal_ordenado(contenido)
        if nuevo_nombre:
            renombrado = await _renombrar_por_staff(app, message, nuevo_nombre)
            if renombrado is None:
                return await _no_pude(
                    app, message,
                    "⚠️ No pude renombrar el canal; revisá los logs.",
                    "renombrar_fallido",
                )
    if staff and authors.es_orden_de_desblacklist(contenido):
        salida = await _desblacklistear_por_staff(app, message, contenido)
        if salida is not None:
            return salida
        return await _no_pude(app, message,
                              "⚠️ No pude retirar la blacklist; revisá los logs.",
                              "unblacklist_fallido")
    elif staff and authors.es_orden_de_blacklist(contenido):
        salida = await _blacklist_por_staff(app, message, contenido)
        if salida is not None:
            return salida
        return await _no_pude(app, message,
                              "⚠️ No pude aplicar la blacklist; revisá los logs.",
                              "blacklist_fallido")
    elif staff and authors.es_orden_de_rechazo(contenido):
        salida = await _rechazar_por_staff(app, message)
        if salida is not None:
            return salida
        return await _no_pude(app, message,
                              "⚠️ No pude rechazar la postulación; revisá el estado o los logs.",
                              "rechazo_fallido")
    elif staff and authors.es_orden_de_aprobacion(contenido):
        salida = await _aprobar_por_staff(app, message)
        if salida is not None:
            return salida
        return await _no_pude(app, message,
                              "⚠️ No pude ejecutar la orden; revisá el estado del ticket o los logs.",
                              "aprobar_fallido")
    if renombrado is not None:
        return renombrado
    if estado in ("HUMAN_REVIEW", "PAUSADO") and not staff:
        # Derivado: el postulante y los terceros quedan en pausa hasta que un
        # encargado reanude. El staff sigue recibiendo respuestas.
        logger.info(
            "[AI] mencion_ignorada_por_pausa app=%s autor=%s estado=%s",
            app.get("id"), getattr(autor, "id", None), estado,
        )
        return None
    nombre = (
        getattr(autor, "display_name", None) or getattr(autor, "name", None)
        if autor is not None else None
    )
    contexto = _contexto_ticket(
        app, guild=getattr(getattr(message, "channel", None), "guild", None)
    )
    contexto_chat = dict(contexto)
    contexto_chat["preguntas_pendientes_del_postulante"] = contexto_chat.pop(
        "preguntas", []
    )
    texto = None
    pedir_plantilla = conversation.es_solicitud_plantilla(contenido)
    motivo = contexto.get("motivo_derivacion")
    es_postulante = (
        autor is not None
        and str(getattr(autor, "id", "") or "")
        == str(app.get("user_id") or "")
        and bool(app.get("user_id"))
    )
    if pedir_plantilla:
        # La plantilla no necesita proveedor: sale directo, con instrucción.
        texto = conversation.PLANTILLA_CON_INSTRUCCION
    elif staff and motivo and conversation.es_pregunta_motivo(contenido):
        # "¿Por qué derivó?" se responde con el motivo real registrado,
        # nunca con las preguntas pendientes del postulante.
        texto = conversation.fallback_reply(
            contenido, _config,
            interlocutor={"nombre": nombre, "categoria": "STAFF"},
            contexto=contexto,
        )
    elif conversation.es_pregunta_faltante(contenido) and (staff or es_postulante):
        # "¿Qué le falta?": sale del snapshot de campos, sin modelo. Al staff
        # se le responde en tercera persona (los datos son del postulante).
        texto = conversation.respuesta_faltantes(
            contexto, es_staff=staff, nombre=nombre
        )
    elif _config.get("analysis_enabled", False) and provider.disponible(_config):
        payload_chat = {
            "interlocutor": {
                "nombre": nombre,
                "es_staff": staff,
                "es_postulante": False,
                "categoria": "STAFF" if staff else "TERCERO",
            },
            "contexto": contexto_chat,
            "conversacion_reciente": _conversacion_reciente(app),
            "mensaje": contenido[:1500],
        }
        respuesta = await _con_typing(
            getattr(message, "channel", None),
            lambda: provider.chat(
                payload_chat, _config, conversation.SYSTEM_CHAT_PROMPT
            ),
        )
        if respuesta.get("ok"):
            propuesta = (
                _propuesta_accion(respuesta.get("data"), contenido)
                if staff else None
            )
            if propuesta:
                nombre_accion, _, nombre_canal = propuesta
                renombrado = None
                if nombre_canal:
                    renombrado = await _renombrar_por_staff(
                        app, message, nombre_canal
                    )
                    if renombrado is None:
                        return await _no_pude(
                            app, message,
                            "⚠️ No pude renombrar el canal; revisá los logs.",
                            "renombrar_fallido",
                        )
                if nombre_accion == "aprobar":
                    salida = await _aprobar_por_staff(app, message)
                    if salida is not None:
                        return salida
                    return await _no_pude(
                        app, message,
                        "⚠️ No pude aprobar la etapa escrita; revisá el estado o los logs.",
                        "aprobar_fallido",
                    )
                if nombre_accion == "unblacklist":
                    salida = await _desblacklistear_por_staff(
                        app, message, contenido
                    )
                    if salida is not None:
                        return salida
                    return await _no_pude(
                        app, message,
                        "⚠️ No pude retirar la blacklist; revisá los logs.",
                        "unblacklist_fallido",
                    )
                if nombre_accion == "ninguna":
                    return renombrado
                # Rechazo y blacklist son irreversibles: el staff confirma
                # con palabras explícitas antes de ejecutar.
                confirmacion = await _pedir_confirmacion_staff(
                    app, message, nombre_accion
                )
                if confirmacion is not None:
                    logger.info(
                        "[AI] accion_staff_propuesta app=%s accion=%s",
                        app.get("id"), nombre_accion,
                    )
                    return {"status": "CONFIRMACION_PEDIDA",
                            "accion": nombre_accion,
                            "mensaje": confirmacion}
                return await _no_pude(
                    app, message,
                    "⚠️ No pude pedir confirmación; revisá los logs.",
                    "confirmacion_fallida",
                )
            candidato = respuesta["reply"]
            ok, razon = messages.validar_mensaje(candidato, "ANSWER", _config)
            if ok:
                texto = candidato
            else:
                logger.warning("[AI] chat_rechazado razon=%s", razon)
    if not texto:
        texto = conversation.fallback_reply(
            contenido, _config,
            interlocutor={
                "nombre": nombre,
                "categoria": "STAFF" if staff else "TERCERO",
            },
            contexto=contexto,
        ) or messages.compose_answer(contenido, _config)

    try:
        resultado = await notifications.enviar_mensaje_ticket(
            app["id"], getattr(message, "channel", None), _config,
            texto, "ANSWER",
            aprobacion_validada=app.get("stage") == "ESCRITO_APROBADO",
            referencia=f"mencion:{getattr(message, 'id', 0)}",
            reply_to=getattr(message, "id", None), bot=_bot,
        )
        logger.info(
            "[AI] respuesta_mencion_puntual app=%s message=%s status=%s",
            app["id"], getattr(message, "id", None), resultado.get("status"),
        )
        return resultado
    except Exception as e:
        logger.warning("[AI] respuesta_mencion_error app=%s error=%s", app["id"], e)
        return None


async def _tratar_autor(message, event_type, bot=None, es_staff=None):
    """Aplica la política de autor. Devuelve True si se registró el evento."""
    if not _active() or message is None:
        return False
    cliente = bot or _bot
    if _es_bot(message, cliente):
        return False

    app = _app_del_canal(message)
    respondiendo = await _es_respuesta_al_bot(message, cliente)
    clasificacion = authors.clasificar(
        message, cliente, app, _config, respondiendo_al_bot=respondiendo
    )

    contenido = getattr(message, "content", "") or ""
    autor = getattr(message, "author", None)
    if (
        app is not None
        and clasificacion["activacion_explicita"]
        and _puede_reabrir(autor)
        and authors.es_reanudacion(contenido)
    ):
        await reanudar_ticket(
            app, getattr(autor, "id", None), message,
            canal=getattr(message, "channel", None),
        )
        return False

    if (
        app is not None
        and clasificacion["puede_responder"]
        and authors.es_toma_de_control(contenido)
    ):
        await _registrar_toma_control(
            app, message, getattr(getattr(message, "author", None), "id", None),
            motivo="toma_de_control_humana",
        )
        return False

    if (
        app is not None
        and clasificacion["puede_responder"]
        and authors.es_solicitud_entrevistador(contenido)
    ):
        await _registrar_toma_control(
            app, message, getattr(getattr(message, "author", None), "id", None),
            motivo="solicitud_entrevistador",
            ack_texto=messages.compose_escalation(_config),
        )
        return False

    if not clasificacion["puede_observar"]:
        if clasificacion["puede_responder"] and app is not None:
            await _responder_mencion(app, message)
        return False
    # El dueño del ticket conserva su capacidad aunque tenga otros roles.
    if es_staff and not clasificacion["es_postulante"]:
        if not clasificacion["puede_responder"]:
            return False

    app_id = observe_channel(
        getattr(message, "channel", None), cliente,
        origen=event_type.lower(),
        user_id=getattr(getattr(message, "author", None), "id", None),
    )
    if app_id is None:
        return False
    await _register_event(
        app_id, message, event_type,
        author_is_staff=bool(es_staff and clasificacion["es_postulante"]),
        autor_categoria=clasificacion["categoria"],
    )
    return True


async def observe_message(message, bot=None, es_staff=None):
    """Mensaje nuevo dentro de un ticket (enganche del fallback existente)."""
    if es_staff is None:
        es_staff = _es_staff_safe(getattr(message, "author", None)) if message else False
    return await _tratar_autor(message, "CREATE", bot, es_staff)


async def on_message_edit(before, after):
    await _tratar_autor(after, "UPDATE", _bot)


async def on_message_delete(message):
    await _tratar_autor(message, "DELETE", _bot)


def _objeto_raw(valor):
    if isinstance(valor, dict):
        return SimpleNamespace(**valor)
    return valor


def _mensaje_raw(payload, channel):
    """Reconstruye el mínimo necesario para aplicar la política de autor."""
    if getattr(payload, "cached_message", None) is not None:
        return None  # Ya lo procesó el handler con caché.
    data = getattr(payload, "data", {}) or {}
    if not isinstance(data, dict):
        data = {}
    autor = getattr(payload, "member", None) or data.get("author")
    menciones = [_objeto_raw(m) for m in (data.get("mentions") or [])]
    edited_raw = data.get("edited_at")
    edited_at = None
    if edited_raw:
        try:
            edited_at = datetime.fromisoformat(str(edited_raw).replace("Z", "+00:00"))
        except ValueError:
            edited_at = None
    return SimpleNamespace(
        id=payload.message_id,
        channel=channel,
        content=data.get("content", "") or "",
        author=_objeto_raw(autor),
        mentions=menciones,
        created_at=None,
        edited_at=edited_at,
    )


async def on_raw_message_edit(payload):
    """Edición sin caché: se reconstruye el autor antes de registrar nada."""
    if not _active():
        return
    try:
        channel = _bot.get_channel(payload.channel_id)
    except Exception as e:
        logger.debug("[AI] raw_edit_sin_canal error=%s", e)
        return
    if channel is None:
        return

    # Sin fetch HTTP: el payload trae contenido y, si existe, autor/miembro.
    # Si no hay autor, `clasificar` lo ignora (fail closed) en vez de arriesgar
    # un GET que puede ser rate-limited.
    mensaje = _mensaje_raw(payload, channel)
    if mensaje is None:
        return
    await _tratar_autor(mensaje, "UPDATE", _bot)


async def on_raw_message_delete(payload):
    """Borrado sin caché: misma política de autor que el resto de eventos."""
    if not _active():
        return
    try:
        channel = _bot.get_channel(payload.channel_id)
    except Exception as e:
        logger.debug("[AI] raw_delete_sin_canal error=%s", e)
        return
    if channel is None:
        return
    mensaje = _mensaje_raw(payload, channel)
    if mensaje is None:
        return
    await _tratar_autor(mensaje, "DELETE", _bot)


def status():
    """Estado para /ai_estado."""
    resumen = {}
    if _initialized:
        try:
            resumen = ai_applications_db.estado_resumen()
        except Exception as e:
            _state["errors"] += 1
            logger.warning("[AI_F1] error_leyendo_contadores error=%s", e)
    return {
        "inicializado": bool(_initialized),
        "enabled": bool(_config.get("enabled", False)),
        "mode": _mode,
        "supervisor_channel_id": _config.get("supervisor_channel_id", 0),
        "supervisor_status": _supervisor_status,
        "debounce_seconds": _config.get("debounce_seconds", 3.0),
        "max_clarifications": _config.get("max_clarifications", 3),
        "tickets_observados": int(resumen.get("aplicaciones", 0) or 0),
        "eventos_registrados": int(resumen.get("eventos", 0) or 0),
        "eventos_pendientes": int(resumen.get("pendientes", 0) or 0),
        "ultimo_evento": resumen.get("ultimo_evento"),
        "aprobados_escrito": int(resumen.get("aprobados_escrito", 0) or 0),
        "errores": int(_state["errors"]),
        "init_error": _state["init_error"],
    }


def set_enabled(enabled, actualizado_por=""):
    """Activa/desactiva la observación de forma persistente."""
    global _config
    config = dict(_config or config_manager.DEFAULT_AI_APPLICATIONS_CONFIG)
    config["enabled"] = bool(enabled)
    config_manager.save_ai_applications_config(config, actualizado_por=str(actualizado_por))
    _config = config
    logger.info(
        "[AI_F1] observacion_cambiada enabled=%s por=%s",
        config["enabled"], actualizado_por,
    )
    return config["enabled"]
