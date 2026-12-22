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
from zoneinfo import ZoneInfo

from services.ai_applications import provider

logger = logging.getLogger("EntrevistasControlIA")

ACCIONES = ("cerrar", "abrir", "consultar", "ninguna")

# Techo de seguridad para un cierre por tiempo: un año.
MAX_DIAS = 365

# Argentina no aplica horario de verano: una fecha sin hora vence al inicio
# de ese día local, no a medianoche UTC.
ZONA_HORARIA = timezone(timedelta(hours=-3))
# Si el admin aclara "hora española", se respeta Europe/Madrid (con CET/CEST).
try:
    ZONA_ESPANA = ZoneInfo("Europe/Madrid")
except Exception:  # sin base horaria IANA: se usa CET fijo
    ZONA_ESPANA = timezone(timedelta(hours=1))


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
            # Fecha sin hora: el día empieza a las 00:00 local.
            fecha = fecha.replace(
                hour=0, minute=0, second=0, tzinfo=ZONA_HORARIA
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

_RE_APERTURA_FUTURA = re.compile(
    r"\b(abriran|abrira|abriremos|abren|reabren|reabriran|reabrira|vuelven|"
    r"vuelve|se abre|estaran abiertas|van a abrir)\b"
)
_RE_TEMA = re.compile(r"\b(entrevista|postulacion)")
_RE_TICKETS = re.compile(r"\btickets?\b")
_RE_CUPOS = re.compile(r"\b(cupos?|vacantes?)\b")
_RE_CONDICIONAL = re.compile(
    r"\bcuando\s+(?:estan|esten|se abran|abran|haya)\b"
)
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
_RE_NEGACION_APERTURA = re.compile(
    r"\bno\s+(?:abran|abrir|habiliten|activen|reabran)\b"
)
_RE_DURACION = re.compile(
    r"(?:\ben\b|\bdentro de\b|\bpor\b|\bhasta\b)?\s*"
    r"(\d{1,3}|un|una|uno|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|"
    r"once|doce|trece|catorce|quince|veinte|treinta)\s*"
    r"(dias?|semanas?|horas?|meses?)"
)


def _normalizar(texto: str) -> str:
    sin_tildes = unicodedata.normalize("NFKD", texto or "")
    sin_tildes = "".join(c for c in sin_tildes if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", sin_tildes.lower()).strip()


_MESES = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5,
    "junio": 6, "julio": 7, "agosto": 8, "septiembre": 9, "setiembre": 9,
    "octubre": 10, "noviembre": 11, "diciembre": 12,
}
_DIAS_SEMANA = {
    "lunes": 0, "martes": 1, "miercoles": 2, "jueves": 3,
    "viernes": 4, "sabado": 5, "domingo": 6,
}
_RE_ZONA_ESPANA = re.compile(
    r"\b(hora (?:espanola|de espana)|espana|madrid|cet|cest)\b"
)
_RE_HORA = re.compile(
    r"\b(?:a las|alas|las)\s+(\d{1,2})(?::(\d{2}))?\b"
    r"|\b(\d{1,2}):(\d{2})\b"
    r"|\b(\d{1,2})\s*(?:hs?|horas?)\b"
)


def _hora_del_texto(texto: str) -> tuple[int | None, int]:
    for match in _RE_HORA.finditer(texto):
        h1, m1, h2, m2, h3 = match.groups()
        if h1 is not None:
            hora, minuto = int(h1), int(m1 or 0)
        elif h2 is not None:
            hora, minuto = int(h2), int(m2)
        else:
            hora, minuto = int(h3), 0
        if 0 <= hora <= 23 and 0 <= minuto <= 59:
            return hora, minuto
    return None, 0


def _zona_y_hora(texto: str):
    zona = ZONA_ESPANA if _RE_ZONA_ESPANA.search(texto) else ZONA_HORARIA
    hora, minuto = _hora_del_texto(texto)
    return zona, hora, minuto


def _inicio_del_dia(ahora: datetime, dias: int, texto: str = "") -> datetime:
    zona, hora, minuto = _zona_y_hora(texto)
    objetivo = (ahora + timedelta(days=dias)).astimezone(zona)
    inicio = objetivo.replace(
        hour=hora or 0, minute=minuto, second=0, microsecond=0
    )
    return min(inicio.astimezone(timezone.utc), ahora + timedelta(days=MAX_DIAS))


def _fecha_del_texto(texto: str, ahora: datetime) -> datetime | None:
    """Resuelve '14 de diciembre', '14/12', 'lunes'... al inicio de ese día."""
    zona, hora, minuto = _zona_y_hora(texto)
    ahora_local = ahora.astimezone(zona)
    anio = ahora_local.year
    fecha = None

    match = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", texto)
    if match:
        try:
            fecha = datetime(
                int(match.group(1)), int(match.group(2)), int(match.group(3)),
                tzinfo=zona,
            )
        except ValueError:
            fecha = None
    if fecha is None:
        match = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", texto)
        if match:
            dia, mes = int(match.group(1)), int(match.group(2))
            bruto_anio = match.group(3)
            if bruto_anio:
                anio = int(bruto_anio) + (2000 if len(bruto_anio) == 2 else 0)
            try:
                fecha = datetime(anio, mes, dia, tzinfo=zona)
            except ValueError:
                fecha = None
    if fecha is None:
        match = re.search(
            r"\b(\d{1,2})\s+de\s+([a-z]+)(?:\s+de\s+(\d{4}))?", texto
        )
        if match and match.group(2) in _MESES:
            anio = int(match.group(3)) if match.group(3) else anio
            try:
                fecha = datetime(
                    anio, _MESES[match.group(2)], int(match.group(1)),
                    tzinfo=zona,
                )
            except ValueError:
                fecha = None
    if fecha is None:
        for nombre, indice in _DIAS_SEMANA.items():
            if re.search(rf"\b{nombre}\b", texto):
                dias = (indice - ahora_local.weekday()) % 7
                if dias == 0:
                    dias = 7
                objetivo = ahora_local + timedelta(days=dias)
                fecha = objetivo.replace(
                    hour=0, minute=0, second=0, microsecond=0
                )
                break

    if fecha is None:
        return None
    fecha = fecha.replace(
        hour=hora or 0, minute=minuto, second=0, microsecond=0
    )
    if fecha <= ahora and not re.search(r"\b\d{4}\b", texto):
        try:
            fecha = fecha.replace(year=fecha.year + 1)
        except ValueError:
            fecha = fecha + timedelta(days=365)
    if fecha <= ahora:
        return None
    return min(fecha.astimezone(timezone.utc), ahora + timedelta(days=MAX_DIAS))


def _hasta_del_texto(texto: str, ahora: datetime) -> datetime | None:
    if re.search(r"\bpasado manana\b", texto):
        return _inicio_del_dia(ahora, 2, texto)
    if re.search(r"\bmanana\b", texto):
        return _inicio_del_dia(ahora, 1, texto)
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
    return _fecha_del_texto(texto, ahora)


def interpretar_local(
    texto: str,
    ahora: datetime | None = None,
    contexto_anuncios: bool = False,
) -> dict | None:
    """Interpreta frases claras sin IA. None si no está seguro."""
    ahora = ahora or _ahora()
    normalizado = _normalizar(texto)
    if not normalizado:
        return None
    tema = _RE_TEMA.search(normalizado)
    if not tema and contexto_anuncios:
        tema = _RE_TICKETS.search(normalizado) or _RE_CUPOS.search(normalizado)
    if not tema:
        return None
    if _RE_CONDICIONAL.search(normalizado):
        return None
    if _RE_NEGACION.search(normalizado):
        return None
    if _RE_NEGACION_APERTURA.search(normalizado):
        return {
            "accion": "cerrar",
            "hasta": _hasta_del_texto(normalizado, ahora),
            "motivo": "",
            "reply": "",
        }

    es_pregunta = "?" in texto or "¿" in texto
    cierra_orden = bool(_RE_CIERRE_IMPERATIVO.search(normalizado))
    abre_orden = bool(_RE_APERTURA_IMPERATIVO.search(normalizado))
    cierra_estado = bool(_RE_CIERRE_ESTADO.search(normalizado))
    abre_estado = bool(_RE_APERTURA_ESTADO.search(normalizado))

    if cierra_orden or (cierra_estado and not es_pregunta):
        accion = "cerrar"
    elif _RE_APERTURA_FUTURA.search(normalizado):
        fecha = _hasta_del_texto(normalizado, ahora)
        if fecha is not None:
            # "Abrirán el lunes" = cerradas hasta el inicio del lunes.
            return {
                "accion": "cerrar", "hasta": fecha, "motivo": "", "reply": "",
            }
        accion = "abrir"
    elif abre_orden or (abre_estado and not es_pregunta):
        accion = "abrir"
    elif contexto_anuncios and _RE_CUPOS.search(normalizado):
        # En el canal de anuncios "cupos/vacantes" significa que hay lugar.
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
        "- Si dice cuándo VAN A ABRIR, dejalo cerrado hasta ese momento: "
        "«Las postulaciones abrirán el lunes 14 de diciembre» → cerrar con "
        "hasta_fecha \"2026-12-14\".\n"
        "- Una fecha sin hora es el INICIO de ese día (00:00 de Argentina), "
        "nunca el final: el lunes 14 a las 23:59 ya sería martes 15.\n"
        "- Por defecto usá hora de Argentina (UTC-3). Si el admin aclara "
        "«hora española», Madrid, CET o CEST, usá Europe/Madrid.\n"
        "- Si da una hora («a las 20:00»), respetala en hasta_fecha con hora "
        "y offset, por ejemplo \"2026-12-14T20:00:00+01:00\".\n"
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
    contexto_anuncios: bool = False,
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
            # Para frases claras manda la red determinista: el modelo no
            # puede invertir un cierre explícito o un "no abran".
            local = interpretar_local(texto, ahora, contexto_anuncios)
            if local is not None and local["accion"] in ("cerrar", "abrir"):
                if orden["accion"] != local["accion"]:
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
    local = interpretar_local(texto, ahora, contexto_anuncios)
    if local is not None:
        logger.info("Orden interpretada sin IA: accion=%s", local["accion"])
        return {"ok": True, "orden": local, "error": None}
    return {"ok": False, "orden": None, "error": ultimo_error}
