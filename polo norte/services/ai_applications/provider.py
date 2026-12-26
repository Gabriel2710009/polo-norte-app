"""Adaptador al proveedor NVIDIA NIM (OpenAI-compatible).

Este módulo solo construye la petición y valida la respuesta. Nunca toma
decisiones de negocio ni ejecuta acciones. Si no hay credenciales, el
proveedor no está disponible y se usa el fallback determinista.
"""

import asyncio
import json
import logging
import os
import time
from datetime import date
from urllib import error as urllib_error
from urllib import request as urllib_request

from services.ai_applications import prompts
from services.ai_applications.extraction import validar_resultado

logger = logging.getLogger("AIApplicationsProvider")

_uso = {"dia": None, "llamadas": 0, "tokens": 0}

# Códigos HTTP que sí vale la pena reintentar contra el mismo modelo.
_CODIGOS_REINTENTABLES = (408, 425, 429, 500, 502, 503, 504)

# Un modelo que falla (timeout, 5xx, 400...) se saltea por unos minutos para
# no pagar su timeout en cada llamada.
COOLDOWN_SEGUNDOS = 300
_cooldown: dict[str, float] = {}


def _cuerpo_error_http(error) -> str:
    """Lee el cuerpo del error HTTP: NVIDIA explica ahí el motivo del 400."""
    try:
        crudo = error.read()
        if isinstance(crudo, bytes):
            crudo = crudo.decode("utf-8", "replace")
        return " ".join(str(crudo).split())[:200]
    except Exception:
        return ""


def _marcar_fallo_modelo(modelo: str):
    _cooldown[modelo] = time.monotonic() + COOLDOWN_SEGUNDOS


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


def _normalizar_contenido(mensaje):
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
    return contenido


def _es_timeout(error):
    return isinstance(error, TimeoutError) or "timed out" in str(error).lower()


def _modelo_para(dificultad, config):
    """Modelo según la dificultad de la tarea; cae al principal si no hay ruta."""
    ruta = config.get("model_routing") or {}
    return ruta.get(dificultad) or config.get("model")


def _modelos(config, dificultad="dificil"):
    """Modelo enrutado primero y luego los fallbacks, sin repetir.

    Los modelos en cooldown (fallaron recién) se saltean; si todos lo están,
    se falla rápido sin pagar otro timeout contra cada uno.
    """
    principal = _modelo_para(dificultad, config)
    modelos = []
    for modelo in [principal] + list(config.get("fallback_models") or []):
        if modelo and modelo not in modelos:
            modelos.append(modelo)
    ahora = time.monotonic()
    vigentes = [m for m in modelos if _cooldown.get(m, 0.0) <= ahora]
    for modelo in modelos:
        if modelo not in vigentes:
            logger.warning("[AI] modelo_en_cooldown model=%s", modelo)
    if not vigentes:
        raise ProviderError("MODELOS_EN_COOLDOWN")
    return vigentes


