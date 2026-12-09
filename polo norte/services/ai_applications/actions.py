"""Ejecutor de acciones con lista cerrada y modo simulado por defecto.

El modelo nunca nombra herramientas: el backend decide qué acciones preparar
y valida todos los objetivos contra la configuración. En `dry_run` o con
`actions_enabled=false` todo queda registrado como SIMULADO y no se toca
Discord.
"""

import asyncio
import hashlib
import logging
import os
import time

import discord

from database import ai_applications_db as db
from services.ai_applications import messages

logger = logging.getLogger("AIApplicationsActions")

_ultimo_envio = {}


async def _esperar_turno(channel_id, config):
    """Espacia las respuestas para no disparar rate limits de Discord."""
    delay = max(0.0, float(config.get("discord_reply_delay_seconds", 2.0)))
    ahora = time.monotonic()
    anterior = _ultimo_envio.get(channel_id, 0.0)
    espera = delay - (ahora - anterior)
    if espera > 0:
        await asyncio.sleep(espera)
    _ultimo_envio[channel_id] = time.monotonic()


async def _enviar_con_reintento(func, *args, **kwargs):
    """Reintenta una vez si Discord responde 429, sin bloquear el loop."""
    for intento in range(2):
        try:
            return await func(*args, **kwargs)
        except discord.HTTPException as e:
            if e.status == 429 and intento == 0:
                espera = float(getattr(e, "retry_after", 1.0) or 1.0)
                logger.warning("[AI] rate_limit_discord esperando=%s", espera)
                await asyncio.sleep(min(espera, 5.0))
                continue
            raise

ALLOWLIST = (
    "ASSIGN_ROLE", "RENAME_CHANNEL", "LOG_RESULT", "NOTIFY_STAFF",
    "SEND_TICKET_MESSAGE",
)


class AccionNoPermitida(Exception):
    pass


def _simulado(config):
    return str(config.get("mode", "dry_run")).lower() != "live" or not config.get(
        "actions_enabled", False
    )


def _canal_logs(config):
    """Los avisos operativos van al canal de logs, no al chat de entrevistadores."""
    try:
        canal = int(os.getenv("LOG_CHANNEL_ID", "0") or 0)
    except (TypeError, ValueError):
        canal = 0
    return str(canal or config.get("supervisor_channel_id", 0))


def preparar_aprobacion(application_id, config):
    """Plan de acciones para la aprobación de la etapa escrita.

    Un único aviso (LOG_RESULT) dirigido al canal de logs: NOTIFY_STAFF
    duplicaba el mismo embed en el mismo destino.
    """
    return [
        {
            "action_type": "ASSIGN_ROLE",
            "target_id": str(config.get("role_temporal_id", 1352785931131813930)),
        },
        {
            "action_type": "RENAME_CHANNEL",
            "target_id": str(config.get("approved_channel_name", "espera-entrevista")),
        },
        {"action_type": "LOG_RESULT", "target_id": _canal_logs(config)},
    ]


