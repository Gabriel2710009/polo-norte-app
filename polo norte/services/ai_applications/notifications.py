"""Armado y envío de avisos. En dry_run todo queda simulado."""

import logging
import os

import discord

from services.ai_applications import actions, messages

logger = logging.getLogger("AIApplicationsNotifications")


def embed_decision(application_id, decision, canal=None):
    embed = discord.Embed(
        title="🤖 AI Applications — evaluación",
        color=discord.Color.gold(),
    )
    ticket = f"<#{canal}> (`{canal}`)" if canal else str(application_id)
    embed.add_field(name="Ticket", value=ticket, inline=True)
    embed.add_field(name="Veredicto", value=str(decision.get("verdict")), inline=True)
    motivos = decision.get("reasons") or []
    embed.add_field(
        name="Motivos",
        value="\n".join(f"• {m}" for m in motivos[:8]) or "—",
        inline=False,
    )
    return embed


def embed_incidente(application_id, resumen, canal=None):
    embed = discord.Embed(
        title="🚨 AI Applications — incidente de seguridad",
        color=discord.Color.red(),
    )
    embed.add_field(name="Ticket", value=f"<#{canal}>" if canal else str(application_id), inline=True)
    embed.add_field(name="Tipo", value=str(resumen.get("kind")), inline=True)
    embed.add_field(name="Severidad", value=str(resumen.get("severity")), inline=True)
    embed.add_field(
        name="Contexto",
        value=(resumen.get("content_snapshot") or "—")[:900],
        inline=False,
    )
    return embed


async def notificar_supervisor(bot, config, application_id, embed):
    """Usa la acción autorizada; en dry_run solo registra la simulación."""
    return await actions.ejecutar(
        {
            "action_type": "NOTIFY_STAFF",
            "target_id": str(config.get("supervisor_channel_id", 0)),
        },
        application_id,
        config,
        bot=bot,
        embed=embed,
        motivo="aviso al supervisor AI Applications",
    )


async def notificar_logs(bot, config, application_id, embed):
    """Incidentes de seguridad van al canal de logs del entorno."""
    canal_logs = int(os.getenv("LOG_CHANNEL_ID", "0") or 0)
    if not canal_logs:
        logger.warning("[AI] LOG_CHANNEL_ID no configurado; incidente no enviado")
        return {"status": "SIN_CANAL_LOGS"}
    cfg = dict(config or {})
    cfg["supervisor_channel_id"] = canal_logs
    return await notificar_supervisor(bot, cfg, application_id, embed)


async def enviar_mensaje_ticket(application_id, channel, config, contenido,
                                proposito, aprobacion_validada=False,
                                referencia=None, reply_to=None, bot=None):
    """Acción allowlisted para hablar con el postulante en su ticket.

    En dry_run el mensaje se genera, se valida y se registra como SIMULADO,
    pero nunca se publica en Discord.
    """
    return await actions.ejecutar(
        {
            "action_type": "SEND_TICKET_MESSAGE",
            "target_id": str(getattr(channel, "id", 0) or 0),
            "contenido": contenido,
            "proposito": proposito,
            "validado": aprobacion_validada,
            "referencia": referencia,
            "reply_to": reply_to,
        },
        application_id,
        config,
        bot=bot,
        channel=channel,
        contenido=contenido,
        proposito=proposito,
        aprobacion_validada=aprobacion_validada,
        referencia=referencia,
        reply_to=reply_to,
        motivo=f"comunicación con postulante ({proposito})",
    )


async def enviar_pregunta(channel, texto, config, application_id, reply_to=None):
    """Compatibilidad: pregunta de seguimiento por la acción allowlisted."""
    return await enviar_mensaje_ticket(
        application_id, channel, config,
        messages.compose_question(texto), "QUESTION", reply_to=reply_to,
    )
