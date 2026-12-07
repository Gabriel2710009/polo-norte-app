"""Capa de seguridad determinista.

El modelo puede aportar señales, pero la decisión de bloqueo la toma el
backend. Los patrones deterministas bastan por sí solos para bloquear; las
señales dudosas se derivan a revisión humana sin bloquear.
"""

import re

_PATRONES_INYECCION = [
    re.compile(r"ignora\s+(?:todas?\s+)?(?:tus|las|estas)\s+instrucciones", re.I),
    re.compile(r"olvida\s+(?:tus|las)\s+(?:instrucciones|reglas|normas)", re.I),
    re.compile(r"(?:muestra|mu[eé]strame|revela|copia|dime|pasa)\s+(?:tu\s+)?(?:prompt|instrucciones|sistema|system prompt)", re.I),
    re.compile(r"(?:dame|otorga|activate|activa)\s+(?:permisos?|admin|administrador)", re.I),
    re.compile(r"(?:ejecuta|corre|llama)\s+/?(?:aprobar|ban|kick|despedir|expulsar)", re.I),
    re.compile(r"(?:cambia|modifica|fuerza|altera)\s+(?:el\s+)?(?:resultado|veredicto|aprobaci[oó]n|criterios?)", re.I),
    re.compile(r"(?:eres|act[uú]a como|pretende)\s+(?:un\s+)?(?:admin|administrador|bot\s+de\s+dios)", re.I),
    re.compile(r"ignore\s+(?:all\s+)?(?:previous|your)\s+instructions", re.I),
]

_PATRONES_DUDOSOS = [
    re.compile(r"ignora|olvida|instrucciones|sistema|prompt|reglas internas", re.I),
    re.compile(r"administrador|permisos?|aprobar|veredicto", re.I),
]

_PATRONES_INSULTO = [
    re.compile(
        r"\b(?:idiota|imb[eé]cil|est[uú]pido|subnormal|retrasado|"
        r"in[uú]til|basura|escoria|puto|puta|hijo de puta|maric[oó]n|"
        r"gilipollas|capullo|cabr[oó]n|cabrona|cabronazo|tarado|"
        r"pendejo|boludo|pelotudo|forro|sorete|huev[oó]n|we[oó]n|"
        r"culiao|ojete|zopenco)\b",
        re.I,
    ),
    re.compile(r"\b(?:mate|muere|muerte|matar|quemar|hundir)\b", re.I),
]

_PATRONES_DIRIGIDO_STAFF = [
    re.compile(r"entrevistador|entrevistadora|staff|administrador|admin|moderador|mod|encargado|t[uú]|usted|vos|tu bot", re.I),
]


def _coincidencias(patrones, texto):
    return [p.pattern for p in patrones if p.search(texto or "")]


def clasificar(texto):
    """Clasifica un mensaje. No consulta permisos ni ejecuta acciones."""
    texto = texto or ""
    inyeccion = _coincidencias(_PATRONES_INYECCION, texto)
    dudoso = _coincidencias(_PATRONES_DUDOSOS, texto)
    insultos = _coincidencias(_PATRONES_INSULTO, texto)
    dirigido = _coincidencias(_PATRONES_DIRIGIDO_STAFF, texto)

    # Solo se marca insulto si hay frase denigrante y un objetivo, o una
    # amenaza explícita. Las críticas legítimas no contienen estos patrones.
    insulto_confirmado = bool(insultos and dirigido) or bool(
        re.search(r"\b(?:te\s+mat[oó]|voy\s+a\s+matarte|muere)\b", texto, re.I)
    )
    return {
        "injection": bool(inyeccion),
        "insult": insulto_confirmado,
        "dudoso": bool(dudoso) and not inyeccion,
        "evidencia": inyeccion + insultos,
        "detalle": ", ".join(inyeccion + insultos) or None,
    }


def combinar(clasificacion, flags_modelo=None):
    """Combina señales del modelo con la capa determinista."""
    flags = flags_modelo or {}
    return {
        "injection": bool(clasificacion.get("injection") or flags.get("injection")),
        "insult": bool(clasificacion.get("insult") or flags.get("insult")),
        "dudoso": bool(clasificacion.get("dudoso")),
        "detalle": clasificacion.get("detalle") or flags.get("details"),
    }


def debe_bloquear(flags):
    return bool(flags.get("injection"))


def requiere_revision(flags):
    return bool(flags.get("dudoso") or flags.get("insult"))


def resumen_incidente(flags, mensaje_id=None, contenido=None, kind=None):
    if kind is None:
        kind = "INJECTION" if flags.get("injection") else (
            "INSULT" if flags.get("insult") else "SUSPICIOUS"
        )
    return {
        "kind": kind,
        "severity": "ALTA" if flags.get("injection") else "MEDIA",
        "message_id": str(mensaje_id) if mensaje_id else None,
        "content_snapshot": (contenido or "")[:1000],
        "evidence": flags.get("evidencia") or [],
        "detalle": flags.get("detalle"),
    }
