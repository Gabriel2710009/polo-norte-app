import logging
import re
import time

import discord
from discord import app_commands
from utils import config_manager
from services import log_actions
from services.aprobar import _tiene_permiso, ROL_AUTORIZADO_ID

logger = logging.getLogger("Bienvenida")

# Canal nuevo en esta categoría -> el primer mensaje se responde con la
# bienvenida configurada por /config_bienvenida.
AUTO_WELCOME_CATEGORY_ID = 1307135109132189766
_PENDIENTE_TTL = 30 * 60
_canales_pendientes = {}

# Al mandar los datos IC, el canal se renombra con este formato:
# 🔫<comisión>-<username original>  (ej. 🔫15-gabi2710)
COMISION_PORCENTAJE = 15
_ultimo_fijado = {}

_MENCION_RE = re.compile(r"<@!?(\d+)>")

# Nombre IC: se acepta "Nombre IC: X", "Nombre: X", con markdown o flecha.
_PATRONES_NOMBRE_IC = [
    re.compile(r"nombre\s*ic[ \t*_`]*:?[ \t*_`]*([^\n]+)", re.IGNORECASE),
    re.compile(r"nombre[ \t*_`]*:[ \t*_`]*([^\n]+)", re.IGNORECASE),
]
# Un valor que en realidad es la etiqueta siguiente (plantilla incompleta).
_ETIQUETA_IC_RE = re.compile(
    r"^(?:n[uú]mero|num|nro|tel[eé]fono|cel(?:ular)?|iban|cuenta|banco|bank|steam|url)\b",
    re.IGNORECASE,
)


class BienvenidaModal(discord.ui.Modal, title="Editar mensaje de bienvenida"):
    mensaje = discord.ui.TextInput(
        label="Mensaje de bienvenida",
        style=discord.TextStyle.paragraph,
        placeholder="Escribe el mensaje de bienvenida...",
        max_length=4000,
    )

    def __init__(self, current_message: str):
        super().__init__()
        self.mensaje.default = current_message

    async def on_submit(self, interaction: discord.Interaction):
        nuevo_mensaje = self.mensaje.value
        config_manager.save_bienvenida_config({"mensaje": nuevo_mensaje})
        embed = discord.Embed(
            title="\u2705 Mensaje de bienvenida actualizado",
            description="El mensaje se guard\u00f3 correctamente y estar\u00e1 disponible para `/bienvenida`.",
            color=discord.Color.green(),
            timestamp=discord.utils.utcnow(),
        )
        embed.add_field(name="Vista previa", value=nuevo_mensaje[:1024], inline=False)
        if len(nuevo_mensaje) > 1024:
            embed.add_field(name="(continuaci\u00f3n)", value=nuevo_mensaje[1024:2048], inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)
        logger.info("Mensaje de bienvenida actualizado por %s", interaction.user)
        log_actions.log_info(
            "\U0001f4be Bienvenida actualizada",
            f"Por {interaction.user.mention}\nLongitud: {len(nuevo_mensaje)} caracteres",
        )


@app_commands.command(name="config_bienvenida", description="Abre el editor del mensaje de bienvenida")
@app_commands.default_permissions(administrator=True)
async def config_bienvenida(interaction: discord.Interaction):
    config = config_manager.load_bienvenida_config()
    current = config.get("mensaje", "")
    modal = BienvenidaModal(current)
    await interaction.response.send_modal(modal)


