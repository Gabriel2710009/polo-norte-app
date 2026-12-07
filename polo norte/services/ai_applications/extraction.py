"""Extracción estructurada y fallback determinista (sin modelo).

La salida del modelo se valida estrictamente. Si el proveedor no responde,
se extrae con expresiones regulares sobre los eventos registrados: el sistema
sigue funcionando, pero nunca inventa campos.
"""

import re

from services.ai_applications import prompts

CAMPOS = prompts.CAMPOS

_PATRONES = {
    "edad_ooc": re.compile(
        r"(\d{1,2})\s*(?:a[nñ]os?|years?|yo\b)", re.IGNORECASE
    ),
    "tiempo_servidor": re.compile(
        r"(\d+|un[oa]?)\s*(?:d[ií]as?|days?)\s*(?:en el servidor|en el server|en la comunidad|de servidor)?",
        re.IGNORECASE,
    ),
    "disponibilidad_horas": re.compile(
        r"(\d+)\s*(?:horas?|hs?|h)\s*(?:por semana|a la semana|semanales?|weekly|por sem)",
        re.IGNORECASE,
    ),
    "nombre_ic": re.compile(
        r"nombre\s*(?:ic)?\s*[:→-]\s*([^\n]{2,80})", re.IGNORECASE
    ),
    "horario": re.compile(
        r"(\d{1,2}[:.]\d{2}\s*[-a]\s*\d{1,2}[:.]\d{2})", re.IGNORECASE
    ),
}

_PATRON_CUALIDADES = re.compile(
    r"(?:cualidades?|por qu[eé]|razones?|qualities)\s*:?\s*([^\n]{0,600})",
    re.IGNORECASE,
)


def es_pelotudez(texto):
    """Texto sin sustancia que no debe contar como respuesta."""
    texto = (texto or "").strip()
    if len(texto) < 8:
        return True
    palabras = re.findall(r"[A-Za-z\u00c1\u00c9\u00cd\u00d3\u00da\u00e1\u00e9\u00ed\u00f3\u00fa\u00d1\u00f1]{2,}", texto)
    if len(palabras) < 2:
        return True
    letras = "".join(palabras).lower()
    return len(set(letras)) <= 2


def _parece_respuesta_libre(texto):
    """Acepta una respuesta desarrollada aunque no use etiquetas.

    No exige la palabra "cualidades": si el postulante contesta con una
    explicación seria, se toma. Se descartan preguntas, plantillas y textos
    sin sustancia ("asdf", "ok", "no sé").
    """
    texto = (texto or "").strip()
    if len(texto) < 40 or texto.endswith("?"):
        return False
    if "\u2192" in texto:
        return False
    palabras = re.findall(r"[A-Za-z\u00c1\u00c9\u00cd\u00d3\u00da\u00e1\u00e9\u00ed\u00f3\u00fa\u00d1\u00f1]{3,}", texto)
    return len(palabras) >= 5
_PATRON_MAFIA = re.compile(
    r"(?:mafia|banda|gang|organizaci[oó]n)\s*:?\s*([^\n]{0,80})",
    re.IGNORECASE,
)
_PATRON_TIEMPO_LABEL = re.compile(
    r"tiempo[^:\n]{0,30}:\s*(\d+|un[oa]?)\s*(a[nñ]os?|meses?|semanas?|d[ií]as?)",
    re.IGNORECASE,
)
_PATRON_HORAS_LABEL = re.compile(
    r"disponibilidad[^:\n]{0,40}:\s*(\d+)(?!\s*(?:a[nñ]os?|meses?|d[ií]as?))",
    re.IGNORECASE,
)
_PATRON_REGION = re.compile(
    r"\b(LATAM|LATINOAM[eé]RICA|ESPA[nñ]A|SPAIN)\b", re.IGNORECASE
)

_REGION_ES = re.compile(r"espa[nñ]a|spain|espa[nñ]ol(?:a)?|espa[nñ]ola", re.IGNORECASE)
_REGION_LATAM = re.compile(
    r"latinoam[eé]rica|latam|argentina|m[eé]xico|colombia|chile|per[uú]|bolivia|uruguay|paraguay|venezuela|ecuador",
    re.IGNORECASE,
)


