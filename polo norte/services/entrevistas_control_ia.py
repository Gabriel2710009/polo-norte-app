"""Interpretación de órdenes de entrevistas por lenguaje natural.

La IA solo propone una orden estructurada; el backend la valida, acota y
ejecuta. Ninguna fecha ni acción que devuelva el modelo se aplica sin pasar
por `validar_orden`.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

from services.ai_applications import provider

logger = logging.getLogger("EntrevistasControlIA")

ACCIONES = ("cerrar", "abrir", "consultar", "ninguna")

# Techo de seguridad para un cierre por tiempo: un año.
MAX_DIAS = 365

# Argentina no aplica horario de verano: una fecha sin hora vence al final
# de ese día local, no a medianoche UTC.
ZONA_HORARIA = timezone(timedelta(hours=-3))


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
        solo_fecha = bool(
            re.fullmatch(r"\d{4}-\d{2}-\d{2}", texto)
            or re.fullmatch(r"\d{2}/\d{2}/\d{4}", texto)
        )
        if solo_fecha:
            fecha = None
            for formato in ("%Y-%m-%d", "%d/%m/%Y"):
                try:
                    fecha = datetime.strptime(texto, formato)
                    break
                except ValueError:
                    continue
            if fecha is None:
                return None
            # Fecha sin hora: vale hasta el final de ese día local.
            fecha = fecha.replace(
                hour=23, minute=59, second=59, tzinfo=ZONA_HORARIA
            )
        else:
            try:
                fecha = datetime.fromisoformat(texto.replace("Z", "+00:00"))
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
        "y tenés que devolver SOLO un objeto JSON (sin texto extra) con esta "
        "forma exacta:\n"
        '{"accion": "cerrar" | "abrir" | "consultar" | "ninguna", '
        '"dias": 0, "horas": 0, "minutos": 0, "hasta_fecha": null, '
        '"motivo": "", "reply": "respuesta breve y natural"}\n\n'
        "Reglas:\n"
        "- Siempre incluí reply, aunque sea una frase corta.\n"
        "- En este servidor «postulaciones» significa lo mismo que "
        "«entrevistas».\n"
        "- Para plazos relativos usá dias/horas/minutos, NUNCA hasta_fecha: "
        "«mañana» = 1 día, «pasado mañana» = 2 días, «una semana» = 7 días, "
        "«en 24 horas» = 24 horas.\n"
        "- hasta_fecha solo para fechas explícitas del calendario "
        "(«hasta el 20/12» → \"2026-12-20\").\n"
        "- «cerrá las entrevistas» sin plazo → accion cerrar con dias 0.\n"
        "- «abrí las entrevistas» → accion abrir.\n"
        "- «¿cómo están las entrevistas?» → accion consultar.\n"
        "- Si no habla de entrevistas o no se entiende → accion ninguna y "
        "pedí una aclaración corta en reply.\n"
        "- No inventes fechas ni duraciones que el mensaje no diga.\n"
        f"- Fecha y hora actual (UTC): {ahora.isoformat()}. "
        "La gente del servidor usa horario de Argentina (UTC-3).\n"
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
    payload = construir_payload(texto, estado, ahora)
    prompt = _system_prompt(ahora)
    ultimo_error = None
    # El modelo chico a veces devuelve JSON incompleto: un reintento extra.
    for intento in range(2):
        try:
            respuesta = await provider.chat_json(
                payload, config, prompt, max_tokens=500, dificultad="media",
            )
        except Exception as e:
            logger.warning("Error interpretando orden de entrevistas: %s", e)
            return {"ok": False, "orden": None, "error": str(e)}
        if respuesta.get("ok"):
            orden = validar_orden(respuesta.get("data"), ahora)
            logger.info(
                "Orden de entrevistas interpretada: accion=%s hasta=%s",
                orden["accion"], orden["hasta"],
            )
            return {"ok": True, "orden": orden, "error": None}
        ultimo_error = respuesta.get("error") or "IA_NO_DISPONIBLE"
        logger.warning(
            "Interpretación de orden falló (intento %s/2): %s",
            intento + 1, ultimo_error,
        )
    return {"ok": False, "orden": None, "error": ultimo_error}