async def ejecutar(accion, application_id, config, bot=None,
                   member=None, channel=None, embed=None, motivo=None,
                   contenido=None, proposito=None, aprobacion_validada=False,
                   referencia=None, reply_to=None):
    """ Ejecuta o simula una acción. Devuelve un dict con `status`."""
    tipo = accion.get("action_type")
    if tipo not in ALLOWLIST:
        raise AccionNoPermitida(f"Acción no permitida: {tipo}")

    objetivo = str(accion.get("target_id") or "")
    contenido = accion.get("contenido", contenido)
    proposito = accion.get("proposito", proposito)
    aprobacion_validada = accion.get("validado", aprobacion_validada)
    referencia = accion.get("referencia", referencia)
    reply_to = accion.get("reply_to", reply_to)
    reply_id = getattr(reply_to, "id", None) or reply_to
    reply_id = str(reply_id) if reply_id is not None else None

    if tipo == "SEND_TICKET_MESSAGE":
        # Respeta pausas y bloqueos: el backend, no el modelo, decide.
        if not config.get("enabled", True):
            raise AccionNoPermitida("observacion_pausada")
        ok, razon = messages.validar_mensaje(
            contenido, proposito, config, aprobacion_validada
        )
        if not ok:
            raise AccionNoPermitida(f"mensaje_invalido:{razon}")
        hash_contenido = hashlib.sha256(contenido.encode("utf-8")).hexdigest()[:12]
        clave = (
            f"{application_id}:SEND_TICKET_MESSAGE:{objetivo}:"
            f"{proposito}:{hash_contenido}:{referencia or ''}:{reply_id or ''}"
        )
    else:
        clave = f"{application_id}:{tipo}:{objetivo}:{accion.get('step', '')}"

    payload = contenido if tipo == "SEND_TICKET_MESSAGE" else None
    if tipo == "SEND_TICKET_MESSAGE":
        try:
            if db.existe_accion(clave) or (
                reply_id and db.existe_respuesta_para_mensaje(application_id, reply_id)
            ):
                return {"status": "DUPLICADO", "action": tipo,
                        "target": objetivo, "contenido": contenido}
        except Exception as e:
            raise AccionNoPermitida(f"no_se_pudo_verificar_idempotencia:{e}")

    if _simulado(config):
        accion_id = db.registrar_accion(
            application_id, tipo, objetivo, clave, status="SIMULADO",
            payload=payload, reply_message_id=reply_id,
        )
        if accion_id is None and tipo == "SEND_TICKET_MESSAGE":
            return {"status": "DUPLICADO", "action": tipo,
                    "target": objetivo, "contenido": contenido}
        logger.info(
            "[AI] accion_simulada app=%s tipo=%s target=%s proposito=%s id=%s",
            application_id, tipo, objetivo, proposito, accion_id,
        )
        return {"status": "SIMULADO", "action": tipo, "target": objetivo,
                "id": accion_id, "contenido": contenido}

    # Modo live: validaciones independientes del modelo.
    error = None
    if tipo == "SEND_TICKET_MESSAGE":
        if channel is None or not isinstance(channel, discord.TextChannel):
            raise AccionNoPermitida("ticket no resoluble")
        permisos = channel.permissions_for(channel.guild.me)
        if not permisos.send_messages:
            raise AccionNoPermitida("bot sin permiso de envío en el ticket")

        await _esperar_turno(channel.id, config)

        original = None
        if reply_id is not None:
            try:
                mid = int(reply_id)
            except (ValueError, TypeError):
                mid = None
                error = "REPLY_ID_INVALIDO"
            if mid is not None and bot is not None and hasattr(bot, "get_message"):
                original = bot.get_message(mid)
            if original is not None:
                canal_original = getattr(original, "channel", None)
                if canal_original is not None and getattr(canal_original, "id", None) != channel.id:
                    raise AccionNoPermitida("mensaje original fuera del ticket")
                if getattr(original, "reply", None):
                    await _enviar_con_reintento(
                        original.reply, content=contenido, mention_author=True
                    )
                else:
                    error = "FALLBACK_REPLY_NO_DISPONIBLE"
            elif mid is not None:
                # Sin fetch HTTP: MessageReference responde al mensaje original
                # y evita los 429 del endpoint GET /messages.
                referencia = discord.MessageReference(
                    channel_id=channel.id, message_id=mid, fail_if_not_exists=False
                )
                await _enviar_con_reintento(
                    channel.send, content=contenido, reference=referencia,
                    mention_author=True,
                )

        # Sin original válido: envío controlado al canal, sin mencionar a nadie.
        if original is None and reply_id is None or error:
            await _enviar_con_reintento(channel.send, content=contenido)
    elif tipo == "ASSIGN_ROLE":
        rol = None
        if member is not None and getattr(member, "guild", None) is not None:
            rol = member.guild.get_role(int(objetivo))
        if rol is None or member is None:
            raise AccionNoPermitida("rol o miembro no resoluble")
        if rol >= member.guild.me.top_role:
            raise AccionNoPermitida("rol por encima de la jerarquía del bot")
        if rol not in member.roles:
            await member.add_roles(rol, reason=motivo or "Aprobación etapa escrita")
    elif tipo == "RENAME_CHANNEL":
        if channel is None or not getattr(channel, "permissions_for", None):
            raise AccionNoPermitida("canal no resoluble")
        if not channel.permissions_for(channel.guild.me).manage_channels:
            raise AccionNoPermitida("bot sin Manage Channels")
        if channel.name != objetivo:
            await channel.edit(name=objetivo, reason=motivo or "Aprobación etapa escrita")
    elif tipo in ("LOG_RESULT", "NOTIFY_STAFF"):
        destino = bot.get_channel(int(objetivo)) if bot is not None else None
        if not isinstance(destino, discord.TextChannel) or embed is None:
            raise AccionNoPermitida("canal de destino o embed inválido")
        await destino.send(embed=embed)

    accion_id = db.registrar_accion(
        application_id, tipo, objetivo, clave, status="EJECUTADO",
        error=error, payload=payload, reply_message_id=reply_id,
    )
    if accion_id is None:
        return {"status": "DUPLICADO", "action": tipo, "target": objetivo}
    db.actualizar_accion(accion_id, "EJECUTADO")
    logger.info("[AI] accion_ejecutada app=%s tipo=%s target=%s", application_id, tipo, objetivo)
    return {"status": "EJECUTADO", "action": tipo, "target": objetivo, "id": accion_id}