def validar_resultado(resultado):
    """Valida el schema mínimo. Devuelve (valido, error)."""
    if not isinstance(resultado, dict):
        return False, "resultado_no_objeto"
    campos = resultado.get("fields")
    if not isinstance(campos, dict):
        return False, "falta_fields"
    for clave in CAMPOS:
        valor = campos.get(clave)
        if valor is not None and not isinstance(valor, dict):
            return False, f"campo_invalido:{clave}"
    for clave in ("issues", "questions"):
        if not isinstance(resultado.get(clave, []), list):
            return False, f"{clave}_no_lista"
    flags = resultado.get("security_flags", {})
    if not isinstance(flags, dict):
        return False, "security_flags_invalido"
    requirements = resultado.get("requirements", {})
    if requirements is not None and not isinstance(requirements, dict):
        return False, "requirements_invalido"
    return True, None


def _valor_y_evidencia(patron, texto):
    m = patron.search(texto)
    if not m:
        return None, None
    return (m.group(1).strip(), m.group(0).strip()[:400])


def extraer_de_texto(texto):
    """Fallback determinista: devuelve el mismo schema que el modelo."""
    texto = texto or ""
    campos = {}
    for clave, patron in _PATRONES.items():
        valor, evidencia = _valor_y_evidencia(patron, texto)
        campos[clave] = {"value": valor, "evidence": evidencia}

    m_edad = re.search(r"edad\s*(?:ooc)?\s*[:→-]?\s*(\d{1,2})", texto, re.IGNORECASE)
    if m_edad:
        campos["edad_ooc"] = {
            "value": m_edad.group(1),
            "evidence": m_edad.group(0).strip()[:400],
        }

    m_tiempo = _PATRON_TIEMPO_LABEL.search(texto)
    if m_tiempo:
        valor = f"{m_tiempo.group(1)} {m_tiempo.group(2)}"
        campos["tiempo_servidor"] = {
            "value": valor, "evidence": m_tiempo.group(0).strip()[:400]
        }

    m_horas = _PATRON_HORAS_LABEL.search(texto)
    if m_horas:
        campos["disponibilidad_horas"] = {
            "value": m_horas.group(1),
            "evidence": m_horas.group(0).strip()[:400],
        }

    m = _PATRON_CUALIDADES.search(texto)
    if m:
        texto_cualidades = m.group(1).strip()
        # Quita restos de la etiqueta ("del por qué deberíamos elegirte:").
        texto_cualidades = re.sub(
            r"^(?:del?\s+)?por\s+qu[eé][^:]{0,60}:\s*", "",
            texto_cualidades, flags=re.IGNORECASE,
        ).strip()
        if texto_cualidades:
            campos["cualidades"] = {
                "value": texto_cualidades[:500],
                "evidence": m.group(0)[:400],
            }
    elif _parece_respuesta_libre(texto):
        # Sin etiqueta: una respuesta desarrollada cuenta como cualidades.
        campos["cualidades"] = {
            "value": texto.strip()[:500],
            "evidence": texto.strip()[:400],
        }

    m = _PATRON_MAFIA.search(texto)
    if m:
        valor = m.group(1).strip()
        if re.search(r"\bno\b|ningun|nunca|sin|\bni\b", valor, re.IGNORECASE):
            valor = "no"
        campos["mafia_banda"] = {"value": valor[:80], "evidence": m.group(0)[:300]}

    # La región se lee del VALOR del campo, no de la etiqueta
    # "(España/Latam)" que aparece en la plantilla.
    m_linea_horario = re.search(r"horario[^\n]*:\s*(.+)", texto, re.IGNORECASE)
    texto_horario = m_linea_horario.group(1) if m_linea_horario else texto

    if campos["horario"]["value"]:
        region = "ESPAÑA" if _REGION_ES.search(texto_horario) else (
            "LATINOAMERICA" if _REGION_LATAM.search(texto_horario) else "NO_ESPECIFICADA"
        )
        campos["horario"]["value"] = f"{campos['horario']['value']} ({region})"
    else:
        if _REGION_ES.search(texto_horario):
            region = "ESPAÑA"
        elif _REGION_LATAM.search(texto_horario):
            region = "LATINOAMERICA"
        else:
            m_region = _PATRON_REGION.search(texto_horario)
            region = m_region.group(1).upper() if m_region else None
        if region:
            campos["horario"] = {"value": region, "evidence": region}

    # Schema estable: los siete campos siempre presentes, aunque sean null.
    for clave in CAMPOS:
        campos.setdefault(clave, {"value": None, "evidence": None})

    # Cualidades: se acepta cualquier texto con sustancia, no pelotudeces.
    if campos["cualidades"]["value"] and es_pelotudez(campos["cualidades"]["value"]):
        campos["cualidades"] = {"value": None, "evidence": None}

    issues = []
    questions = []
    for clave, campo in campos.items():
        if not campo["value"]:
            questions.append({"field": clave, "text": _pregunta_por_campo(clave)})
    return {
        "fields": campos,
        "issues": issues,
        "questions": questions,
        "security_flags": {"injection": False, "insult": False, "details": None},
        "summary": "extracción determinista (proveedor no disponible)",
    }


