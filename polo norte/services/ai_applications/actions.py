"""Ejecutor de acciones con lista cerrada y modo simulado por defecto.

El modelo nunca nombra herramientas: el backend decide qué acciones preparar
y valida todos los objetivos contra la configuración. En `dry_run` o con
`actions_enabled=false` todo queda registrado como SIMULADO y no se toca
Discord.
"""

import hashlib
import logging

import discord

from database import ai_applications_db as db
from services.ai_applications import messages

logger = logging.getLogger("AIApplicationsActions")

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


def preparar_aprobacion(application_id, config):
    """Plan de acciones para la aprobación de la etapa escrita."""
    return [
        {
            "action_type": "ASSIGN_ROLE",
            "target_id": str(config.get("role_temporal_id", 1352785931131813930)),
        },
        {
            "action_type": "RENAME_CHANNEL",
            "target_id": str(config.get("approved_channel_name", "espera-entrevista")),
        },
        {"action_type": "LOG_RESULT", "target_id": str(config.get("supervisor_channel_id", 0))},
        {"action_type": "NOTIFY_STAFF", "target_id": str(config.get("supervisor_channel_id", 0))},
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

        original = None
        if reply_id is not None:
            try:
                original = await channel.fetch_message(int(reply_id))
            except (discord.NotFound, discord.HTTPException, ValueError, TypeError) as e:
                error = "FALLBACK_MENSAJE_ORIGINAL_AUSENTE"
                logger.warning(
                    "[AI] reply_fallback app=%s message=%s error=%s",
                    application_id, reply_id, e,
                )
            else:
                canal_original = getattr(original, "channel", None)
                if canal_original is not None and getattr(canal_original, "id", None) != channel.id:
                    raise AccionNoPermitida("mensaje original fuera del ticket")
                if not getattr(original, "reply", None):
                    error = "FALLBACK_REPLY_NO_DISPONIBLE"
                else:
                    await original.reply(content=contenido, mention_author=True)

        # Sin original válido: envío controlado al canal, sin mencionar a nadie.
        if original is None or error:
            await channel.send(content=contenido)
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


async def retirar_rol_temporal(member, config, motivo):
    """Retiro del rol temporal. Nunca llama a `ejecutar_aprobacion`."""
    rol_id = int(config.get("role_temporal_id", 1352785931131813930))
    if _simulado(config):
        logger.info(
            "[AI] rol_temporal_simulado_retiro user=%s rol=%s motivo=%s",
            getattr(member, "id", None), rol_id, motivo,
        )
        return {"status": "SIMULADO", "role_id": rol_id}

    if member is None or getattr(member, "guild", None) is None:
        return {"status": "OMITIDO", "role_id": rol_id, "detail": "miembro no resoluble"}
    rol = member.guild.get_role(rol_id)
    if rol is None or rol not in member.roles:
        return {"status": "OMITIDO", "role_id": rol_id}
    if rol >= member.guild.me.top_role:
        return {"status": "ERROR", "role_id": rol_id, "detail": "jerarquía"}
    await member.remove_roles(rol, reason=motivo)
    logger.info("[AI] rol_temporal_retirado user=%s rol=%s", member.id, rol_id)
    return {"status": "EJECUTADO", "role_id": rol_id}
