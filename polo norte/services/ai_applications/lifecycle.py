"""Ciclo de vida del rol temporal y cierre de la etapa escrita.

El rol solo se retira en desenlaces terminales de la entrevista oral,
cancelación explícita o cierre de administrador. Una sesión expirada,
perdida o borrada NUNCA dispara el retiro: se deriva a revisión humana.
"""

import logging
from datetime import datetime, timezone

from database import ai_applications_db as db
from database import entrevistas_db
from services.ai_applications import actions, notifications

logger = logging.getLogger("AIApplicationsLifecycle")


def _app_por_canal(channel_id):
    if not channel_id:
        return None
    return db.obtener_aplicacion(str(channel_id)) if hasattr(db, "obtener_aplicacion") else None


def _aplicacion(session):
    """Busca la aplicación por canal o por usuario."""
    canal = getattr(session, "channel_id", None)
    try:
        fila = db.obtener_aplicacion(str(canal)) if canal else None
    except Exception as e:
        logger.debug("[AI] app_por_canal falló: %s", e)
        fila = None
    if fila is None:
        for activa in db.listar_activas():
            if str(activa.get("user_id")) == str(getattr(session, "user_id", "")):
                return activa
    return fila


def _archivar(session, config, motivo):
    app = _aplicacion(session)
    if not app:
        return None
    db.archivar_aplicacion(
        app["id"],
        purge_days=int(config.get("retention_days", 7)),
        verdict=(app.get("verdict") or "CERRADO"),
    )
    logger.info(
        "[AI] aplicacion_archivada app=%s user=%s motivo=%s",
        app["id"], getattr(session, "user_id", None), motivo,
    )
    return app


async def al_finalizar_entrevista(session, resultado, config, bot=None):
    """Se llama desde `finalizar_entrevista`, sin tocar la aceptación final."""
    try:
        veredicto = (resultado or {}).get("resultado")
        if veredicto == "APROBADO":
            # La rama APROBADO ya retira el rol desde `ejecutar_aprobacion`
            # porque el ID está en `roles_eliminar`. No duplicamos nada.
            _archivar(session, config, "entrevista_aprobada")
            return {"rol": "YA_RETIRADO_POR_FLUJO_APROBADO"}
        # El rol temporal y el ticket se conservan hasta agotar los intentos:
        # recién en el último se retira el rol y se archiva la postulación.
        try:
            intento = int(getattr(session, "intento", None))
        except (TypeError, ValueError):
            intento = entrevistas_db.MAX_INTENTOS
        if intento < entrevistas_db.MAX_INTENTOS:
            logger.info(
                "[AI] entrevista_no_aprobada intento=%s/%s: se conservan rol y ticket",
                intento, entrevistas_db.MAX_INTENTOS,
            )
            return {
                "rol": "CONSERVADO_HASTA_AGOTAR_INTENTOS",
                "intento": intento,
                "max_intentos": entrevistas_db.MAX_INTENTOS,
            }
        member = None
        if bot is not None:
            guild = bot.get_guild(getattr(session, "guild_id", 0))
            if guild is not None:
                member = guild.get_member(getattr(session, "user_id", 0))
        retiro = await actions.retirar_rol_temporal(
            member, config, "Entrevista oral finalizada sin aprobación"
        )
        _archivar(session, config, "entrevista_no_aprobada")
        return {"rol": retiro}
    except Exception as e:
        logger.warning("[AI] error al_finalizar_entrevista: %s", e)
        return {"error": str(e)}


async def al_cancelar_entrevista(session, config, bot=None):
    """Cancelación explícita por el entrevistador (botón Descartar)."""
    try:
        member = None
        if bot is not None:
            guild = bot.get_guild(getattr(session, "guild_id", 0))
            if guild is not None:
                member = guild.get_member(getattr(session, "user_id", 0))
        retiro = await actions.retirar_rol_temporal(
            member, config, "Cancelación explícita de entrevista"
        )
        _archivar(session, config, "cancelacion_explicita")
        return {"rol": retiro}
    except Exception as e:
        logger.warning("[AI] error al_cancelar_entrevista: %s", e)
        return {"error": str(e)}


async def al_rechazar_por_staff(application_id, config, bot=None,
                                handled_by=None, motivo=None):
    """Rechazo explícito ordenado por un entrevistador verificado."""
    app = db.obtener_aplicacion_por_id(application_id)
    if not app:
        return {"error": "aplicacion_no_encontrada"}
    if app.get("state") == "ARCHIVADO":
        return {"error": "ya_archivada"}
    member = None
    if bot is not None:
        guild = bot.get_guild(int(app.get("guild_id") or 0))
        if guild is not None:
            member = guild.get_member(int(app.get("user_id") or 0))
    retiro = await actions.retirar_rol_temporal(
        member, config, "Rechazo ordenado por entrevistador"
    )
    db.archivar_aplicacion(
        application_id,
        purge_days=int(config.get("retention_days", 7)),
        verdict="RECHAZADO_STAFF",
    )
    logger.info(
        "[AI] rechazo_staff app=%s por=%s motivo=%s rol=%s",
        application_id, handled_by, motivo, retiro,
    )
    return {"rol": retiro}


async def al_cerrar_por_administrador(application_id, config, bot=None,
                                      handled_by=None):
    """Cierre explícito confirmado por un administrador real."""
    app = db.obtener_aplicacion_por_id(application_id)
    if not app:
        return {"error": "aplicacion_no_encontrada"}
    member = None
    if bot is not None:
        guild = bot.get_guild(int(app.get("guild_id") or 0))
        if guild is not None:
            member = guild.get_member(int(app.get("user_id") or 0))
    retiro = await actions.retirar_rol_temporal(
        member, config, "Cierre explícito por administrador"
    )
    db.archivar_aplicacion(
        application_id,
        purge_days=int(config.get("retention_days", 7)),
        verdict=app.get("verdict") or "CERRADO_ADMIN",
    )
    logger.info(
        "[AI] cierre_admin app=%s por=%s rol=%s",
        application_id, handled_by, retiro,
    )
    return {"rol": retiro}


def session_estado(session):
    return getattr(session, "estado", "") or ""
