"""Orquestación del análisis por ticket.

El proveedor solo produce datos; aquí se valida, se consulta la blacklist
real, se decide con reglas explícitas y se preparan acciones permitidas.
En dry_run no se llama al modelo y ninguna acción llega a Discord.
"""

import hashlib
import json
import logging
import re
from datetime import datetime, timezone

from database import ai_applications_db as db
from services import entrevistas_control as control_entrevistas
from services.ai_applications import (
    actions, conversation, decision as decision_module, extraction, messages,
    notifications, prompts, provider, security, tools,
)

logger = logging.getLogger("AIApplicationsPipeline")


def _eventos_autorizados(eventos):
    """Defensa en profundidad: ignores eventos de terceros o staff."""
    permitidos = ("POSTULANTE", "VERIFICADO")
    return [
        e for e in eventos
        if (e.get("autor_categoria") or "POSTULANTE") in permitidos
        and not e.get("author_is_staff")
    ]


_PROMESA_PLANTILLA = re.compile(
    r"(?:ac[aá]|aqu[ií]|te\s+(?:paso|dejo|mando|env[ií]o)|va)"
    r"[^\n]{0,30}plantilla",
    re.IGNORECASE,
)


def _promete_plantilla(texto):
    """Solo una promesa explícita de enviar la plantilla, no una mención."""
    texto = (texto or "").strip()
    if not texto or len(texto) > 300 or "Edad OOC" in texto:
        return False
    return bool(_PROMESA_PLANTILLA.search(texto))


def _extraer_conversacion(eventos):
    """Fallback determinista sobre la conversación, mensaje por mensaje."""
    return {
        "fields": extraction.extraer_de_eventos(eventos),
        "issues": [],
        "questions": [],
        "security_flags": {"injection": False, "insult": False, "details": None},
    }


def _texto_eventos(eventos):
    return "\n".join((e.get("content") or "") for e in _eventos_autorizados(eventos))


def _verificar_blacklist(app, campos):
    """Consulta los registros reales del bot, nunca lo que diga el postulante."""
    from database import blacklist_db

    encontrado = False
    verificable = True
    user_id = app.get("user_id")
    if user_id:
        try:
            encontrado = bool(blacklist_db.existe(str(user_id)))
        except Exception as e:
            verificable = False
            logger.warning("[AI] blacklist_no_verificable user=%s error=%s", user_id, e)
    nombre = (campos.get("nombre_ic") or {}).get("normalized_value")
    if nombre and not encontrado:
        try:
            encontrado = bool(blacklist_db.buscar_por_criterios(nombre_ic=nombre))
        except Exception as e:
            verificable = False
            logger.warning("[AI] blacklist_nombre_no_verificable error=%s", e)
    return encontrado, verificable


def _normalizar_texto(valor):
    import re
    import unicodedata

    texto = unicodedata.normalize("NFKD", str(valor or "").lower())
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", texto).strip()


def _coincide(evidencia, texto):
    """La cita de la IA debe estar respaldada por el texto real.

    Se acepta literal o aproximada (al menos 60% de sus palabras de 4+
    letras presentes), porque el modelo parafrasea.
    """
    import re

    evidencia = _normalizar_texto(evidencia)
    texto = _normalizar_texto(texto)
    if not evidencia or not texto:
        return False
    if evidencia in texto:
        return True
    palabras = [p for p in re.findall(r"\w{4,}", evidencia)]
    if len(palabras) < 2:
        return False
    presentes = sum(1 for p in palabras if p in texto)
    return presentes / len(palabras) >= 0.6


REQUISITOS_CON_JUICIO_IA = (
    "edad", "antiguedad", "disponibilidad", "horario", "roleplay", "teamwork",
)

_REQUISITO_A_CAMPO = {
    "edad": "edad_ooc",
    "antiguedad": "tiempo_servidor",
    "disponibilidad": "disponibilidad_horas",
    "horario": "horario",
    "roleplay": "cualidades",
    "teamwork": "cualidades",
}


def _hint_viejo(clave, evidencia, eventos, campos, indice):
    """True si la evidencia es de un mensaje anterior al dato guardado."""
    campo = _REQUISITO_A_CAMPO.get(clave)
    fuente = str((campos.get(campo) or {}).get("source_message_id") or "")
    indice_fuente = indice.get(fuente, -1)
    if indice_fuente < 0:
        return False
    for i in range(len(eventos) - 1, -1, -1):
        if _coincide(evidencia, eventos[i].get("content") or ""):
            return i < indice_fuente
    return False