async def _completar(cuerpo, config, dificultad="dificil", validar=None):
    """POST al endpoint con reintentos y fallback de modelos. Devuelve (mensaje, tokens).

    `validar`, si se pasa, recibe el mensaje ya recibido y debe lanzar una
    excepción si el contenido no sirve: en ese caso se pasa al siguiente
    modelo en vez de devolver una respuesta inservible.
    """
    url = f"{str(config['nvidia_endpoint']).rstrip('/')}/chat/completions"
    cabeceras = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key()}",
    }
    intentos = max(0, int(config.get("max_retries", 2)))
    timeout = float(config.get("request_timeout_seconds", 20))
    # El razonamiento previo solo vale en la ruta dificil; en facil/media
    # duplica la latencia y suele volcar el timeout.
    if dificultad != "dificil":
        cuerpo["chat_template_kwargs"] = {"enable_thinking": False}
    ultimo = None
    modelos = _modelos(config, dificultad)
    for indice, modelo in enumerate(modelos):
        cuerpo["model"] = modelo
        datos = json.dumps(cuerpo, ensure_ascii=False).encode("utf-8")
        # Cada modelo agota sus reintentos antes de pasar al siguiente.
        for intento in range(intentos + 1):
            _uso["llamadas"] += 1
            try:
                req = urllib_request.Request(url, data=datos, headers=cabeceras, method="POST")
                crudo = await asyncio.to_thread(_peticion, req, timeout)
                mensaje = crudo["choices"][0]["message"]
                tokens = (crudo.get("usage") or {}).get("total_tokens", 0)
                _uso["tokens"] += int(tokens or 0)
                if validar is not None:
                    try:
                        validar(mensaje)
                    except Exception as e:
                        ultimo = f"CONTENIDO_INVALIDO: {e}"
                        logger.warning(
                            "[AI] respuesta_invalida model=%s intento=%s error=%s",
                            modelo, intento + 1, e,
                        )
                        # El modelo respondió, pero mal: no vale reintentar lo
                        # mismo, se prueba el siguiente modelo.
                        break
                logger.info(
                    "[AI] respuesta_recibida model=%s intento=%s tokens=%s",
                    modelo, intento + 1, tokens,
                )
                return mensaje, tokens
            except urllib_error.HTTPError as e:
                detalle = _cuerpo_error_http(e)
                ultimo = f"HTTP_{e.code}" + (f": {detalle}" if detalle else "")
                if e.code not in _CODIGOS_REINTENTABLES or intento == intentos:
                    break
                await asyncio.sleep(min(2 ** intento, 8))
            except Exception as e:
                ultimo = str(e)
                # Un timeout no se reintenta contra el mismo modelo: se pasa
                # directo al fallback.
                if intento == intentos or _es_timeout(e):
                    break
                await asyncio.sleep(min(2 ** intento, 8))
        _marcar_fallo_modelo(modelo)
        if indice < len(modelos) - 1:
            logger.warning(
                "[AI] modelo_fallido model=%s error=%s; probando fallback",
                modelo, ultimo,
            )
    raise ProviderError(ultimo or "ERROR_DESCONOCIDO")


def _resultado_tool_calls(nativos):
    """Convierte tool_calls nativos al esquema interno del pipeline."""
    llamadas = []
    for llamada in nativos or []:
        funcion = llamada.get("function") or {}
        try:
            args = json.loads(funcion.get("arguments") or "{}")
        except (TypeError, ValueError):
            args = {}
        llamadas.append({
            "name": funcion.get("name"),
            "arguments": args if isinstance(args, dict) else {},
        })
    return {
        "tool_calls": llamadas,
        "reply": None,
        "fields": {
            clave: {"value": None, "evidence": None}
            for clave in prompts.CAMPOS
        },
        "issues": [],
        "questions": [],
        "security_flags": {"injection": False, "insult": False, "details": None},
        "summary": "",
    }


async def analyze(payload, config, system_prompt=None, tools=None):
    """Devuelve {"ok": bool, "data": dict|None, "error": str|None}."""
    if not disponible(config):
        return {"ok": False, "data": None, "error": "PROVEEDOR_NO_DISPONIBLE"}
    try:
        _controlar_presupuesto(config)
        cuerpo = {
            "model": config["model"],
            "messages": [
                {"role": "system", "content": system_prompt or prompts.SYSTEM_PROMPT},
                {"role": "user", "content": prompts.serializar(payload)},
            ],
            "temperature": 0,
            "max_tokens": int(config.get("max_output_tokens", 900)),
            "response_format": {"type": "json_object"},
            # El razonamiento previo duplica la latencia; se activa por config.
            "chat_template_kwargs": {
                "enable_thinking": bool(config.get("thinking_enabled", False))
            },
        }
        if tools:
            cuerpo["tools"] = tools
            cuerpo["tool_choice"] = "auto"
        mensaje, _ = await _completar(
            cuerpo, config, dificultad="dificil", validar=_validar_analisis,
        )

        nativos = mensaje.get("tool_calls") or []
        if nativos:
            logger.info("[AI] tool_calls_nativos total=%s", len(nativos))
            return {
                "ok": True,
                "data": _resultado_tool_calls(nativos),
                "native_tool_calls": nativos,
                "error": None,
            }

        contenido = _normalizar_contenido(mensaje)
        resultado = _extraer_json(contenido)
        valido, error = validar_resultado(resultado)
        if not valido:
            raise ProviderError(f"SCHEMA_INVALIDO: {error}")
        return {"ok": True, "data": resultado, "error": None}
    except Exception as e:
        logger.warning("[AI] proveedor_no_disponible error=%s", e)
        return {"ok": False, "data": None, "error": str(e)}