@app_commands.command(name="bienvenida", description="Env\u00eda el mensaje de bienvenida en el canal actual")
@app_commands.describe(usuario="Usuario al que dirigir la bienvenida (opcional)")
async def bienvenida(interaction: discord.Interaction, usuario: discord.Member = None):
    if not interaction.guild:
        await interaction.response.send_message("\u274c Este comando solo puede usarse en un servidor.", ephemeral=True)
        return

    admin = interaction.user
    if not isinstance(admin, discord.Member) or not _tiene_permiso(admin):
        await interaction.response.send_message(
            "\u274c No ten\u00e9s permisos suficientes para usar este comando.\n"
            "Necesit\u00e1s el permiso **Administrador**, **Gestionar Roles**, "
            f"o el rol <@&{ROL_AUTORIZADO_ID}>.",
            ephemeral=True,
        )
        return

    config = config_manager.load_bienvenida_config()
    mensaje = config.get("mensaje", "")
    if not mensaje:
        await interaction.response.send_message(
            "\u274c No hay ning\u00fan mensaje de bienvenida configurado. Us\u00e1 `/config_bienvenida` para crear uno.",
            ephemeral=True,
        )
        return

    content = mensaje
    if usuario:
        content = f"{usuario.mention}\n\n{mensaje}"

    await interaction.response.send_message(content)
    logger.info(
        "Bienvenida enviada por %s en %s%s",
        interaction.user,
        interaction.channel,
        f" para {usuario}" if usuario else "",
    )
    log_actions.log_info(
        "\U0001f4e8 Bienvenida enviada",
        f"Por {interaction.user.mention} en {interaction.channel.mention}"
        + (f"\nPara: {usuario.mention}" if usuario else ""),
    )


def _limpiar_pendientes():
    ahora = time.time()
    for canal_id, creado in list(_canales_pendientes.items()):
        if ahora - creado > _PENDIENTE_TTL:
            _canales_pendientes.pop(canal_id, None)
            logger.info("Bienvenida automática expirada para canal %s", canal_id)


def _resolver_creador(message):
    """El @ del primer mensaje (Ticket Tool) identifica al creador."""
    for mencion in getattr(message, "mentions", None) or []:
        if not getattr(mencion, "bot", False):
            return mencion
    guild = getattr(message, "guild", None)
    get_member = getattr(guild, "get_member", None)
    if not callable(get_member):
        return None
    for uid in _MENCION_RE.findall(getattr(message, "content", "") or ""):
        miembro = get_member(int(uid))
        if miembro is not None and not getattr(miembro, "bot", False):
            return miembro
    return None


async def _enviar_bienvenida(canal, creador):
    config = config_manager.load_bienvenida_config()
    mensaje = (config.get("mensaje") or "").strip()
    if not mensaje:
        logger.warning(
            "Bienvenida automática sin mensaje configurado en %s", canal.id
        )
        return False
    content = f"{creador.mention}\n\n{mensaje}" if creador is not None else mensaje
    try:
        await canal.send(content)
    except Exception as e:
        logger.warning(
            "No se pudo enviar la bienvenida automática en %s: %s", canal.id, e
        )
        return False
    logger.info(
        "Bienvenida automática enviada en %s (creador=%s)",
        canal.id, getattr(creador, "id", None),
    )
    return True


def _extraer_nombre_ic(texto):
    for patron in _PATRONES_NOMBRE_IC:
        m = patron.search(texto or "")
        if not m:
            continue
        valor = m.group(1).strip().strip("*_` \t")
        if not valor or _ETIQUETA_IC_RE.match(valor):
            continue
        if not any(c.isalnum() for c in valor):
            continue
        return valor
    return None


def _nombre_ic_del_mensaje(message):
    nombre = _extraer_nombre_ic(getattr(message, "content", "") or "")
    if nombre:
        return nombre
    for embed in getattr(message, "embeds", None) or []:
        textos = [
            getattr(embed, "title", "") or "",
            getattr(embed, "description", "") or "",
        ]
        for campo in getattr(embed, "fields", None) or []:
            textos.append(
                f"{getattr(campo, 'name', '')}\n{getattr(campo, 'value', '')}"
            )
        for texto in textos:
            nombre = _extraer_nombre_ic(texto)
            if nombre:
                return nombre
    return None


def _es_staff(member):
    try:
        return bool(_tiene_permiso(member))
    except Exception:
        return False


def _nombre_canal(member):
    usuario = str(getattr(member, "name", "") or "") or str(
        getattr(member, "id", "usuario")
    )
    usuario = re.sub(r"\s+", "-", usuario.strip().lower())
    usuario = re.sub(r"[^0-9a-z_-]", "", usuario)
    usuario = usuario.strip("-_") or str(getattr(member, "id", "usuario"))
    return f"🔫{COMISION_PORCENTAJE}-{usuario}"[:100]