def _verificar_hints(requirements, texto, eventos=None, campos=None):
    """Acepta el juicio de la IA si su evidencia está respaldada por el texto.

    Se descarta un juicio cuya evidencia provenga de un mensaje más viejo que
    el último dato del campo: el postulante pudo corregirlo después.
    """
    salida = {}
    if not isinstance(requirements, dict):
        return salida
    eventos = eventos or []
    campos = campos or {}
    indice = {str(e.get("message_id")): i for i, e in enumerate(eventos)}
    for clave in REQUISITOS_CON_JUICIO_IA:
        item = requirements.get(clave)
        if not isinstance(item, dict):
            continue
        met = item.get("met")
        evidencia = str(item.get("evidence") or "").strip()
        if met not in (True, False) or not evidencia:
            continue
        if not _coincide(evidencia, texto):
            continue
        if eventos and campos and _hint_viejo(
            clave, evidencia, eventos, campos, indice
        ):
            logger.info(
                "[AI] hint_descartado_por_antiguo requisito=%s", clave
            )
            continue
        salida[clave] = bool(met)
    return salida


def _preguntas_modelo(resultado):
    """Preguntas que propuso la IA, saneadas y sin campos vacíos."""
    salida = []
    for pregunta in resultado.get("questions") or []:
        if not isinstance(pregunta, dict):
            continue
        campo = str(pregunta.get("field") or "").strip()
        texto = str(pregunta.get("text") or "").strip()
        if campo and texto:
            salida.append({"field": campo, "text": texto})
    return salida


def _combinar_preguntas(prioritarias, alternativas, limite):
    """Prefiere las preguntas de la IA y completa con las del backend."""
    salida = []
    vistos = set()
    for pregunta in list(prioritarias) + list(alternativas):
        campo = pregunta.get("field")
        if not campo or campo in vistos:
            continue
        vistos.add(campo)
        salida.append(pregunta)
        if len(salida) >= limite:
            break
    return salida


def _nuevas_preguntas(decision, preguntas_previas):
    ya = {
        (p.get("field_key"), p.get("question_text"))
        for p in preguntas_previas
    }
    vistas = set()
    salida = []
    for p in decision.get("questions") or []:
        par = (p.get("field"), p.get("text"))
        if p.get("field") in vistas or par in ya:
            continue
        vistas.add(p.get("field"))
        salida.append(p)
    return salida


async def _hablar(application_id, canal, config, texto, proposito,
                  aprobacion_validada=False, reply_to=None, referencia=None,
                  bot=None):
    """Envía un mensaje al ticket por la acción allowlisted; nunca directo."""
    referencia = referencia or (f"msg:{reply_to}" if reply_to else None)
    try:
        return await notifications.enviar_mensaje_ticket(
            application_id, canal, config, texto, proposito, aprobacion_validada,
            referencia=referencia, reply_to=reply_to, bot=bot,
        )
    except Exception as e:
        logger.warning(
            "[AI] mensaje_saliente_rechazado app=%s proposito=%s error=%s",
            application_id, proposito, e,
        )
        return {"status": "ERROR", "detail": str(e)}


# Avisos de "entrevistas cerradas" ya enviados en esta sesión, para no
# repetirlos en cada mensaje del mismo ticket mientras dure el cierre.
_AVISADOS_ENTREVISTAS_CERRADAS: set[str] = set()


async def _avisar_entrevistas_cerradas(
    application_id, channel, config, original_id, bot,
):
    """Avisa una vez por cierre que las entrevistas están cerradas.

    Devuelve el resultado del envío, o None si están abiertas.
    """
    efectivo = control_entrevistas.estado_efectivo(
        control_entrevistas.estado_actual()
    )
    if efectivo["abiertas"]:
        return None
    marca = str(
        efectivo.get("actualizado_en")
        or efectivo.get("hasta")
        or "sin-fecha"
    )
    clave = f"{application_id}:{marca}"
    if clave in _AVISADOS_ENTREVISTAS_CERRADAS:
        return {"status": "OMITIDO", "detail": "aviso ya enviado"}
    _AVISADOS_ENTREVISTAS_CERRADAS.add(clave)
    if len(_AVISADOS_ENTREVISTAS_CERRADAS) > 500:
        _AVISADOS_ENTREVISTAS_CERRADAS.clear()
    return await _hablar(
        application_id, channel, config,
        control_entrevistas.mensaje_cierre(efectivo), "REPLY",
        referencia=f"entrevistas-cerradas:{marca}",
        reply_to=original_id, bot=bot,
    )


_SOLICITAR_ENTREVISTA = re.compile(
    r"(?:d[oó]nde|solicit\w*|pedir|pido)\s+(?:la\s+)?entrevista|"
    r"c[oó]mo\s+sigo|siguiente\s+paso|ahora\s+qu[eé]",
    re.IGNORECASE,
)
_APROBACION_FALSA = re.compile(
    r"solicit\w*\s+la\s+aprobaci[oó]n|paso\s+a\s+solicitar|"
    r"asign\w*\s+el\s+rol\s+temporal|te\s+renombr|"
    r"renombr\w*\s+(?:el|tu)\s+canal|valid\w*\s+el\s+rol\s+temporal",
    re.IGNORECASE,
)


