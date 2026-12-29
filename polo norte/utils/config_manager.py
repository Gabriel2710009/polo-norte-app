"""Gestor de configuraciones globales del bot.

Migrado de JSON a PostgreSQL. Conserva los valores por defecto (fallback)
para mantener compatibilidad durante la migración.
"""

import logging
from database import config_db

logger = logging.getLogger("ConfigManager")


def load_config():
    """Carga la config global (owner_id)."""
    valor = config_db.cargar_global_clave("owner_id")
    if valor:
        return {"owner_id": valor}
    return {"owner_id": None}


def save_config(config: dict):
    """Guarda la config global."""
    if "owner_id" in config and config["owner_id"] is not None:
        config_db.guardar_global_clave("owner_id", str(config["owner_id"]))


# ── Configuración de aprobación ──────────────────────────────────────────

DEFAULT_APROBAR_CONFIG = {
    "roles_asignar": [
        1306126579482628106,
        1306129853111599106,
        1305968998206148760,
        1307900695264890991,
        1306131154360860674,
        1335265463441162350,
        1415042052051173516,
        1410719738484494346,
    ],
    "roles_eliminar": [
        1352785931131813930,
        1306130293987610735,
    ],
}


def load_aprobar_config() -> dict:
    """Carga desde DB. Si está vacía, migra el default JSON y lo persiste."""
    return config_db.cargar_aprobar(datos_en_memoria=DEFAULT_APROBAR_CONFIG)


def save_aprobar_config(config: dict):
    """Guarda a DB."""
    return config_db.guardar_aprobar(config)


# ── Configuración de bienvenida ──────────────────────────────────────────

DEFAULT_BIENVENIDA_MENSAJE = (
    "Nombre IC:\n"
    "Numero IC:\n"
    "IBAN IC: (número de cuenta de banco)\n"
    "Steam URL/Nombre:\n"
    "————————————————————————————\n"
    "\n"
    "* Iniciar/salir de servicio.\n"
    "  https://discord.com/channels/1305788361679573022/130612761267629147\n"
    "\n"
    "* Apuntar apertura.\n"
    "  https://discord.com/channels/1305788361679573022/130784003419233472\n"
    "\n"
    "* Copiar \"trabajaste un total de ...\" y pegar en aviso de horas.\n"
    "  https://discord.com/channels/1305788361679573022/130762400329598409\n"
    "\n"
    "* Restarle sumar horas (también sumar/restar en mensaje de aviso de horas).\n"
    "  https://discord.com/channels/1305788361679573022/1307624192631377970\n"
    "\n"
    "* Si no puedes horizontes pedir inactividad con antelación.\n"
    "  https://discord.com/channels/1305788361679573022/1307627063886867328\n"
    "\n"
    "* Apuntar ventas después de vender.\n"
    "  https://discord.com/channels/1305788361679573022/1305968451233614720\n"
    "\n"
    "* Restar ventas.\n"
    "  https://discord.com/channels/1305788361679573022/1305968483804853780\n"
    "\n"
    "* Leer un poco el canal de anuncios antes de trabajar.\n"
    "  https://discord.com/channels/1305788361679573022/1307626015320838204\n"
    "\n"
    "Cualquier duda podéis contactar con los <@&1306134227896481804> y con "
    "los <@&1306139424172198932> por vuestro canal privado podéis preguntar "
    "e informar lo que sea necesario."
)


def load_bienvenida_config() -> dict:
    return config_db.cargar_bienvenida(datos={"mensaje": DEFAULT_BIENVENIDA_MENSAJE})


def save_bienvenida_config(config: dict, actualizado_por: str = ""):
    return config_db.guardar_bienvenida(config, actualizado_por=actualizado_por)


# ── Configuración de /despedir y /expulsar ────────────────────────────────

DEFAULT_DESPEDIR_CONFIG = {
    "rol_verificado": 1306131425304514611,
    "rol_despedido": 1307889268227837962,
    # Se asigna además de la expulsión cuando en /expulsar se elige volver=Sí.
    "rol_retorno": 1424294193374953512,
    "categorias_busqueda": [
        1307135109132189766,
        1338628970467426344,
        1338630902099607594,
    ],
    "categoria_destino": 1345688584249933926,
    "canal_despedido": 1343860496993878057,
    "plantilla_aviso": "{usuario} Despedido por {motivo}",
    "rol_autorizado": 1307612928211554386,
    "limite_primeros_mensajes": 10,
    "usar_audit_log": True,
    "timeout_confirmacion": 120,
    # 0 = usar LOG_CHANNEL_ID del .env como fallback
    "canal_logs": 0,
    "plantilla_despedir": (
        "{usuario} Quedas despedido por {motivo}. "
        "Pasa clip de como te quitas el job con el comando /multijob "
        "y dándole a \"abandonar\" con el job de la armería. "
        "Si en {dias} días no pasas dicho clip se solicitará "
        "que te metan ban para que te lo quemes."
    ),
    "dias": 3,
}


# ── Configuración de AI Applications (F1: solo observación) ────────────────
# No se incorporan AI_SCORE_THRESHOLD ni AI_CONFIDENCE_LEVELS: pertenecían
# a un módulo antiguo eliminado y no forman parte de este sistema.

