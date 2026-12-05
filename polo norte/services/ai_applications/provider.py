"""Adaptador al proveedor NVIDIA NIM (OpenAI-compatible).

Este módulo solo construye la petición y valida la respuesta. Nunca toma
decisiones de negocio ni ejecuta acciones. Si no hay credenciales, el
proveedor no está disponible y se usa el fallback determinista.
"""

import asyncio
import json
import logging
import os
from datetime import date
from urllib import error as urllib_error
from urllib import request as urllib_request

from services.ai_applications import prompts
from services.ai_applications.extraction import validar_resultado

logger = logging.getLogger("AIApplicationsProvider")

_uso = {"dia": None, "llamadas": 0, "tokens": 0}


class ProviderError(Exception):
    pass


def _controlar_presupuesto(config):
    hoy = date.today().isoformat()
    if _uso["dia"] != hoy:
        _uso.update(dia=hoy, llamadas=0, tokens=0)
    limite = int(config.get("daily_call_budget", 200))
    if _uso["llamadas"] >= limite:
        raise ProviderError("PRESUPUESTO_DIARIO_AGOTADO")


def api_key():
    return (os.getenv("NVIDIA_API_KEY") or "").strip()


def disponible(config):
    """Comprueba configuración sin hacer llamadas de red."""
    return bool(api_key() and config.get("model") and config.get("nvidia_endpoint"))


def _extraer_json(texto):
    if not isinstance(texto, str):
        raise ProviderError("RESPUESTA_NO_TEXTO")
    inicio = texto.find("{")
    fin = texto.rfind("}")
    if inicio < 0 or fin <= inicio:
        raise ProviderError("RESPUESTA_SIN_JSON")
    return json.loads(texto[inicio:fin + 1])


def _peticion(req, timeout):
    """Llamada HTTP bloqueante, ejecutada en un hilo aparte."""
    with urllib_request.urlopen(req, timeout=timeout) as respuesta:
        return json.loads(respuesta.read().decode("utf-8"))


async def analyze(payload, config, system_prompt=None):
    """Devuelve {"ok": bool, "data": dict|None, "error": str|None}."""
    if not disponible(config):
        return {"ok": False, "data": None, "error": "PROVEEDOR_NO_DISPONIBLE"}

    try:
        _controlar_presupuesto(config)
    except ProviderError as e:
        return {"ok": False, "data": None, "error": str(e)}
    url = f"{str(config['nvidia_endpoint']).rstrip('/')}/chat/completions"
    cuerpo = {
        "model": config["model"],
        "messages": [
            {"role": "system", "content": system_prompt or prompts.SYSTEM_PROMPT},
            {"role": "user", "content": prompts.serializar(payload)},
        ],
        "temperature": 0,
        "max_tokens": int(config.get("max_output_tokens", 700)),
        "response_format": {"type": "json_object"},
    }
    datos = json.dumps(cuerpo, ensure_ascii=False).encode("utf-8")
    cabeceras = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key()}",
    }
    intentos = max(0, int(config.get("max_retries", 2)))
    timeout = float(config.get("request_timeout_seconds", 20))
    ultimo = None

    for intento in range(intentos + 1):
        _uso["llamadas"] += 1
        try:
            req = urllib_request.Request(url, data=datos, headers=cabeceras, method="POST")
            crudo = await asyncio.to_thread(_peticion, req, timeout)
            mensaje = crudo["choices"][0]["message"]
            contenido = mensaje.get("content")
            if contenido is None:
                contenido = mensaje.get("reasoning_content") or mensaje.get("reasoning")
            if isinstance(contenido, list):
                contenido = "".join(
                    parte.get("text", "") if isinstance(parte, dict) else str(parte)
                    for parte in contenido
                )
            elif isinstance(contenido, dict):
                contenido = json.dumps(contenido, ensure_ascii=False)
            resultado = _extraer_json(contenido)
            valido, error = validar_resultado(resultado)
            if not valido:
                raise ProviderError(f"SCHEMA_INVALIDO: {error}")
            tokens = (crudo.get("usage") or {}).get("total_tokens", 0)
            _uso["tokens"] += int(tokens or 0)
            logger.info(
                "[AI] respuesta_recibida model=%s intento=%s tokens=%s",
                config["model"], intento + 1, tokens,
            )
            return {"ok": True, "data": resultado, "error": None}
        except urllib_error.HTTPError as e:
            ultimo = f"HTTP_{e.code}"
            if e.code not in (429, 500, 502, 503, 504) or intento == intentos:
                break
            await asyncio.sleep(min(2 ** intento, 8))
        except Exception as e:
            ultimo = str(e)
            if intento == intentos:
                break
            await asyncio.sleep(min(2 ** intento, 8))

    logger.warning("[AI] proveedor_no_disponible error=%s", ultimo)
    return {"ok": False, "data": None, "error": ultimo or "ERROR_DESCONOCIDO"}


def uso():
    return dict(_uso)
