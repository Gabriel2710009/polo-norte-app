"""Comandos de supervisión de la Fase F1 de AI Applications.

Solo exponen estado y pausa de la observación. No hay comandos de
reanudación, cierre ni aprobación en esta fase.
"""

import logging

import discord
from discord import app_commands

from database import ai_applications_db as ai_db
from services import log_actions
from services.aprobar import _tiene_permiso
from services.ai_applications import lifecycle, observer as ai_observer

logger = logging.getLogger("AIApplicationsCog")


def _puede_supervisar(interaction):
    return (
        interaction.guild is not None
        and isinstance(interaction.user, discord.Member)
        and _tiene_permiso(interaction.user)
    )


def _es_administrador_real(interaction):
    """Solo Discord Administrator. No se aceptan roles ni texto."""
    return (
        interaction.guild is not None
        and isinstance(interaction.user, discord.Member)
        and interaction.user.guild_permissions.administrator is True
    )


def _es_staff_entrevista(interaction):
    """Admin o rol de entrevistador, mismo criterio que /preguntas."""
    if _es_administrador_real(interaction):
        return True
    if not isinstance(interaction.user, discord.Member):
        return False
    rol_id = int(
        ai_observer._config.get("interviewer_role_id", 1307612928211554386)
    )
    return any(
        getattr(rol, "id", None) == rol_id for rol in interaction.user.roles
    )


def _resolver_app(valor):
    """Acepta ID numérico de aplicación o ID de canal."""
    try:
        numero = int(str(valor).strip())
    except (TypeError, ValueError):
        return None
    app = ai_db.obtener_aplicacion_por_id(numero)
    if app is None:
        app = ai_db.obtener_aplicacion(str(numero))
    return app


def _resolver_app_interaction(interaction, canal=None, ticket=None):
    """Usa el canal elegido o el canal donde se ejecutó el comando."""
    if canal is not None:
        return _resolver_app(str(getattr(canal, "id", 0)))
    if ticket:
        return _resolver_app(ticket)
    return _resolver_app(str(getattr(interaction, "channel_id", 0)))


@app_commands.command(
    name="ai_estado",
    description="Muestra el estado del módulo AI Applications (F1)",
)
async def ai_estado(interaction: discord.Interaction):
    if not _puede_supervisar(interaction):
        await interaction.response.send_message(
            "❌ No tenés permisos para consultar el estado del módulo AI.",
            ephemeral=True,
        )
        return

    estado = ai_observer.status()
    embed = discord.Embed(
        title="🤖 AI Applications — Estado (F1)",
        color=discord.Color.blue(),
        timestamp=discord.utils.utcnow(),
    )
    embed.add_field(
        name="Observación",
        value=("🟢 ACTIVA" if estado["enabled"] else "🔴 DETENIDA"),
        inline=True,
    )
    embed.add_field(name="Modo", value=str(estado["mode"]), inline=True)
    embed.add_field(
        name="Inicializado",
        value=("✅" if estado["inicializado"] else "❌"),
        inline=True,
    )
    embed.add_field(
        name="Canal supervisor",
        value=f"<#{estado['supervisor_channel_id']}>\n`{estado['supervisor_status']}`",
        inline=False,
    )
    embed.add_field(
        name="Tickets observados",
        value=str(estado["tickets_observados"]),
        inline=True,
    )
    embed.add_field(
        name="Eventos registrados",
        value=str(estado["eventos_registrados"]),
        inline=True,
    )
    embed.add_field(
        name="Eventos pendientes",
        value=str(estado["eventos_pendientes"]),
        inline=True,
    )
    embed.add_field(
        name="Escrito aprobado",
        value=str(estado.get("aprobados_escrito", 0)),
        inline=True,
    )
    embed.add_field(
        name="Configuración",
        value=(
            f"debounce={estado['debounce_seconds']}s\n"
            f"max_aclaraciones={estado['max_clarifications']}"
        ),
        inline=True,
    )
    embed.add_field(name="Errores", value=str(estado["errores"]), inline=True)
    if estado.get("init_error"):
        embed.add_field(name="Error de inicio", value=f"`{estado['init_error']}`", inline=False)
    if estado.get("ultimo_evento"):
        embed.add_field(
            name="Último evento",
            value=str(estado["ultimo_evento"]),
            inline=False,
        )
    embed.set_footer(
        text="F1-F7: modo " + str(ai_observer.status().get("mode", "dry_run"))
        + " — acciones simuladas"
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)


@app_commands.command(
    name="ai_pausar",
    description="Pausa la observación del módulo AI Applications",
)
@app_commands.describe(
    canal="Canal del ticket a pausar (por defecto, el canal actual)",
    motivo="Motivo opcional de la pausa",
)
async def ai_pausar(interaction: discord.Interaction,
                    canal: discord.TextChannel = None, motivo: str = ""):
    if not _puede_supervisar(interaction):
        await interaction.response.send_message(
            "❌ No tenés permisos para pausar el módulo AI.",
            ephemeral=True,
        )
        return

    try:
        if canal is not None:
            app = _resolver_app_interaction(interaction, canal=canal)
            if not app:
                await interaction.response.send_message(
                    "❌ No hay un ticket AI en ese canal.", ephemeral=True
                )
                return
            ai_db.actualizar_aplicacion(app["id"], state="PAUSADO")
        else:
            ai_observer.set_enabled(False, interaction.user.id)
    except Exception as e:
        logger.warning("Error pausando AI Applications: %s", e)
        await interaction.response.send_message(
            f"❌ No se pudo pausar la observación: `{e}`",
            ephemeral=True,
        )
        return

    log_actions.log_info(
        "🤖 AI Applications pausado",
        f"Por {interaction.user.mention} (`{interaction.user.id}`)\n"
        f"Motivo: {motivo or 'sin motivo'}",
    )
    await interaction.response.send_message(
        "⏸️ Observación de AI Applications **pausada**. "
        "Los tickets y eventos ya registrados se conservan.",
        ephemeral=True,
    )