DEFAULT_AI_APPLICATIONS_CONFIG = {
    "enabled": True,
    "mode": "live",
    "role_temporal_id": 1352785931131813930,
    "verified_role_id": 1306131425304514611,
    "interviewer_role_id": 1307612928211554386,
    "supervisor_channel_id": 1414583118198870026,
    "approved_channel_name": "espera-entrevista",
    "max_clarifications": 8,
    "max_questions_per_round": 3,
    "debounce_seconds": 3.0,
    "discord_reply_delay_seconds": 2.0,
    # Feature flags: ambas quedan desactivadas. mode=dry_run impide además
    # cualquier llamada al modelo y cualquier acción real sobre Discord.
    "analysis_enabled": True,
    "actions_enabled": True,
    # Proveedor y modelo acordados. La API key se lee de NVIDIA_API_KEY,
    # nunca se guarda en esta configuración.
    "provider": "nvidia",
    "model": "nvidia/nemotron-3.5-lightning-30b-a3b",
    # Enrutador por dificultad de tarea: análisis completo, seguimiento y chat.
    # Ultra da 404 en esta cuenta: ninguna ruta lo nombra.
    "model_routing": {
        "dificil": "nvidia/nemotron-3.5-lightning-30b-a3b",
        "media": "nvidia/nemotron-3.5-lightning-30b-a3b",
        "facil": "nvidia/nemotron-3.5-lightning-30b-a3b",
    },
    # Si el modelo principal falla (timeout, 5xx, etc.) se prueba en orden.
    # bolt-e4b no respondía nunca en NIM (timeout incluso a 120 s): fuera.
    # nano-omni y laguna probados en la cuenta (JSON/tools OK, <12 s).
    "fallback_models": [
        "nvidia/nemotron-3.5-lightning-30b-a3b",
        "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
        "poolside/laguna-xs-2.1",
    ],
    "nvidia_endpoint": "https://integrate.api.nvidia.com/v1",
    "prompt_version": "ai-apps-chat-v1",
    "request_timeout_seconds": 60,
    "max_retries": 1,
    "provider_failure_limit": 3,
    "typing_enabled": True,
    "tools_enabled": True,
    "max_chat_tokens": 300,
    # Ultra tiene una ventana enorme; estos límites son solo de costo/latencia.
    "max_input_chars": 60000,
    "max_context_events": 300,
    "max_context_messages": 200,
    "max_outbound_chars": 1200,
    "ack_enabled": True,
    "answers_enabled": True,
    # El JSON de análisis necesita margen: el razonamiento previo comparte
    # este presupuesto. Con 2000, lightning devolvía respuestas sin JSON.
    "max_output_tokens": 4000,
    # Razonamiento previo: prioriza calidad (el dueño lo dejó prendido).
    "thinking_enabled": True,
    "daily_call_budget": 200,
    # Requisitos objetivos del servidor (sin umbrales de puntaje).
    "min_age": 16,
    "min_server_days": 2,
    "min_weekly_hours": 5,
    "min_hours_per_opening": 1,
    # No se evalúa: se acepta cualquier cualidad con sustancia.
    "require_roleplay_experience": False,
    "require_teamwork": True,
    "require_blacklist_check": True,
    "retention_days": 7,
    # Recordatorio tras rechazo oral: aviso a las 24 hs y renombre+aviso a las 48 hs.
    "recordatorio_48h_enabled": True,
    "recordatorio_48h_hours": 48,
    "recordatorio_48h_channel_name": "espera-entrevista-48h",
    "reconcile_interval_minutes": 60,
    "maintenance_enabled": False,
}


# Claves de proveedor: mandan los defaults del código. La config guardada en DB
# puede traer valores viejos (p.ej. modelos muertos) y ningún comando las edita.
# max_clarifications va forzada también: con 3 rondas el flujo de 7 campos
# derivaba a revisión humana antes de terminar de preguntar (2026-12-26).
_CLAVES_PROVEEDOR_FIJAS = (
    "model", "model_routing", "fallback_models", "nvidia_endpoint",
    "request_timeout_seconds", "max_retries", "thinking_enabled",
    "max_clarifications", "max_output_tokens",
)


def load_ai_applications_config() -> dict:
    """Carga la config de AI Applications completando claves ausentes."""
    config = dict(DEFAULT_AI_APPLICATIONS_CONFIG)
    guardada = config_db.cargar_ai_applications(datos=config)
    if guardada:
        config.update(guardada)
        for clave in _CLAVES_PROVEEDOR_FIJAS:
            valor = DEFAULT_AI_APPLICATIONS_CONFIG[clave]
            if isinstance(valor, dict):
                valor = dict(valor)
            elif isinstance(valor, list):
                valor = list(valor)
            config[clave] = valor
    return config


def save_ai_applications_config(config: dict, actualizado_por: str = ""):
    return config_db.guardar_ai_applications(config, actualizado_por=actualizado_por)


def load_despedir_config() -> dict:
    """Carga la config de /despedir y /expulsar.

    Las claves que no estén guardadas se completan con los defaults, para que
    agregar variables nuevas no rompa configuraciones ya persistidas.
    """
    config = dict(DEFAULT_DESPEDIR_CONFIG)
    guardada = config_db.cargar_despedir(datos=config)
    if guardada:
        config.update(guardada)
    return config


def save_despedir_config(config: dict, actualizado_por: str = ""):
    return config_db.guardar_despedir(config, actualizado_por=actualizado_por)