def _guia_etapa_aprobada(config, guild_id=0):
    """Siguiente paso real cuando la etapa escrita ya está aprobada."""
    canal = config.get("solicitar_entrevista_channel_id", 1381196984324456458)
    guild = guild_id or config.get("guild_id") or 1305788361679573022
    enlace = f"https://discord.com/channels/{guild}/{canal}"
    return (
        "Tu etapa escrita ya está aprobada; no hace falta volver a pedirla. "
        f"Para continuar, solicitá la entrevista acá: {enlace} "
        "etiquetando al rol de entrevistador, después de leer las normativas. "
        "¿Necesitás ayuda con algo más?"
    )


async def procesar(application_id, config, bot=None, channel=None):
    """Procesa el estado actual de un ticket. Devuelve un resumen."""
    app = db.obtener_aplicacion_por_id(application_id)
    if not app or app.get("state") in ("BLOQUEADO", "ARCHIVADO"):
        return {"omitido": True, "motivo": "estado_terminal"}
    # En revisión humana o con el escrito ya aprobado la IA puede conversar,
    # pero nunca volver a aprobar ni ejecutar acciones (evita duplicados).
    ya_aprobado = app.get("stage") == "ESCRITO_APROBADO"
    solo_conversacion = app.get("state") == "HUMAN_REVIEW" or ya_aprobado

    eventos = _eventos_autorizados(
        db.obtener_eventos(
            application_id,
            limite=int(config.get("max_context_events", 300)),
        )
    )
    texto = _texto_eventos(eventos)
    con_contenido = [e for e in eventos if (e.get("content") or "").strip()]
    ultimo_contenido = con_contenido[-1].get("content", "") if con_contenido else ""
    pedir_plantilla = conversation.es_solicitud_plantilla(ultimo_contenido)
    original_id = str(eventos[-1].get("message_id")) if eventos else None
    clasificacion = security.clasificar(texto)

    # Entrevistas cerradas: se avisa y no se sigue con la conversación
    # automática. Un mensaje sospechoso sí pasa por el flujo de seguridad.
    if eventos and not (
        clasificacion["injection"]
        or clasificacion["insult"]
        or clasificacion["dudoso"]
    ):
        aviso_cierre = await _avisar_entrevistas_cerradas(
            application_id, channel, config, original_id, bot,
        )
        if aviso_cierre is not None:
            return {
                "omitido": True,
                "motivo": "entrevistas_cerradas",
                "mensajes": {"REPLY": aviso_cierre},
            }

    preguntas_previas = db.obtener_preguntas(application_id)

    campos_previos = {
        clave: fila for clave, fila in db.obtener_campos(application_id).items()
    }

    ultimo_evento = eventos[-1] if eventos else {}
    autor_id = ultimo_evento.get("author_id")
    interlocutor = {
        "user_id": str(autor_id) if autor_id else None,
        "categoria": ultimo_evento.get("autor_categoria") or "POSTULANTE",
        "nombre": None,
    }
    guild = getattr(channel, "guild", None) if channel is not None else None
    if guild is not None and autor_id is not None:
        try:
            miembro = guild.get_member(int(autor_id))
            if miembro is not None:
                interlocutor["nombre"] = getattr(
                    miembro, "display_name", None
                ) or getattr(miembro, "name", None)
        except Exception:
            pass

    payload = conversation.construir_payload(
        [
            {
                "content": e.get("content"),
                "author_id": e.get("author_id"),
                "event_type": e.get("event_type"),
            }
            for e in eventos
        ],
        campos_previos,
        preguntas_previas,
        config,
        interlocutor=interlocutor,
    )
    payload["estado_ticket"] = {
        "estado": app.get("state"),
        "ultimo_veredicto": app.get("verdict"),
        "etapa_escrita": app.get("stage"),
        "canal_solicitar_entrevista": config.get(
            "solicitar_entrevista_channel_id", 1381196984324456458
        ),
    }

    modo = str(config.get("mode", "dry_run")).lower()
    usar_modelo = bool(
        config.get("analysis_enabled", False)
        and modo == "live"
        and provider.disponible(config)
        and not pedir_plantilla
    )
    fallos_proveedor = int(app.get("provider_failures") or 0)
    if usar_modelo:
        respuesta = await provider.analyze(
            payload, config, system_prompt=conversation.SYSTEM_PROMPT,
            tools=tools.to_openai() if config.get("tools_enabled", True) else None,
        )
        if respuesta.get("ok"):
            fallos_proveedor = 0
            resultado = respuesta.get("data") or _extraer_conversacion(eventos)
            origen = "modelo"
        else:
            fallos_proveedor += 1
            resultado = _extraer_conversacion(eventos)
            origen = "fallback"
            logger.warning(
                "[AI] proveedor_fallo app=%s intentos_fallidos=%s error=%s",
                application_id, fallos_proveedor, respuesta.get("error"),
            )
    else:
        resultado = _extraer_conversacion(eventos)
        origen = "fallback"

    valido, error_schema = conversation.validar_respuesta(resultado, config)
    if not valido:
        logger.warning("[AI] respuesta_conversacional_invalida error=%s", error_schema)
        resultado = _extraer_conversacion(eventos)
        resultado["reply"] = None
        origen = "fallback"

    flags = security.combinar(clasificacion, resultado.get("security_flags"))
    campos = extraction.fusionar(resultado, campos_previos, eventos)
    for clave, campo in campos.items():
        db.guardar_campo(
            application_id,
            clave,
            campo.get("raw_value"),
            campo.get("normalized_value"),
            campo.get("confidence"),
            campo.get("evidence"),
            campo.get("source_message_id"),
        )

    encontrado, verificable = _verificar_blacklist(app, campos)
    issues = list(resultado.get("issues") or [])
    if not verificable:
        issues.append({"field": "blacklist", "detail": "no verificable"})

    hints = _verificar_hints(
        resultado.get("requirements"), texto, eventos=eventos, campos=campos
    )
    if hints:
        logger.info("[AI] requisitos_evaluados_por_ia hints=%s", hints)
    res = decision_module.evaluar(
        campos, config, blacklist_encontrado=encontrado,
        issues=issues, security_flags=flags, requirement_hints=hints,
    )
    input_hash = hashlib.sha256(texto.encode("utf-8", "replace")).hexdigest()[:16]
    db.guardar_decision(
        application_id, res["verdict"], res["reasons"], res["rule_results"],
        extraction.snapshot(campos), config.get("model"),
        config.get("prompt_version", prompts.PROMPT_VERSION), input_hash,
    )
    db.actualizar_aplicacion(
        application_id,
        last_analysis_at=datetime.now(timezone.utc),
        verdict=res["verdict"],
        provider_failures=fallos_proveedor,
    )

    # Seguridad: bloqueo persistente y aviso. Ninguna acción automática sigue.
    if security.debe_bloquear(flags):
        resumen = security.resumen_incidente(
            flags, eventos[-1].get("message_id") if eventos else None, texto,
            "INJECTION",
        )
        db.registrar_incidente(
            application_id, "INJECTION", resumen["severity"],
            resumen["message_id"], resumen["content_snapshot"], resumen["evidence"],
        )
        db.actualizar_aplicacion(
            application_id, state="BLOQUEADO",
            blocked_at=datetime.now(timezone.utc),
            blocked_reason=resumen["detalle"] or "prompt injection confirmado",
        )
        aviso = await _hablar(
            application_id, channel, config,
            messages.compose_security_derivation(True), "ESCALATION",
            referencia=f"seguridad:{resumen['message_id']}", reply_to=original_id,
            bot=bot,
        )
        await notifications.notificar_logs(
            bot, config, application_id,
            notifications.embed_incidente(application_id, resumen, app.get("channel_id")),
        )
        logger.warning("[AI] ticket_bloqueado app=%s motivo=%s", application_id,
                       resumen["detalle"])
        return {"verdict": "BLOQUEADO", "origen": origen, "flags": flags,
                "mensajes": {"ESCALATION": aviso}}

    if security.requiere_revision(flags):
        clase = "INSULT" if flags.get("insult") else "SUSPICIOUS"
        resumen = security.resumen_incidente(
            flags, eventos[-1].get("message_id") if eventos else None, texto, clase
        )
        db.registrar_incidente(
            application_id, clase, resumen["severity"], resumen["message_id"],
            resumen["content_snapshot"], resumen["evidence"],
        )
        db.actualizar_aplicacion(application_id, state="HUMAN_REVIEW")
        aviso = await _hablar(
            application_id, channel, config,
            messages.compose_security_derivation(False), "ESCALATION",
            referencia=f"seguridad:{resumen['message_id']}", reply_to=original_id,
            bot=bot,
        )
        await notifications.notificar_logs(
            bot, config, application_id,
            notifications.embed_incidente(application_id, resumen, app.get("channel_id")),
        )
        return {"verdict": "HUMAN_REVIEW", "origen": origen, "motivo": clase,
                "mensajes": {"ESCALATION": aviso}}

    if solo_conversacion:
        contenido_previo = [e for e in eventos if (e.get("content") or "").strip()]
        ultimo = contenido_previo[-1].get("content", "") if contenido_previo else ""
        contexto = {
            "estado": app.get("state"),
            "veredicto": app.get("verdict") or "HUMAN_REVIEW",
            "etapa_escrita": app.get("stage"),
            "canal_solicitar_entrevista": config.get(
                "solicitar_entrevista_channel_id", 1381196984324456458
            ),
            "campos": extraction.snapshot(campos),
            "preguntas": [p.get("question_text") for p in preguntas_previas],
        }
        texto_reply = resultado.get("reply")
        if pedir_plantilla:
            texto_reply = conversation.PLANTILLA_CON_INSTRUCCION
        elif not texto_reply:
            # Sin pregunta de estado concreta no se anuncia el estado: un
            # mensaje casual no debe recibir la respuesta de aprobación.
            texto_reply = conversation.fallback_reply(
                ultimo, config, interlocutor=interlocutor, contexto=contexto
            )
        # La etapa aprobada es un hecho del backend: no se vuelve a pedir la
        # aprobación ni se promete asignar rol/renombrar. Si preguntan por el
        # siguiente paso, se indica el canal real de solicitud de entrevista.
        if app.get("stage") == "ESCRITO_APROBADO" and not pedir_plantilla and (
            _SOLICITAR_ENTREVISTA.search(ultimo)
            or (texto_reply and _APROBACION_FALSA.search(texto_reply))
        ):
            texto_reply = _guia_etapa_aprobada(config, app.get("guild_id"))
        # Informar una aprobación ya validada es seguro; ninguna acción se
        # ejecuta en esta rama. Una plantilla pedida nunca añade otro texto.
        aprobada = (
            contexto["veredicto"] == "APPROVED"
            or app.get("stage") == "ESCRITO_APROBADO"
        ) and not pedir_plantilla
        proposito = "RESULT_APPROVED" if aprobada else "REPLY"
        ok, razon = messages.validar_mensaje(texto_reply, proposito, config, aprobada)
        if not ok:
            logger.warning("[AI] reply_revision_rechazado razon=%s", razon)
            texto_reply = None
        envio = None
        if texto_reply:
            envio = await _hablar(
                application_id, channel, config, texto_reply, proposito,
                aprobada, reply_to=original_id, bot=bot,
            )
        return {"verdict": "HUMAN_REVIEW", "origen": origen,
                "solo_conversacion": True, "mensajes": {"REPLY": envio}}

    # Si el proveedor falla repetidamente, se deja de intentar y se deriva.
    limite_fallos = int(config.get("provider_failure_limit", 3))
    if fallos_proveedor >= limite_fallos:
        db.actualizar_aplicacion(application_id, state="HUMAN_REVIEW")
        aviso = await _hablar(
            application_id, channel, config,
            messages.compose_escalation(config), "ESCALATION",
            referencia=f"proveedor:{application_id}", reply_to=original_id, bot=bot,
        )
        await notifications.notificar_logs(
            bot, config, application_id,
            notifications.embed_decision(
                application_id,
                {
                    "verdict": "HUMAN_REVIEW",
                    "reasons": [
                        f"Proveedor de IA no disponible tras {fallos_proveedor} intentos"
                    ],
                },
                app.get("channel_id"),
            ),
        )
        return {"verdict": "HUMAN_REVIEW", "origen": origen,
                "motivo": "proveedor_no_disponible",
                "mensajes": {"ESCALATION": aviso}}

    # El modelo puede pedir herramientas de la lista cerrada; el backend
    # valida estado, allowlist y requisitos antes de ejecutar cada una.
    nativos = respuesta.get("native_tool_calls") if usar_modelo else None
    herramientas = tools.parse_tool_calls(resultado) if usar_modelo else []
    if herramientas and config.get("tools_enabled", True):
        salida = await _ejecutar_herramientas(
            application_id, herramientas, app, res, config, bot, channel,
            original_id, campos, preguntas_previas,
        )
        ejecutadas = [item for item in salida if item.get("status") != "RECHAZADA"]
        if ejecutadas:
            # Solo si no hubo acción con efecto se pide al modelo redactar con
            # el resultado de las herramientas (p. ej. get_ticket_context).
            hubo_accion = any(
                item.get("name") in ("reply", "ask", "escalate", "approve_written")
                for item in ejecutadas
            )
            if nativos and not hubo_accion:
                await _seguimiento_nativo(
                    application_id, nativos, salida, payload, config,
                    channel, original_id, bot,
                )
            return {"verdict": res["verdict"], "origen": origen,
                    "herramientas": salida}

    salientes = {}

    intentos = int(app.get("clarification_attempts") or 0)
    limite = int(config.get("max_clarifications", 8))
    # Tope de preguntas por mensaje, separado del total de rondas: antes era
    # el mismo número (3), así que al tercer mensaje el cupo quedaba en 0 y
    # el ticket derivaba aunque faltaran campos nunca preguntados.
    por_ronda = int(config.get("max_questions_per_round", 3))
    cupo = max(0, min(por_ronda, limite - intentos))
    preguntas_ia = _nuevas_preguntas(
        {"questions": _preguntas_modelo(resultado)}, preguntas_previas
    )
    # La IA elige qué preguntar; el backend solo completa y limita rondas.
    nuevas = _combinar_preguntas(
        preguntas_ia, _nuevas_preguntas(res, preguntas_previas), cupo
    ) if cupo else []

    # Una sola respuesta conversacional por intervención: saludo, plantilla,
    # respuesta del modelo o FAQ determinista. Nunca ACK + respuesta duplicada.
    reply_texto = None
    if res["verdict"] not in ("APPROVED", "HUMAN_REVIEW"):
        if pedir_plantilla:
            reply_texto = conversation.PLANTILLA_CON_INSTRUCCION
        else:
            reply_texto = resultado.get("reply")
        # Solo si promete explícitamente enviarla; mencionarla no alcanza.
        if _promete_plantilla(reply_texto):
            reply_texto = conversation.PLANTILLA_CON_INSTRUCCION
        if not reply_texto and origen == "fallback" and not nuevas:
            reply_texto = messages.compose_ack()
        elif not reply_texto and config.get("answers_enabled", True):
            reply_texto = conversation.fallback_reply(
                ultimo_contenido, config, interlocutor=interlocutor,
                contexto={
                    "estado": app.get("state"),
                    "veredicto": res["verdict"],
                    "campos": extraction.snapshot(campos),
                    "preguntas": [
                        p.get("question_text") for p in preguntas_previas
                    ],
                },
            )

    if res["verdict"] == "APPROVED":
        return await _aprobar_escrito(
            application_id, app, res, config, bot, channel, origen, original_id
        )

    # Preguntas: como máximo las configuradas, sin repetir y sin rechazo.
    # Pedir la plantilla no es una aclaración ni consume intentos.
    # Una ronda sin preguntas nuevas deriva a humano, salvo que sea un fallo
    # del proveedor con margen: ahí se reintenta (el contador de fallos es el
    # que decide) en vez de escalar en la primera.
    sin_preguntas = not nuevas or intentos >= limite
    fallo_reintentable = (
        origen == "fallback"
        and fallos_proveedor < limite_fallos
        and intentos < limite
    )
    derivar = res["verdict"] == "HUMAN_REVIEW" or (
        not pedir_plantilla and sin_preguntas and not fallo_reintentable
    )
    if derivar:
        db.actualizar_aplicacion(application_id, state="HUMAN_REVIEW")
        # No se revela al postulante un motivo sensible (blacklist) ni un
        # incidente de seguridad; el aviso va solo al supervisor.
        comunicar = not any(
            "blacklist" in str(motivo).lower() for motivo in res["reasons"]
        )
        if comunicar:
            # El aviso va en el mismo ticket y arroba al entrevistador.
            salientes["ESCALATION"] = await _hablar(
                application_id, channel, config,
                messages.compose_escalation(config), "ESCALATION",
                reply_to=original_id, bot=bot,
            )
        return {"verdict": "HUMAN_REVIEW", "origen": origen,
                "motivo": res["reasons"], "mensajes": salientes}

    # Un único mensaje con todas las aclaraciones (y el acuse de recibo),
    # para que Discord no lo trate como spam.
    seleccionadas = [] if pedir_plantilla else nuevas[:limite - intentos]
    enviadas = []
    for pregunta in seleccionadas:
        pid = db.registrar_pregunta(
            application_id, pregunta["field"], pregunta["text"]
        )
        if pid is not None:
            enviadas.append({"field": pregunta["field"], "text": pregunta["text"], "pid": pid})

    es_social = conversation.es_saludo(ultimo_contenido) or pedir_plantilla
    if es_social and reply_texto and (enviadas or pedir_plantilla):
        # Saludos y plantillas no consumen intentos de aclaración.
        ok, razon = messages.validar_mensaje(reply_texto, "REPLY", config)
        if ok:
            salientes["REPLY"] = await _hablar(
                application_id, channel, config, reply_texto, "REPLY",
                reply_to=original_id, bot=bot,
            )
        return {"verdict": res["verdict"], "origen": origen,
                "mensajes": salientes, "omitir_preguntas": True}

    if enviadas:
        # Si la IA ya formuló sus preguntas en el reply, no se duplican.
        final = None
        if reply_texto and "?" in reply_texto and preguntas_ia:
            ok, razon = messages.validar_mensaje(reply_texto, "QUESTION", config)
            if ok:
                final = reply_texto
        if final is None:
            final = messages.compose_followup(reply_texto, enviadas)
            ok, razon = messages.validar_mensaje(final, "QUESTION", config)
            if not ok:
                logger.warning("[AI] followup_rechazado razon=%s", razon)
                final = messages.compose_questions(ultimo_contenido, enviadas)
                ok, razon = messages.validar_mensaje(final, "QUESTION", config)
        if ok:
            estado = await _hablar(
                application_id, channel, config, final, "QUESTION",
                reply_to=original_id, bot=bot,
            )
            if estado.get("status") == "ENVIADO":
                for item in enviadas:
                    db.marcar_pregunta_respondida(item["pid"])
            for item in enviadas:
                item["status"] = estado.get("status")
            salientes["QUESTIONS"] = enviadas
        else:
            logger.warning("[AI] mensaje_preguntas_no_enviado razon=%s", razon)
    elif reply_texto:
        ok, razon = messages.validar_mensaje(reply_texto, "REPLY", config)
        if ok:
            salientes["REPLY"] = await _hablar(
                application_id, channel, config, reply_texto, "REPLY",
                reply_to=original_id, bot=bot,
            )
        else:
            logger.warning("[AI] reply_rechazado razon=%s", razon)

    # Un intento por RONDA de aclaración, no por pregunta: dos preguntas en
    # un mismo mensaje no consumen dos de los tres intentos. Una plantilla
    # repetida sin que la hayan pedido también cuenta, para no ciclar gratis.
    plantilla_no_pedida = (
        not pedir_plantilla
        and reply_texto == conversation.PLANTILLA_CON_INSTRUCCION
        and bool(salientes.get("REPLY"))
    )
    db.actualizar_aplicacion(
        application_id,
        clarification_attempts=intentos + (
            1 if enviadas or plantilla_no_pedida else 0
        ),
    )
    return {
        "verdict": res["verdict"], "origen": origen,
        "preguntas": enviadas, "missing": res["missing"],
        "mensajes": salientes,
    }


