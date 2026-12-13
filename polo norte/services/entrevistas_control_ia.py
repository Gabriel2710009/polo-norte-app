"""Interpretación de órdenes de entrevistas por lenguaje natural.

La IA solo propone una orden estructurada; el backend la valida, acota y
ejecuta. Ninguna fecha ni acción que devuelva el modelo se aplica sin pasar
por `validar_orden`.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from services.ai_applications import provider

logger = logging.getLogger("EntrevistasControlIA")

ACCIONES = ("cerrar", "abrir", "consultar", "ninguna")

# Techo de seguridad para un cierre por tiempo: un año.
MAX_DIAS = 365


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def _entero(valor) -> int:
    try:
        numero = int(float(valor))
    except (TypeError, ValueError):
        return 0
    return max(0, numero)


def _parsear_fecha(valor, ahora: datetime) -> datetime | None:
    if valor is None or valor == "":
        return None
    if isinstance(valor, datetime):
        fecha = valor
    else:
        texto = str(valor).strip()
        if not texto:
            return None
        try:
            fecha = datetime.fromisoformat(texto.replace("Z", "+00:00"))
        except ValueError:
            try:
                fecha = datetime.strptime(texto, "%Y-%m-%d")
            except ValueError:
                return None
    if fecha.tzinfo is None:
        fecha = fecha.replace(tzinfo=timezone.utc)
    fecha = fecha.astimezone(timezone.utc)
    if fecha <= ahora:
        return None
    return min(fecha, ahora + timedelta(days=MAX_DIAS))


def calcular_hasta(datos: dict, ahora: datetime) -> datetime | None:
    """Fecha de reapertura propuesta, acotada a un año. None = sin plazo."""
    fecha = _parsear_fecha(datos.get("hasta_fecha"), ahora)
    if fecha is not None:
        return fecha
    delta = timedelta(
        days=_entero(datos.get("dias")),
        hours=_entero(datos.get("horas")),
        minutes=_entero(datos.get("minutos")),
    )
    if delta <= timedelta(0):
        return None
    if delta > timedelta(days=MAX_DIAS):
        delta = timedelta(days=MAX_DIAS)
    return ahora + delta


def validar_orden(datos, ahora: datetime | None = None) -> dict:
    """Normaliza la propuesta del modelo. Nunca confía en sus valores crudos."""
    ahora = ahora or _ahora()
    salida = {"accion": "ninguna", "hasta": None, "motivo": "", "reply": ""}
    if not isinstance(datos, dict):
        return salida

    accion = str(datos.get("accion") or "").strip().lower()
    salida["accion"] = accion if accion in ACCIONES else "ninguna"
    if salida["accion"] == "cerrar":
        salida["hasta"] = calcular_hasta(datos, ahora)
    salida["motivo"] = str(datos.get("motivo") or "").strip()[:200]

    reply = datos.get("reply")
    if isinstance(reply, str):
        salida["reply"] = reply.strip()[:500]
    return salida


def _system_prompt(ahora: datetime) -> str:
    return (
        "Sos el asistente de administración de entrevistas de un servidor de "
        "Discord. Recibís un mensaje de un administrador y el estado actual, "
        "y tenés que devolver SOLO un objeto JSON con esta forma:\n"
        '{"accion": "cerrar" | "abrir" | "consultar" | "ninguna", '
        '"dias": 0, "horas": 0, "minutos": 0, "hasta_fecha": null, '
        '"motivo": "", "reply": "respuesta breve y natural"}\n\n'
        "Reglas:\n"
        "- «cerrá las entrevistas 7 días» → accion cerrar, dias 7.\n"
        "- «cerradas hasta el 20/12» → accion cerrar y hasta_fecha en formato "
        "YYYY-MM-DD si la fecha es clara.\n"
        "- «cerradas» sin plazo → accion cerrar con dias 0 (hasta que se "
        "vuelvan a abrir).\n"
        "- «abrí las entrevistas» → accion abrir.\n"
        "- «¿cómo están las entrevistas?» → accion consultar.\n"
        "- Si el mensaje no habla de entrevistas o no se entiende → accion "
        "ninguna y pedí una aclaración corta en reply.\n"
        "- No inventes fechas ni duraciones: si no están claras, usá 0.\n"
        f"- Fecha y hora actual (UTC): {ahora.isoformat()}.\n"
        "Respondé en español rioplatense, breve."
    )


def construir_payload(texto: str, estado: dict, ahora: datetime) -> dict:
    efectivo = dict(estado or {})
    hasta = efectivo.get("hasta")
    return {
        "ahora": ahora.isoformat(),
        "mensaje_admin": (texto or "")[:1500],
        "estado_entrevistas": {
            "abiertas": bool(efectivo.get("abiertas", True)),
            "hasta": hasta.isoformat() if isinstance(hasta, datetime) else None,
        },
    }


async def interpretar(
    texto: str,
    estado: dict,
    config: dict,
    ahora: datetime | None = None,
) -> dict:
    """Pide a la IA una orden estructurada. Devuelve {"ok", "orden", "error"}."""
    ahora = ahora or _ahora()
    if not provider.disponible(config):
        return {"ok": False, "orden": None, "error": "PROVEEDOR_NO_DISPONIBLE"}
    try:
        respuesta = await provider.chat(
            construir_payload(texto, estado, ahora),
            config,
            _system_prompt(ahora),
        )
    except Exception as e:
        logger.warning("Error interpretando orden de entrevistas: %s", e)
        return {"ok": False, "orden": None, "error": str(e)}
    if not respuesta.get("ok"):
        return {
            "ok": False,
            "orden": None,
            "error": respuesta.get("error") or "IA_NO_DISPONIBLE",
        }
    orden = validar_orden(respuesta.get("data"), ahora)
    logger.info(
        "Orden de entrevistas interpretada: accion=%s hasta=%s",
        orden["accion"], orden["hasta"],
    )
    return {"ok": True, "orden": orden, "error": None}
