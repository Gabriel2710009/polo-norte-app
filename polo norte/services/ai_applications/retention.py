"""Retención, purga y reconciliación tras reinicios.

Mantiene el historial mientras la postulación está activa. Al archivar,
conserva la auditoría mínima y elimina los cuerpos completos a los 7 días.
La expiración o pérdida de la sesión oral deriva a revisión humana; nunca
retira el rol temporal.
"""

import asyncio
import logging

from database import ai_applications_db as db
from services.ai_applications import notifications

logger = logging.getLogger("AIApplicationsRetention")


def purgar_vencidas():
    total = 0
    for application_id in db.listar_para_purgar():
        try:
            purgados = db.purgar_conversacion(application_id)
            total += purgados
            logger.info(
                "[AI] conversacion_purgada app=%s eventos=%s",
                application_id, purgados,
            )
        except Exception as e:
            logger.warning("[AI] error_purgando app=%s error=%s", application_id, e)
    return total


async def reconcile(bot=None, config=None):
    """Deriva a revisión humana losing/expired, sin tocar roles."""
    config = config or {}
    revisadas = 0
    for app in db.listar_activas():
        if app.get("state") in ("BLOQUEADO", "HUMAN_REVIEW", "ARCHIVADO"):
            continue
        if app.get("verdict") != "APPROVED":
            continue
        revisadas += 1
        user_id = app.get("user_id")
        estado = None
        try:
            from database import entrevistas_db
            sesion = entrevistas_db.recuperar_sesion_entrevista(str(user_id))
            estado = (sesion or {}).get("estado")
        except Exception as e:
            logger.debug("[AI] sesion_no_consultable user=%s error=%s", user_id, e)

        if estado in (None, "EXPIRADA"):
            db.actualizar_aplicacion(
                app["id"], state="HUMAN_REVIEW",
                blocked_reason="sesion_oral_expirada_o_ausente",
            )
            logger.info(
                "[AI] revision_humana_por_sesion app=%s estado=%s",
                app["id"], estado,
            )
            await notifications.notificar_supervisor(
                bot, config, app["id"],
                notifications.embed_decision(
                    app["id"],
                    {
                        "verdict": "HUMAN_REVIEW",
                        "reasons": [
                            "La entrevista oral expiró o no se pudo localizar; "
                            "el rol temporal NO fue retirado"
                        ],
                    },
                    app.get("channel_id"),
                ),
            )
    return revisadas


async def loop_periodico(bot, config, stop_event):
    """Tareas de fondo: purga diaria y reconciliación periódica."""
    minutos = max(5, int(config.get("reconcile_interval_minutes", 60)))
    while not stop_event.is_set():
        try:
            await reconcile(bot, config)
            purgar_vencidas()
        except Exception as e:
            logger.warning("[AI] error en tarea periódica: %s", e)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=minutos * 60)
        except asyncio.TimeoutError:
            continue