async def _seguimiento_nativo(application_id, nativos, salida, payload,
                              config, channel, original_id, bot):
    """Devuelve al modelo el resultado de las herramientas y publica su reply."""
    historial = [
        {"role": "system", "content": conversation.SYSTEM_PROMPT},
        {"role": "user", "content": prompts.serializar(payload)},
        {"role": "assistant", "content": None, "tool_calls": nativos},
    ]
    for llamada, item in zip(nativos, salida):
        historial.append({
            "role": "tool",
            "tool_call_id": llamada.get("id"),
            "content": json.dumps(
                {"herramienta": item.get("name"), "resultado": item},
                ensure_ascii=False, default=str,
            ),
        })
    respuesta = await provider.continuar(historial, config)
    reply = (respuesta.get("data") or {}).get("reply") if respuesta.get("ok") else None
    if not isinstance(reply, str) or not reply.strip():
        return None
    ok, razon = messages.validar_mensaje(reply, "REPLY", config)
    if not ok:
        logger.warning("[AI] seguimiento_rechazado razon=%s", razon)
        return None
    return await _hablar(
        application_id, channel, config, reply, "REPLY",
        reply_to=original_id, bot=bot,
    )


async def _aprobar_escrito(application_id, app, res, config, bot, channel,
                           origen, original_id):
    """Aprobación de la etapa escrita: nunca llama a `ejecutar_aprobacion`."""
    salientes = {}
    miembro = None
    if bot is not None:
        guild = bot.get_guild(int(app.get("guild_id") or 0))
        if guild is not None and app.get("user_id"):
            miembro = guild.get_member(int(app["user_id"]))

    modo = str(config.get("mode", "dry_run")).lower()
    if modo == "live" and config.get("actions_enabled") and miembro is None:
        db.actualizar_aplicacion(application_id, state="HUMAN_REVIEW")
        aviso = await _hablar(
            application_id, channel, config,
            messages.compose_escalation(config), "ESCALATION",
            referencia=f"miembro:{application_id}", reply_to=original_id, bot=bot,
        )
        await notifications.notificar_logs(
            bot, config, application_id,
            notifications.embed_decision(
                application_id,
                {"verdict": "HUMAN_REVIEW",
                 "reasons": ["No se pudo resolver al postulante para asignar el rol"]},
                app.get("channel_id"),
            ),
        )
        return {"verdict": "HUMAN_REVIEW", "origen": origen,
                "motivo": "postulante_no_resuelto",
                "mensajes": {"ESCALATION": aviso}}

    planes = actions.preparar_aprobacion(application_id, config)
    estados = {}
    for i, plan in enumerate(planes):
        plan["step"] = str(i)
        estados[plan["action_type"]] = await actions.ejecutar(
            plan, application_id, config, bot=bot, member=miembro,
            channel=channel, embed=notifications.embed_decision(
                application_id, res, app.get("channel_id")
            ),
            motivo="Aprobación etapa escrita AI Applications",
        )
    db.actualizar_aplicacion(
        application_id,
        role_temp_assigned=estados.get("ASSIGN_ROLE", {}).get("status") == "EJECUTADO",
        channel_renamed=estados.get("RENAME_CHANNEL", {}).get("status") == "EJECUTADO",
        stage="ESCRITO_APROBADO",
    )
    # Solo se comunica la aprobación si el backend la validó y ninguna
    # acción preparada terminó en error.
    validado = all(e.get("status") != "ERROR" for e in estados.values())
    salientes["RESULT_APPROVED"] = await _hablar(
        application_id, channel, config,
        messages.compose_result(config, guild_id=app.get("guild_id")),
        "RESULT_APPROVED", validado,
        reply_to=original_id, bot=bot,
    )
    return {"verdict": "APPROVED", "origen": origen,
            "acciones": estados, "mensajes": salientes}