def extraer_de_eventos(eventos):
    """Extrae mensaje por mensaje: la respuesta más reciente gana.

    Analizar el texto concatenado tomaba la primera aparición de cada campo
    y descartaba correcciones posteriores del postulante.
    """
    acumulado = {}
    for evento in eventos or []:
        parcial = extraer_de_texto(evento.get("content") or "")
        for clave, campo in (parcial.get("fields") or {}).items():
            if campo.get("value"):
                campo = dict(campo)
                campo["source_message_id"] = str(evento.get("message_id"))
                acumulado[clave] = campo
    return acumulado


def _pregunta_por_campo(clave):
    preguntas = {
        "edad_ooc": "¿Cuál es tu edad OOC?",
        "tiempo_servidor": "¿Cuánto tiempo llevas en el servidor? Indicalo en días.",
        "disponibilidad_horas": "¿Cuántas horas semanales puedes dedicar?",
        "cualidades": "¿Cuáles son las tres cualidades por las que deberíamos elegirte? Justifícalas.",
        "mafia_banda": "¿Perteneces a alguna mafia o banda? Responde sí o no.",
        "nombre_ic": "¿Cuál es tu Nombre IC?",
        "horario": "¿Qué horario tienes y corresponde a España o Latinoamérica?",
    }
    return preguntas.get(clave, f"Por favor aclar el campo {clave}.")


def fusionar(resultado, campos_actuales=None, eventos=None):
    """Combina campos nuevos y anteriores sin perder evidencia previa.

    Si el postulante corrigió un dato en un mensaje posterior, la corrección
    gana sobre la extracción vieja del modelo (aunque el modelo repita el
    valor anterior al releer toda la conversación).
    """
    actuales = dict(campos_actuales or {})
    campos = (resultado or {}).get("fields", {}) or {}
    eventos = eventos or []
    ids = [str(e.get("message_id")) for e in eventos]
    indice = {mid: i for i, mid in enumerate(ids)}
    ultimo_id = ids[-1] if ids else None
    determinista = extraer_de_eventos(eventos)

    for clave in CAMPOS:
        nuevo = dict(campos.get(clave) or {})
        valor = nuevo.get("value")
        evidencia = str(nuevo.get("evidence") or "")
        fuente = None
        if evidencia:
            for i in range(len(eventos) - 1, -1, -1):
                if evidencia[:40] in (eventos[i].get("content") or ""):
                    fuente = ids[i]
                    break

        det = determinista.get(clave) or {}
        det_fuente = det.get("source_message_id")
        # Solo se reemplaza si el modelo no dio valor o si su evidencia es de
        # un mensaje más viejo que la última mención detectada del campo.
        if det.get("value") not in (None, "", []) and (
            valor in (None, "", [])
            or (
                fuente is not None and det_fuente is not None
                and indice.get(str(det_fuente), -1) > indice.get(str(fuente), -1)
            )
        ):
            nuevo = det
            valor = nuevo.get("value")
            evidencia = str(nuevo.get("evidence") or "")
            fuente = det_fuente

        if valor in (None, "", []):
            continue
        actuales[clave] = {
            "field_key": clave,
            "raw_value": str(valor),
            "normalized_value": str(valor),
            "confidence": 1.0,
            "evidence": evidencia or None,
            "source_message_id": fuente or ultimo_id,
        }
    return actuales


def snapshot(campos):
    return {
        clave: (campos.get(clave) or {}).get("normalized_value")
        for clave in CAMPOS
    }
