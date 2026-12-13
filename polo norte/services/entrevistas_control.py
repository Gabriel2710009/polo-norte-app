"""Estado global de apertura/cierre de entrevistas.

Esta etapa solo guarda, calcula y presenta el estado. La interpretación de
órdenes naturales y los listeners de Discord llegan en etapas posteriores.
El backend siempre valida y persiste; nada de lo que diga un modelo se
ejecuta por sí solo.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

from database import config_db

logger = logging.getLogger("EntrevistasControl")

CLAVE_ESTADO = "entrevistas_control"

# Canales del flujo de entrevistas.
# Los postulantes abren sus tickets de postulación acá:
CANAL_TICKETS_POSTULACION_ID = 1307603406596214804
CANAL_ANUNCIOS_ENTREVISTAS_ID = 1392047117010473073


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def _parsear_fecha(valor) -> datetime | None:
    """Acepta datetime, ISO-8601 (con Z) o fecha simple. Normaliza a UTC."""
    if valor is None or valor == "":
        return None
    if isinstance(valor, datetime):
        fecha = valor
    elif isinstance(valor, str):
        texto = valor.strip()
        if not texto:
            return None
        try:
            fecha = datetime.fromisoformat(texto.replace("Z", "+00:00"))
        except ValueError:
            try:
                fecha = datetime.strptime(texto, "%Y-%m-%d")
            except ValueError:
                return None
    else:
        return None
    if fecha.tzinfo is None:
        fecha = fecha.replace(tzinfo=timezone.utc)
    return fecha.astimezone(timezone.utc)


def estado_por_defecto() -> dict:
    return {
        "abiertas": True,
        "hasta": None,
        "motivo": "",
        "actualizado_por": "",
        "actualizado_en": None,
    }


def normalizar_estado(datos) -> dict:
    """Convierte lo persistido (dict o JSON) a un estado tipado y seguro."""
    base = estado_por_defecto()
    if isinstance(datos, str):
        try:
            datos = json.loads(datos)
        except (TypeError, ValueError):
            datos = None
    if not isinstance(datos, dict):
        return base

    abiertas = datos.get("abiertas")
    if isinstance(abiertas, bool):
        base["abiertas"] = abiertas
    base["hasta"] = _parsear_fecha(datos.get("hasta"))
    base["motivo"] = str(datos.get("motivo") or "")
    base["actualizado_por"] = str(datos.get("actualizado_por") or "")
    base["actualizado_en"] = _parsear_fecha(datos.get("actualizado_en"))
    return base


def estado_efectivo(estado, ahora: datetime | None = None) -> dict:
    """Estado real teniendo en cuenta el vencimiento del plazo.

    Un cierre con `hasta` vencido cuenta como abierto, sin depender de que
    el task de reapertura haya corrido todavía.
    """
    normalizado = normalizar_estado(estado)
    ahora = ahora or _ahora()
    efectivo = dict(normalizado)
    vencido = (
        not normalizado["abiertas"]
        and normalizado["hasta"] is not None
        and ahora >= normalizado["hasta"]
    )
    if vencido:
        efectivo["abiertas"] = True
    efectivo["reapertura_automatica"] = vencido
    return efectivo


def necesita_reapertura(estado, ahora: datetime | None = None) -> bool:
    """True si hay que reabrir y persistir (el plazo venció)."""
    return bool(estado_efectivo(estado, ahora).get("reapertura_automatica"))


def hasta_desde_ahora(
    dias: int = 0,
    horas: int = 0,
    minutos: int = 0,
    ahora: datetime | None = None,
) -> datetime:
    ahora = ahora or _ahora()
    return ahora + timedelta(days=dias, hours=horas, minutes=minutos)


def cargar_estado() -> dict:
    try:
        datos = config_db.cargar_global_clave(CLAVE_ESTADO)
    except Exception as e:
        logger.warning("No se pudo cargar el estado de entrevistas: %s", e)
        return estado_por_defecto()
    return normalizar_estado(datos)


def _serializar(estado: dict) -> str:
    datos = {
        "abiertas": bool(estado.get("abiertas")),
        "hasta": (
            estado["hasta"].isoformat()
            if isinstance(estado.get("hasta"), datetime)
            else None
        ),
        "motivo": estado.get("motivo") or "",
        "actualizado_por": estado.get("actualizado_por") or "",
        "actualizado_en": (
            estado["actualizado_en"].isoformat()
            if isinstance(estado.get("actualizado_en"), datetime)
            else None
        ),
    }
    return json.dumps(datos, ensure_ascii=False)


def guardar_estado(
    *,
    abiertas: bool,
    hasta: datetime | None = None,
    motivo: str = "",
    actualizado_por: str = "",
) -> dict:
    estado = {
        "abiertas": abiertas,
        "hasta": hasta if abiertas is False else None,
        "motivo": motivo or "",
        "actualizado_por": actualizado_por or "",
        "actualizado_en": _ahora(),
    }
    try:
        config_db.guardar_global_clave(CLAVE_ESTADO, _serializar(estado))
    except Exception as e:
        logger.error("No se pudo guardar el estado de entrevistas: %s", e)
        raise
    _actualizar_cache(estado)
    logger.info(
        "Estado de entrevistas actualizado: abiertas=%s hasta=%s por=%s",
        abiertas, estado["hasta"], actualizado_por or "?",
    )
    return estado


def cerrar_entrevistas(
    hasta: datetime | None = None,
    motivo: str = "",
    actualizado_por: str = "",
) -> dict:
    return guardar_estado(
        abiertas=False,
        hasta=hasta,
        motivo=motivo,
        actualizado_por=actualizado_por,
    )


def abrir_entrevistas(actualizado_por: str = "") -> dict:
    return guardar_estado(abiertas=True, actualizado_por=actualizado_por)


# --- Caché en memoria -------------------------------------------------------
# El pipeline de tickets consulta este caché en cada mensaje para no pegarle
# a la DB. Se refresca al arrancar, al guardar una orden y en la reapertura
# automática. Arranca abierto para que un fallo de lectura nunca cierre todo.

_cache_estado: dict = estado_por_defecto()


def estado_actual() -> dict:
    return dict(_cache_estado)


def refrescar_cache() -> dict:
    global _cache_estado
    _cache_estado = cargar_estado()
    return dict(_cache_estado)


def _actualizar_cache(estado: dict):
    global _cache_estado
    _cache_estado = normalizar_estado(estado)



def _timestamp_discord(fecha: datetime) -> str:
    return f"<t:{int(fecha.timestamp())}:f>"


def mensaje_cierre(estado) -> str:
    """Aviso público de cierre: natural y motivador, sin 'indefinido'."""
    efectivo = estado_efectivo(estado)
    hasta = efectivo.get("hasta")
    if hasta is not None:
        cuando = f"Volvemos a abrir el {_timestamp_discord(hasta)}."
    else:
        cuando = (
            "Seguimos cerrados hasta que las volvamos a abrir, "
            "y lo vamos a anunciar por acá."
        )
    return (
        "¡Hola! 🙌 Por ahora las entrevistas están en pausa. "
        f"{cuando} "
        "Mientras tanto, andá preparando tus respuestas y leyendo las "
        "normativas: cuando volvamos, te esperamos con las puertas "
        "abiertas 💪"
    )


def mensaje_reapertura() -> str:
    return (
        "¡Volvieron las entrevistas! 🚀 "
        f"Si querés postularte, abrí tu ticket en <#{CANAL_TICKETS_POSTULACION_ID}> "
        "y con gusto te damos una mano. ¡Muchos éxitos!"
    )


def mensaje_estado(estado) -> str:
    """Respuesta pública a '¿cómo están las entrevistas?'."""
    efectivo = estado_efectivo(estado)
    if efectivo["abiertas"]:
        return (
            "¡Buenas! Las entrevistas están abiertas: podés abrir tu ticket en "
            f"<#{CANAL_TICKETS_POSTULACION_ID}>. ¡Te esperamos! 🚀"
        )
    return mensaje_cierre(efectivo)


def confirmacion_cierre(estado) -> str:
    hasta = estado_efectivo(estado).get("hasta")
    if hasta is not None:
        detalle = f"hasta el {_timestamp_discord(hasta)}"
    else:
        detalle = "hasta que las volvamos a abrir"
    return (
        f"Listo, dejo las entrevistas cerradas {detalle}. "
        "Cuando las abra de nuevo, aviso por acá 🙌"
    )


def confirmacion_apertura() -> str:
    return "Listo, las entrevistas quedaron abiertas de nuevo 🚀"
