"""Composición y validación de mensajes salientes hacia el postulante.

La IA conversa dentro del ticket, pero el contenido se genera con plantillas
del backend y se valida antes de cualquier envío. Nunca se exponen prompts,
IDs internos, modelos, credenciales ni aprobaciones no validadas.
"""

import re

PROPOSITOS = (
    "QUESTION", "CLARIFICATION", "ACK", "ANSWER", "REPLY",
    "RESULT_APPROVED", "ESCALATION",
)

_ID_INTERNO = re.compile(r"\b\d{15,20}\b")
_MENCION = re.compile(r"<@[&!]?\d+>")
_PROHIBIDAS = re.compile(
    r"system prompt|prompt|instrucciones internas|instrucciones del sistema|"
    r"nemotron|nvidia|api[_ -]?key|token|pipeline|ai[_ -]?score|confidence|"
    r"modelo interno|veredicto interno",
    re.IGNORECASE,
)
_RECHAZO = re.compile(r"rechazad|no apto|no cumples", re.IGNORECASE)
_APROBACION = re.compile(r"aprobad|aceptad", re.IGNORECASE)


class MensajeInvalido(Exception):
    pass


def compose_question(texto):
    return f"Para continuar con tu postulación, necesito que me aclares esto: {texto}"


def compose_clarification(texto):
    return f"Gracias. Detecté algo ambiguo y quiero asegurarme: {texto}"


def compose_ack(resumen=""):
    resumen = (resumen or "").replace("\n", " ").strip()
    extra = f" Sobre: {resumen[:120]}." if resumen else ""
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


def compose_result():
    return (
        "✅ La etapa escrita de tu postulación quedó aprobada. "
        "El siguiente paso es la entrevista oral con el equipo."
    )


def compose_escalation():
    return (
        "Tu postulación fue derivada a revisión del equipo. "
        "Un encargado continuará contigo en este ticket."
    )


def validar_mensaje(contenido, proposito, config=None, aprobacion_validada=False):
    """Devuelve (ok, motivo). Bloquea salidas inseguras antes de enviarlas."""
    if proposito not in PROPOSITOS:
        return False, "proposito_no_permitido"
    if not isinstance(contenido, str) or not contenido.strip():
        return False, "contenido_vacio"
    if len(contenido) > int((config or {}).get("max_outbound_chars", 1200)):
        return False, "contenido_demasiado_largo"
    if _ID_INTERNO.search(contenido) or _MENCION.search(contenido):
        return False, "id_interno_o_mencion"
    if _PROHIBIDAS.search(contenido):
        return False, "informacion_interna"
    if _RECHAZO.search(contenido):
        return False, "rechazo_automatico"
    if _APROBACION.search(contenido) and not (
        proposito == "RESULT_APPROVED" and aprobacion_validada
    ):
        return False, "aprobacion_no_validada"
    return True, None
