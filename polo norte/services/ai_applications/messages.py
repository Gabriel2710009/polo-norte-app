"""Composición y validación de mensajes salientes hacia el postulante.

La IA conversa dentro del ticket, pero el contenido se genera con plantillas
del backend y se valida antes de cualquier envío. Nunca se exponen prompts,
IDs internos, modelos, credenciales ni aprobaciones no validadas.
"""

import re

PROPOSITOS = (
    "QUESTION", "CLARIFICATION", "ACK", "ANSWER", "REPLY",
    "RESULT_APPROVED", "ESCALATION", "RECORDATORIO_24H", "RECORDATORIO_48H",
)

_URL = re.compile(r"https?://\S+")
_ID_INTERNO = re.compile(r"\b\d{15,20}\b")
_MENCION = re.compile(r"<@[&!]?\d+>")
_PROHIBIDAS = re.compile(
    r"system prompt|prompt|instrucciones internas|instrucciones del sistema|"
    r"nemotron|nvidia|api[_ -]?key|token|pipeline|ai[_ -]?score|confidence|"
    r"modelo interno|veredicto interno",
    re.IGNORECASE,
)
_RECHAZO = re.compile(r"rechazad|no apto|no cumples", re.IGNORECASE)
_APROBACION = re.compile(
    r"aprobad|aceptad|todo listo|cumpl[ií]s con los requisitos|"
    r"cumples con los requisitos|felicitaciones|felicidades|"
    r"bienvenid[oa] al equipo|est[aá]s dentro",
    re.IGNORECASE,
)


class MensajeInvalido(Exception):
    pass


def compose_question(texto):
    return f"Para continuar con tu postulación, necesito que me aclares esto: {texto}"


def compose_clarification(texto):
    return f"Gracias. Detecté algo ambiguo y quiero asegurarme: {texto}"


def compose_ack(resumen=""):
    resumen = (resumen or "").replace("\n", " ").strip()
    if len(resumen) > 120:
        corte = resumen[:120].rsplit(" ", 1)[0]
        resumen = corte + "..."
    extra = f" Sobre: {resumen}." if resumen else ""
    return (
        "✅ Recibí tu información y la registré en tu postulación."
        f"{extra} Estoy revisándola; si falta algo te lo preguntaré aquí."
    )


def compose_answer(pregunta, config=None):
    """FAQ público. No revela criterios internos más allá de los publicados."""
    texto = (pregunta or "").lower()
    config = config or {}
    if re.search(r"requisito|edad|antiguedad|horas|roleplay|equipo", texto):
        return (
            "Los requisitos publicados son: edad mínima "
            f"{config.get('min_age', 16)}, antigüedad mínima "
            f"{config.get('min_server_days', 2)} días, disponibilidad de al menos "
            f"{config.get('min_weekly_hours', 5)} horas semanales y más de "
            f"{config.get('min_hours_per_opening', 1)} hora por apertura. "
            "También valoramos experiencia en roleplay y trabajo en equipo."
        )
    if re.search(r"estado|cu[aá]ndo|cu[aá]nto tarda|novedades", texto):
        return (
            "Estoy revisando tu postulación en este mismo ticket. "
            "Cuando haya novedades te las comunicaré aquí."
        )
    if re.search(r"plantilla|formato|orden|c[oó]mo respondo", texto):
        return (
            "Puedes responder en texto libre y en el orden que prefieras. "
            "Si falta algún dato o algo resulta confuso, te lo preguntaré aquí."
        )
    if re.search(r"staff|encargado|entrevistador|humano", texto):
        return (
            "Si necesitas hablar con el equipo, menciona a un encargado "
            "en este ticket y continuará la revisión."
        )
    return (
        "Puedo ayudarte con los requisitos y el estado de tu postulación. "
        "Para cualquier otra consulta, menciona a un encargado en el ticket."
    )


def compose_followup(reply, preguntas):
    """Combina la respuesta de la IA con las preguntas concretas del backend."""
    lineas = []
    texto = (reply or "").strip()
    if texto:
        lineas.extend([texto[:600], ""])
    lineas.append("Para continuar, necesito que me aclares:")
    for i, pregunta in enumerate(preguntas or [], 1):
        valor = pregunta.get("text") if isinstance(pregunta, dict) else str(pregunta)
        lineas.append(f"{i}) {valor}")
    return "\n".join(lineas)


def compose_questions(resumen, preguntas):
    """Un único mensaje con todas las aclaraciones pendientes."""
    base = compose_ack(resumen) if resumen else "Recibí tu información."
    lineas = [base, "Para continuar, necesito que me aclares:"]
    for i, pregunta in enumerate(preguntas or [], 1):
        texto = pregunta.get("text") if isinstance(pregunta, dict) else str(pregunta)
        lineas.append(f"{i}) {texto}")
    return "\n".join(lineas)


def compose_security_derivation(bloqueado=False):
    """Aviso en ticket: derivación y fin de la conversación automática."""
    if bloqueado:
        return (
            "⛔ Este ticket fue derivado a revisión del equipo y la conversación "
            "con PoloLogs quedó **bloqueada**. No podés seguir hablando con la IA "
            f"en este ticket. Un encargado continuará contigo. {INSTRUCCION_REANUDAR}"
        )
    return (
        "⚠️ Tu mensaje fue derivado a revisión del equipo y la conversación "
        "con PoloLogs quedó **pausada**. No podés seguir hablando con la IA "
        f"en este ticket hasta que un encargado lo reanude. {INSTRUCCION_REANUDAR}"
    )