@app_commands.command(
    name="ai_reanudar",
    description="Reanuda un ticket bloqueado, pausado o archivado (Admin o Entrevistador)",
)
@app_commands.describe(
    confirmar="Escribí REANUDAR para confirmar",
    canal="Canal del ticket a reanudar (por defecto, el canal actual)",
    ticket="ID de aplicación o ID de canal (opcional)",
)
async def ai_reanudar(interaction: discord.Interaction, confirmar: str,
                      canal: discord.TextChannel = None, ticket: str = None):
    if not _es_staff_entrevista(interaction):
        await interaction.response.send_message(
            "❌ Se requiere ser **Administrador** o tener el rol de "
            "**Entrevistador**.",
            ephemeral=True,
        )
        return
    if (confirmar or "").strip().upper() != "REANUDAR":
        await interaction.response.send_message(
            "❌ Confirmación inválida. Escribí exactamente `REANUDAR`.",
            ephemeral=True,
        )
        return

    app = _resolver_app_interaction(interaction, canal=canal, ticket=ticket)
    if not app or app.get("state") not in (
        "BLOQUEADO", "HUMAN_REVIEW", "PAUSADO", "ARCHIVADO"
    ):
        await interaction.response.send_message(
            "❌ El ticket no existe o no está pausado/bloqueado/archivado.",
            ephemeral=True,
        )
        return

    try:
        await ai_observer.reanudar_ticket(
            app, interaction.user.id, None,
            canal=canal or interaction.channel,
        )
    except Exception as e:
        logger.warning("Error reanudando ticket AI %s: %s", app["id"], e)
        await interaction.response.send_message(
            f"❌ No se pudo reanudar: `{e}`", ephemeral=True
        )
        return

    log_actions.log_info(
        "🤖 AI Applications reanudado",
        f"Ticket: `{app['channel_id']}`\nPor {interaction.user.mention} "
        f"(`{interaction.user.id}`)\nConfirmación explícita: REANUDAR",
    )
    await interaction.response.send_message(
        "✅ Ticket reanudado por staff. La automatización sigue "
        "sujeta a las feature flags configuradas.",
        ephemeral=True,
    )


@app_commands.command(
    name="ai_cerrar",
    description="Cierra explícitamente un ticket AI y retira el rol temporal",
)
@app_commands.describe(
    confirmar="Escribí CERRAR para confirmar",
    canal="Canal del ticket a cerrar (por defecto, el canal actual)",
    ticket="ID de aplicación o ID de canal (opcional)",
)
async def ai_cerrar(interaction: discord.Interaction, confirmar: str,
                    canal: discord.TextChannel = None, ticket: str = None):
    if not _es_administrador_real(interaction):
        await interaction.response.send_message(
            "❌ Se requiere el permiso real de **Administrador** de Discord.",
            ephemeral=True,
        )
        return
    if (confirmar or "").strip().upper() != "CERRAR":
        await interaction.response.send_message(
            "❌ Confirmación inválida. Escribí exactamente `CERRAR`.",
            ephemeral=True,
        )
        return
    app = _resolver_app_interaction(interaction, canal=canal, ticket=ticket)
    if not app:
        await interaction.response.send_message(
            "❌ No se encontró el ticket.", ephemeral=True
        )
        return
    try:
        resultado = await lifecycle.al_cerrar_por_administrador(
            app["id"], ai_observer._config, bot=interaction.client,
            handled_by=interaction.user.id,
        )
    except Exception as e:
        logger.warning("Error cerrando ticket AI %s: %s", ticket, e)
        await interaction.response.send_message(
            f"❌ No se pudo cerrar: `{e}`", ephemeral=True
        )
        return
    log_actions.log_info(
        "🤖 AI Applications cerrado",
        f"Ticket: `{app['channel_id']}`\nPor {interaction.user.mention}\n"
        f"Rol: {resultado.get('rol')}",
    )
    await interaction.response.send_message(
        "✅ Ticket cerrado y archivado con auditoría mínima.", ephemeral=True
    )


@app_commands.command(
    name="ai_incidentes",
    description="Lista los incidentes de seguridad abiertos del módulo AI",
)
async def ai_incidentes(interaction: discord.Interaction):
    if not _puede_supervisar(interaction):
        await interaction.response.send_message(
            "❌ No tenés permisos para consultar incidentes.", ephemeral=True
        )
        return
    incidentes = ai_db.listar_incidentes(solo_abiertos=True)
    embed = discord.Embed(title="🚨 Incidentes AI abiertos", color=discord.Color.red())
    if not incidentes:
        embed.description = "No hay incidentes abiertos."
    for inc in incidentes[:10]:
        embed.add_field(
            name=f"#{inc['id']} · {inc['kind']}",
            value=(
                f"Ticket: <#{inc.get('application_id')}> · {inc['severity']}\n"
                f"{(inc.get('content_snapshot') or '')[:200]}"
            ),
            inline=False,
        )
    await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot):
    await ai_observer.setup(bot)
    for comando in (ai_estado, ai_pausar, ai_reanudar, ai_cerrar, ai_incidentes):
        bot.tree.add_command(comando)
    logger.info("AI Applications F1-F7 registrado (5 comandos de supervisión)")