async def _ejecutar_herramientas(application_id, llamadas, app, res, config,
                                 bot, channel, original_id, campos,
                                 preguntas_previas):
    """Ejecuta solo herramientas de la allowlist, con validación de backend."""
    salida = []
    intentos = int(app.get("clarification_attempts") or 0)
    limite = int(config.get("max_clarifications", 3))
    pidio_aclaracion = False

    for llamada in llamadas:
        nombre = llamada["name"]
        args = llamada["arguments"]

        motivo = tools.motivo_rechazo(nombre, app, config)
        if motivo:
            salida.append({"name": nombre, "status": "RECHAZADA", "motivo": motivo})
            continue

        if nombre == "get_ticket_context":
            salida.append({
                "name": nombre,
                "status": "OK",
                "contexto": {
                    "estado": app.get("state"),
                    "veredicto": res.get("verdict"),
                    "campos": extraction.snapshot(campos),
                    "preguntas": [
                        p.get("question_text") for p in preguntas_previas
                    ],
                },
            })
            continue

        if nombre == "get_ticket_history":
            try:
                historial = db.obtener_eventos(application_id, limite=1000)
            except Exception as e:
                logger.warning("[AI] historial_no_disponible app=%s error=%s",
                               application_id, e)
                historial = []
            salida.append({
                "name": nombre,
                "status": "OK",
                "historial": [
                    {
                        "message_id": e.get("message_id"),
                        "event_type": e.get("event_type"),
                        "contenido": (e.get("content") or "")[:500],
                    }
                    for e in historial
                ],
            })
            continue

        if nombre == "get_decision_status":
            try:
                incidentes = db.listar_incidentes(
                    application_id, solo_abiertos=True
                )
            except Exception:
                incidentes = []
            por_regla = {}
            for r in res.get("rule_results") or []:
                por_regla[r.get("rule")] = bool(r.get("ok"))
            salida.append({
                "name": nombre,
                "status": "OK",
                "decision": {
                    "veredicto": res.get("verdict"),
                    "motivos": res.get("reasons") or [],
                    "reglas_incumplidas": [
                        k for k, ok in por_regla.items() if not ok
                    ],
                    "incidentes_abiertos": [
                        i.get("kind") for i in incidentes
                    ],
                },
            })
            continue

        if nombre == "ask" and intentos >= limite:
            salida.append({"name": nombre, "status": "RECHAZADA",
                           "motivo": "limite_aclaraciones"})
            continue

        if nombre == "reply":
            ok, razon = messages.validar_mensaje(args["text"], "REPLY", config)
            if not ok:
                salida.append({"name": nombre, "status": "RECHAZADA",
                               "motivo": razon})
                continue
            estado = await _hablar(
                application_id, channel, config, args["text"], "REPLY",
                reply_to=original_id, bot=bot,
            )
            salida.append({"name": nombre, "status": estado.get("status")})
        elif nombre == "ask":
            db.registrar_pregunta(application_id, "consulta", args["text"])
            estado = await _hablar(
                application_id, channel, config, args["text"], "QUESTION",
                reply_to=original_id, bot=bot,
            )
            pidio_aclaracion = True
            salida.append({"name": nombre, "status": estado.get("status")})
        elif nombre == "escalate":
            db.actualizar_aplicacion(application_id, state="HUMAN_REVIEW")
            estado = await _hablar(
                application_id, channel, config,
                messages.compose_escalation(config), "ESCALATION",
                reply_to=original_id, bot=bot,
            )
            salida.append({"name": nombre, "status": estado.get("status")})
        elif nombre == "approve_written":
            # Revalidación del backend: las reglas ya dieron APPROVED.
            if res.get("verdict") != "APPROVED":
                salida.append({"name": nombre, "status": "RECHAZADA",
                               "motivo": "requisitos_no_cumplidos"})
                continue
            resultado = await _aprobar_escrito(
                application_id, app, res, config, bot, channel,
                "herramienta", original_id,
            )
            salida.append({"name": nombre, "status": "OK",
                           "resultado": resultado})
            break

    # Igual que en la ruta determinista: una ronda de preguntas = un intento.
    db.actualizar_aplicacion(
        application_id,
        clarification_attempts=intentos + (1 if pidio_aclaracion else 0),
    )
    return salida