def compose_takeover_ack():
    return (
        "Entendido. A partir de ahora el ticket queda en manos del equipo; "
        f"PoloLogs deja de responder automáticamente. {INSTRUCCION_REANUDAR}"
    )


INSTRUCCION_REANUDAR = (
    "Si un administrador quiere que PoloLogs vuelva a intervenir, puede "
    "escribir '@PoloLogs reanudar' aquí o usar /ai_reanudar en este canal."
)


def compose_resume_ack():
    return (
        "✅ Listo: PoloLogs vuelve a intervenir en este ticket. "
        "La reanudación la hizo un administrador; si querés pausarlo de nuevo, "
        "usá /ai_pausar en este canal."
    )


def compose_result(config=None, guild_id=0):
    """Mensaje de aprobación de la etapa escrita con las normativas."""
    config = config or {}
    solicitar = config.get("solicitar_entrevista_channel_id", 1381196984324456458)
    normativas = config.get(
        "normativas_channel_ids", [1307595355721961563, 1396043126233104404]
    )
    # Fallback al guild de Polo Norte solo si no se recibió el real.
    guild = guild_id or config.get("guild_id") or 1305788361679573022
    base = f"https://discord.com/channels/{guild}"
    enlaces = [f"• Solicitar entrevista: {base}/{solicitar}"]
    enlaces += [f"• Normativas: {base}/{canal}" for canal in normativas]
    return (
        "✅ **Postulación escrita aprobada.**\n"
        "Quedás listo para la fase de entrevista.\n"
        "Estudiá las normativas y solicitá entrevista en un plazo de **48 horas** "
        "etiquetando al rol de entrevistador en tu canal correspondiente:\n"
        + "\n".join(enlaces)
    )


def compose_rejection():
    """Rechazo decidido por un entrevistador. Sin motivo interno."""
    return (
        "Gracias por tu postulación. En esta ocasión no vamos a continuar "
        "con el proceso. Podés volver a postularte más adelante."
    )


def compose_escalation(config=None, mencionar_entrevistador=True):
    config = config or {}
    mencion = ""
    if mencionar_entrevistador:
        role_id = config.get("interviewer_role_id", 1307612928211554386)
        mencion = f"<@&{role_id}> "
    return (
        f"{mencion}Tu postulación fue derivada a revisión del equipo. "
        f"Un encargado continuará contigo en este ticket. {INSTRUCCION_REANUDAR}"
    )


def compose_recordatorio_24h(user_id, horas_restantes):
    """Aviso único al postulante: ya puede pedir otra entrevista."""
    return (
        f"⏰ Hola <@{user_id}>: ya podés solicitar una nueva entrevista. "
        f"Te quedan aproximadamente **{horas_restantes} hs** dentro del plazo "
        f"informado al finalizar la anterior. Cuando puedas, pedila en el canal "
        f"correspondiente así la retomamos."
    )


def compose_recordatorio_48h(config=None):
    """Aviso único al rol entrevistador al vencer las 48 hs (sin cierre auto)."""
    config = config or {}
    role_id = config.get("interviewer_role_id", 1307612928211554386)
    nombre = config.get("recordatorio_48h_channel_name", "espera-entrevista-48h")
    return (
        f"<@&{role_id}> Pasaron **48 hs** desde la última entrevista sin que "
        f"se solicitara una nueva. El ticket fue renombrado a `{nombre}`.\n"
        f"Recomendación: cerrar el ticket. Es solo una recomendación: el cierre "
        f"queda a criterio del entrevistador y el bot no lo cierra automáticamente."
    )


def validar_mensaje(contenido, proposito, config=None, aprobacion_validada=False):
    """Devuelve (ok, motivo). Bloquea salidas inseguras antes de enviarlas."""
    if proposito not in PROPOSITOS:
        return False, "proposito_no_permitido"
    if not isinstance(contenido, str) or not contenido.strip():
        return False, "contenido_vacio"
    if len(contenido) > int((config or {}).get("max_outbound_chars", 1200)):
        return False, "contenido_demasiado_largo"
    # Los enlaces a canales del servidor contienen snowflakes públicos:
    # se excluyen del control de IDs antes de validar.
    contenido_a_revisar = _URL.sub(" ", contenido)
    if _MENCION.search(contenido):
        permitido = False
        if config is not None:
            rol = f"<@&{config.get('interviewer_role_id')}>"
            if proposito in ("ESCALATION", "RECORDATORIO_48H") and rol in contenido:
                permitido = True
            elif (proposito == "RECORDATORIO_24H"
                  and f"<@{config.get('recordatorio_user_id')}>" in contenido):
                permitido = True
        if not permitido:
            return False, "mencion_no_autorizada"
        # La mención autorizada es información pública del servidor, no un ID
        # interno filtrado.
        contenido_a_revisar = _MENCION.sub(" ", contenido_a_revisar)
    if _ID_INTERNO.search(contenido_a_revisar):
        return False, "id_interno"
    if _PROHIBIDAS.search(contenido):
        return False, "informacion_interna"
    if _RECHAZO.search(contenido):
        return False, "rechazo_automatico"
    if _APROBACION.search(contenido) and not (
        proposito == "RESULT_APPROVED" and aprobacion_validada
    ):
        # Informar que NO está aprobada es seguro; afirmar lo contrario no.
        informa_negativo = bool(re.search(
            r"\bno\s+(?:est[aá]\s+)?(?:aprobad|aceptad)|todav[ií]a\s+no",
            contenido, re.IGNORECASE,
        ))
        if not informa_negativo:
            return False, "aprobacion_no_validada"
    return True, None
