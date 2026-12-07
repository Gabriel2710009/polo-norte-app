"""Protocolo de herramientas del agente conversacional.

El modelo SOLO puede proponer llamadas a herramientas de esta lista cerrada.
El backend valida nombre, argumentos, estado del ticket, permisos e
idempotencia antes de ejecutar nada. Ninguna herramienta otorga permisos ni
ejecuta acciones fuera de `actions.ALLOWLIST`.
"""

MAX_TOOL_CALLS = 2

ALLOWLIST = (
    "get_ticket_context",
    "get_ticket_history",
    "get_decision_status",
    "reply",
    "ask",
    "escalate",
    "approve_written",
)

_LECTURA = ("get_ticket_context", "get_ticket_history", "get_decision_status")

_ESCRIBEN = ("reply", "ask", "escalate", "approve_written")

_DEFINICIONES = (
    {
        "name": "get_ticket_context",
        "description": (
            "Lee el estado actual del ticket: datos ya recibidos del "
            "postulante, preguntas hechas y veredicto del backend."
        ),
        "arguments": {},
    },
    {
        "name": "get_ticket_history",
        "description": (
            "Lee el historial completo registrado del ticket (hasta 200 "
            "eventos), útil si el contexto provisto quedó truncado."
        ),
        "arguments": {},
    },
    {
        "name": "get_decision_status",
        "description": (
            "Lee la última decisión del backend: veredicto, motivos, reglas "
            "incumplidas e incidentes abiertos. Sirve para explicar una "
            "derivación sin inventar."
        ),
        "arguments": {},
    },
    {
        "name": "reply",
        "description": (
            "Envía un mensaje conversacional al ticket como respuesta al "
            "mensaje original."
        ),
        "arguments": {"text": "string (obligatorio, máx. 1200)"},
    },
    {
        "name": "ask",
        "description": (
            "Pide al postulante la información que falta. Una sola pregunta "
            "concreta por llamada; no repitas preguntas ya hechas."
        ),
        "arguments": {"text": "string (obligatorio)"},
    },
    {
        "name": "escalate",
        "description": (
            "Deriva el ticket a un entrevistador humano y pausa la IA. "
            "Usalo ante requisitos incumplidos, contradicciones o dudas."
        ),
        "arguments": {"reason": "string (motivo breve, opcional)"},
    },
    {
        "name": "approve_written",
        "description": (
            "Solicita la aprobación de la etapa escrita. El backend vuelve a "
            "validar todos los requisitos y solo entonces ejecuta las "
            "acciones permitidas (rol temporal, renombrado, registro)."
        ),
        "arguments": {},
    },
)


def definiciones():
    return [dict(d) for d in _DEFINICIONES]


def _schema(nombre):
    """JSON Schema mínimo de los argumentos (el backend revalida igual)."""
    if nombre in ("reply", "ask"):
        return {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        }
    if nombre == "escalate":
        return {
            "type": "object",
            "properties": {"reason": {"type": "string"}},
        }
    return {"type": "object", "properties": {}}


def to_openai():
    """Definiciones en el formato nativo de tool calling."""
    return [
        {
            "type": "function",
            "function": {
                "name": d["name"],
                "description": d["description"],
                "parameters": _schema(d["name"]),
            },
        }
        for d in _DEFINICIONES
    ]


def descripcion_para_prompt():
    lineas = [
        "Herramientas disponibles (lista cerrada):",
        "- get_ticket_context: {}",
        "- get_ticket_history: {}",
        "- get_decision_status: {}",
        "- reply: {\"text\": string}",
        "- ask: {\"text\": string}",
        "- escalate: {\"reason\": string}",
        "- approve_written: {}",
        "Podés pedir como máximo %s herramientas por turno. El backend puede "
        "rechazar cualquiera y vos no podés ejecutar nada por tu cuenta."
        % MAX_TOOL_CALLS,
    ]
    return "\n".join(lineas)


def es_escritura(nombre):
    return nombre in _ESCRIBEN


def _limpiar_texto(valor, maximo=1200):
    if not isinstance(valor, str):
        return None
    valor = valor.strip()
    if not valor or len(valor) > maximo:
        return None
    return valor


def validar_llamada(nombre, argumentos):
    """Normaliza una llamada. Devuelve (valida, args_normalizados, motivo)."""
    if nombre not in ALLOWLIST:
        return False, {}, "herramienta_no_permitida"
    argumentos = argumentos if isinstance(argumentos, dict) else {}
    if nombre in ("reply", "ask"):
        texto = _limpiar_texto(argumentos.get("text"))
        if texto is None:
            return False, {}, "texto_invalido"
        return True, {"text": texto}, None
    if nombre == "escalate":
        motivo = argumentos.get("reason")
        motivo = motivo[:300] if isinstance(motivo, str) else ""
        return True, {"reason": motivo}, None
    return True, {}, None


def parse_tool_calls(data):
    """Extrae y valida las llamadas de la salida estructurada del modelo."""
    if not isinstance(data, dict):
        return []
    crudas = data.get("tool_calls")
    if not isinstance(crudas, list):
        return []
    salida = []
    for cruda in crudas[:MAX_TOOL_CALLS]:
        if not isinstance(cruda, dict):
            continue
        nombre = cruda.get("name")
        valida, args, _ = validar_llamada(nombre, cruda.get("arguments") or {})
        if valida:
            salida.append({"name": nombre, "arguments": args})
    return salida


def motivo_rechazo(nombre, app, config):
    """Motivos por los que una herramienta no puede ejecutarse ahora."""
    if nombre not in ALLOWLIST:
        return "herramienta_no_permitida"
    if nombre in _LECTURA:
        # Leer el contexto no modifica nada: se permite incluso en pausa.
        return None
    estado = (app or {}).get("state")
    if estado in ("BLOQUEADO", "ARCHIVADO"):
        return "ticket_bloqueado_o_archivado"
    if estado == "PAUSADO" and es_escritura(nombre):
        return "ticket_pausado"
    if nombre == "approve_written" and not config.get("actions_enabled", False):
        return "acciones_deshabilitadas"
    return None