async def _restituir_rol_verificado(member, rol_id, motivo):
    """Devuelve el rol de verificado si el miembro no lo tiene."""
    if not rol_id:
        return {"status": "OMITIDO", "role_id": rol_id}
    guild = member.guild
    rol = guild.get_role(rol_id)
    if rol is None:
        return {"status": "OMITIDO", "role_id": rol_id, "detail": "rol no resoluble"}
    if rol in member.roles:
        return {"status": "OMITIDO", "role_id": rol_id, "detail": "ya lo tiene"}
    if rol >= guild.me.top_role:
        return {"status": "ERROR", "role_id": rol_id, "detail": "jerarquía"}
    await member.add_roles(rol, reason=motivo)
    logger.info("[AI] rol_verificado_restituido user=%s rol=%s", member.id, rol_id)
    return {"status": "EJECUTADO", "role_id": rol_id}


async def retirar_rol_temporal(member, config, motivo):
    """Retiro del rol temporal y restitución del verificado.

    Nunca llama a `ejecutar_aprobacion`.
    """
    rol_id = int(config.get("role_temporal_id", 1352785931131813930))
    ver_id = int(config.get("verified_role_id") or 0)
    if _simulado(config):
        logger.info(
            "[AI] rol_temporal_simulado_retiro user=%s rol=%s motivo=%s",
            getattr(member, "id", None), rol_id, motivo,
        )
        return {"status": "SIMULADO", "role_id": rol_id,
                "verified": {"status": "SIMULADO", "role_id": ver_id}}

    if member is None or getattr(member, "guild", None) is None:
        return {"status": "OMITIDO", "role_id": rol_id, "detail": "miembro no resoluble"}
    guild = member.guild
    rol = guild.get_role(rol_id)
    status = "OMITIDO"
    detail = None
    if rol is not None and rol in member.roles:
        if rol >= guild.me.top_role:
            status, detail = "ERROR", "jerarquía"
        else:
            await member.remove_roles(rol, reason=motivo)
            logger.info("[AI] rol_temporal_retirado user=%s rol=%s", member.id, rol_id)
            status = "EJECUTADO"
    verificado = await _restituir_rol_verificado(member, ver_id, motivo)
    return {"status": status, "role_id": rol_id, "detail": detail,
            "verified": verificado}
