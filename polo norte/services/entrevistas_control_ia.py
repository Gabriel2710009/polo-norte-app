"""Interpretación de órdenes de entrevistas por lenguaje natural.

La IA solo propone una orden estructurada; el backend la valida, acota y
ejecuta. Ninguna fecha ni acción que devuelva el modelo se aplica sin pasar
por `validar_orden`.
"""

from __future__ import annotations

import logging
import re
import unicodedata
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


# --- Red determinista -------------------------------------------------------
# Para frases claras no dependemos del humor del modelo. La IA sigue siendo
# la que decide cuando el texto es ambiguo.

_NUMEROS = {
    "un": 1, "una": 1, "uno": 1, "dos": 2, "tres": 3, "cuatro": 4,
    "cinco": 5, "seis": 6, "siete": 7, "ocho": 8, "nueve": 9, "diez": 10,
    "once": 11, "doce": 12, "trece": 13, "catorce": 14, "quince": 15,
    "veinte": 20, "treinta": 30,
}

_RE_TEMA = re.compile(r"\b(entrevistas?|postulaciones?)\b")
_RE_CIERRE_IMPERATIVO = re.compile(
    r"\b(cerra|cierra|cerrar|cerremos|pausa|pausar|suspende|suspender)\b"
)
_RE_APERTURA_IMPERATIVO = re.compile(
    r"\b(abri|abre|abrir|reabri|reabrir|habilita|habilitar|activa|activar)\b"
)
_RE_CIERRE_ESTADO = re.compile(r"\b(cerrad[oa]s?|pausad[oa]s?|en pausa)\b")
_RE_APERTURA_ESTADO = re.compile(r"\b(abiert[oa]s?)\b")
_RE_CONSULTA = re.compile(r"\b(como estan|estado|siguen|estan|hay)\b")
_RE_NEGACION = re.compile(r"\bno\s+(?:las\s+)?(?:cierres|cerrar|pauses|pausar)\b")
_RE_DURACION = re.compile(
    r"(?:\ben\b|\bdentro de\b|\bpor\b|\bhasta\b)?\s*"
    r"(\d{1,3}|un|una|uno|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|"
    r"once|doce|trece|catorce|quince|veinte|treinta)\s*"
    r"(dias?|semanas?|horas?|meses?)"
)
_RE_FECHA = re.compile(r"\b(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4})\b")


def _normalizar(texto: str) -> str:
    sin_tildes = unicodedata.normalize("NFKD", texto or "")
    sin_tildes = "".join(c for c in sin_tildes if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", sin_tildes.lower()).strip()


def _fin_del_dia(ahora: datetime, dias: int) -> datetime:
    objetivo = (ahora + timedelta(days=dias)).astimezone(ZONA_HORARIA)
    fin = objetivo.replace(hour=23, minute=59, second=59, microsecond=0)
    return min(fin.astimezone(timezone.utc), ahora + timedelta(days=MAX_DIAS))


def _hasta_del_texto(texto: str, ahora: datetime) -> datetime | None:
    if re.search(r"\bpasado manana\b", texto):
        return _fin_del_dia(ahora, 2)
    if re.search(r"\bmanana\b", texto):
        return _fin_del_dia(ahora, 1)
    match = _RE_DURACION.search(texto)
    if match:
        bruto, unidad = match.group(1), match.group(2)
        cantidad = int(bruto) if bruto.isdigit() else _NUMEROS.get(bruto, 0)
        if cantidad > 0:
            if unidad.startswith("dia"):
                delta = timedelta(days=cantidad)
            elif unidad.startswith("semana"):
                delta = timedelta(weeks=cantidad)
            elif unidad.startswith("hora"):
                delta = timedelta(hours=cantidad)
            else:
                delta = timedelta(days=30 * cantidad)
            return min(ahora + delta, ahora + timedelta(days=MAX_DIAS))
    match = _RE_FECHA.search(texto)
    if match:
        return _parsear_fecha(match.group(1), ahora)
    return None


def interpretar_local(texto: str, ahora: datetime | None = None) -> dict | None:
    """Interpreta frases claras sin IA. None si no está seguro."""
    ahora = ahora or _ahora()
    normalizado = _normalizar(texto)
    if not normalizado or not _RE_TEMA.search(normalizado):
        return None
    if _RE_NEGACION.search(normalizado):
        return None

    es_pregunta = "?" in texto or "¿" in texto
    cierra_orden = bool(_RE_CIERRE_IMPERATIVO.search(normalizado))
    abre_orden = bool(_RE_APERTURA_IMPERATIVO.search(normalizado))
    cierra_estado = bool(_RE_CIERRE_ESTADO.search(normalizado))
    abre_estado = bool(_RE_APERTURA_ESTADO.search(normalizado))

    if cierra_orden or (cierra_estado and not es_pregunta):
        accion = "cerrar"
    elif abre_orden or (abre_estado and not es_pregunta):
        accion = "abrir"
    elif es_pregunta or _RE_CONSULTA.search(normalizado):
        accion = "consultar"
    else:
        return None

    return {
        "accion": accion,
        "hasta": _hasta_del_texto(normalizado, ahora) if accion == "cerrar" else None,
        "motivo": "",
        "reply": "",
    }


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
        "- Aunque el admin lo diga como afirmación y no como orden, si dice "
        "que las entrevistas están cerradas (o abiertas), aplicá esa acción: "
        "«Las postulaciones están cerradas hasta mañana» → cerrar, dias 1.\n"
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
            if orden["accion"] in ("ninguna", "consultar"):
                local = interpretar_local(texto, ahora)
                if local is not None and local["accion"] in ("cerrar", "abrir"):
                    logger.info(
                        "Orden corregida por la red determinista: ia=%s local=%s",
                        orden["accion"], local["accion"],
                    )
                    orden = local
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
    local = interpretar_local(texto, ahora)
    if local is not None:
        logger.info("Orden interpretada sin IA: accion=%s", local["accion"])
        return {"ok": True, "orden": local, "error": None}
    return {"ok": False, "orden": None, "error": ultimo_error}