def _validar_json_mensaje(mensaje):
    data = _extraer_json(_normalizar_contenido(mensaje))
    if not isinstance(data, dict):
        raise ProviderError("JSON_NO_OBJETO")
    return data


def _validar_analisis(mensaje):
    """Contenido válido para el análisis completo, o se prueba el fallback.

    Sin esto, una respuesta 200 con basura (JSON inválido o sin `fields`)
    cortaba en `analyze` sin probar los modelos siguientes: el fallback
    determinista era el único camino ante un modelo que respondía mal.
    Las tool_calls nativas no traen JSON de contenido: pasan tal cual.
    """
    if mensaje.get("tool_calls"):
        return None
    data = _validar_json_mensaje(mensaje)
    valido, error = validar_resultado(data)
    if not valido:
        raise ProviderError(f"SCHEMA_INVALIDO: {error}")
    return data


async def chat_json(payload, config, system_prompt, max_tokens=None,
                    dificultad="facil"):
    """Conversación libre que devuelve el JSON crudo, sin exigir 'reply'.

    Útil para tareas estructuradas (interpretar órdenes) donde el modelo no
    tiene por qué responder con un mensaje conversacional.
    """
    if not disponible(config):
        return {"ok": False, "data": None, "error": "PROVEEDOR_NO_DISPONIBLE"}
    try:
        _controlar_presupuesto(config)
        mensaje, _ = await _completar(
            {
                "model": config["model"],
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompts.serializar(payload)},
                ],
                "temperature": 0,
                "max_tokens": int(
                    max_tokens or config.get("max_chat_tokens", 300)
                ),
                "response_format": {"type": "json_object"},
                "chat_template_kwargs": {
                    "enable_thinking": bool(config.get("thinking_enabled", False))
                },
            },
            config,
            dificultad=dificultad,
            validar=_validar_json_mensaje,
        )
        data = _validar_json_mensaje(mensaje)
        return {"ok": True, "data": data, "error": None}
    except Exception as e:
        logger.warning("[AI] chat_json_no_disponible error=%s", e)
        return {"ok": False, "data": None, "error": str(e)}


async def chat(payload, config, system_prompt):
    """Conversación libre (staff/terceros). Devuelve {"ok", "reply", "error"}."""
    res = await chat_json(payload, config, system_prompt)
    if not res["ok"]:
        return {"ok": False, "reply": None, "error": res["error"]}
    reply = res["data"].get("reply")
    if not isinstance(reply, str) or not reply.strip():
        logger.warning("[AI] chat_no_disponible error=REPLY_VACIO")
        return {"ok": False, "reply": None, "error": "REPLY_VACIO"}
    return {"ok": True, "reply": reply.strip(), "data": res["data"], "error": None}


async def continuar(mensajes, config):
    """Segunda vuelta tras ejecutar herramientas nativas.

    Recibe el historial completo (system, user, assistant con tool_calls y los
    mensajes role=tool) y devuelve el JSON final del modelo.
    """
    if not disponible(config):
        return {"ok": False, "data": None, "error": "PROVEEDOR_NO_DISPONIBLE"}
    try:
        _controlar_presupuesto(config)
        mensaje, _ = await _completar(
            {
                "model": config["model"],
                "messages": mensajes,
                "temperature": 0,
                "max_tokens": int(config.get("max_output_tokens", 900)),
                "response_format": {"type": "json_object"},
                "chat_template_kwargs": {
                    "enable_thinking": bool(config.get("thinking_enabled", False))
                },
            },
            config,
            dificultad="media",
        )
        contenido = _normalizar_contenido(mensaje)
        data = _extraer_json(contenido)
        return {"ok": True, "data": data, "error": None}
    except Exception as e:
        logger.warning("[AI] continuacion_no_disponible error=%s", e)
        return {"ok": False, "data": None, "error": str(e)}


def uso():
    return dict(_uso)