async def _fijar_mensaje(message):
    canal = getattr(message, "channel", None)
    canal_id = getattr(canal, "id", None)
    mensaje_id = getattr(message, "id", None)
    pin = getattr(message, "pin", None)
    if not callable(pin):
        return False

    previo = _ultimo_fijado.get(canal_id)
    if previo and previo != mensaje_id:
        fetch = getattr(canal, "fetch_message", None)
        if callable(fetch):
            try:
                anterior = await fetch(previo)
                await anterior.unpin(reason="Nuevos datos IC del ticket")
            except Exception as e:
                logger.warning(
                    "No se pudo desfijar el mensaje %s en %s: %s", previo, canal_id, e
                )

    try:
        await pin(reason="Datos IC del ticket")
        _ultimo_fijado[canal_id] = mensaje_id
        return True
    except Exception as e:
        logger.warning("No se pudo fijar el mensaje %s en %s: %s", mensaje_id, canal_id, e)
        return False


async def _renombrar_canal(canal, member):
    nuevo = _nombre_canal(member)
    if getattr(canal, "name", None) == nuevo:
        return False
    edit = getattr(canal, "edit", None)
    if not callable(edit):
        return False
    try:
        await edit(name=nuevo, reason="Datos IC del ticket")
        return True
    except Exception as e:
        logger.warning("No se pudo renombrar el canal %s a %s: %s", canal.id, nuevo, e)
        return False


async def _poner_apodo(member, nombre_ic):
    apodo = (nombre_ic or "")[:32]
    if not apodo or getattr(member, "nick", None) == apodo:
        return False
    edit = getattr(member, "edit", None)
    if not callable(edit):
        return False
    try:
        await edit(nick=apodo, reason="Datos IC del ticket")
        return True
    except Exception as e:
        logger.warning("No se pudo poner el apodo %s a %s: %s", apodo, member.id, e)
        return False


async def _procesar_datos_ticket(message):
    """Fija los datos IC y aplica nombre de canal y apodo. Sin respuesta."""
    canal = getattr(message, "channel", None)
    if getattr(canal, "category_id", None) != AUTO_WELCOME_CATEGORY_ID:
        return False
    autor = getattr(message, "author", None)
    if autor is None or getattr(autor, "bot", False) or _es_staff(autor):
        return False
    nombre_ic = _nombre_ic_del_mensaje(message)
    if not nombre_ic:
        return False

    await _fijar_mensaje(message)
    await _renombrar_canal(canal, autor)
    await _poner_apodo(autor, nombre_ic)
    logger.info(
        "Datos IC aplicados en %s (autor=%s, nombre_ic=%s)",
        getattr(canal, "id", None), getattr(autor, "id", None), nombre_ic,
    )
    return True


async def _on_channel_create(channel):
    _limpiar_pendientes()
    if not isinstance(channel, discord.TextChannel):
        return
    if getattr(channel, "category_id", None) != AUTO_WELCOME_CATEGORY_ID:
        return
    _canales_pendientes[channel.id] = time.time()
    logger.info("Canal %s listo para bienvenida automática", channel.id)


async def _on_message(message, bot):
    _limpiar_pendientes()
    canal = getattr(message, "channel", None)
    canal_id = getattr(canal, "id", None)
    if canal_id in _canales_pendientes:
        autor_id = getattr(getattr(message, "author", None), "id", None)
        if autor_id is not None and autor_id == getattr(getattr(bot, "user", None), "id", None):
            return
        _canales_pendientes.pop(canal_id, None)
        await _enviar_bienvenida(canal, _resolver_creador(message))
        return
    await _procesar_datos_ticket(message)


async def _on_message_edit(before, after):
    await _procesar_datos_ticket(after)


async def setup(bot):
    bot.tree.add_command(config_bienvenida)
    bot.tree.add_command(bienvenida)

    async def on_channel_create(channel):
        await _on_channel_create(channel)

    async def on_message(message):
        await _on_message(message, bot)

    async def on_message_edit(before, after):
        await _on_message_edit(before, after)

    bot.add_listener(on_channel_create, "on_guild_channel_create")
    bot.add_listener(on_message, "on_message")
    bot.add_listener(on_message_edit, "on_message_edit")
    logger.info(
        "Comandos /config_bienvenida y /bienvenida registrados; "
        "bienvenida automática activa en categoría %s; "
        "datos IC fijan mensaje, renombran canal y ponen apodo",
        AUTO_WELCOME_CATEGORY_ID,
    )
