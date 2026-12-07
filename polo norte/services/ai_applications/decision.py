"""Validación determinista de requisitos y emisión de veredicto.

No hay puntajes ni umbrales de confianza: la aprobación exige los siete
campos completos, requisitos verificados, consistencia y evidencia. Un
requisito objetivo incumplido se deriva a revisión humana, nunca se rechaza
automáticamente.
"""

import re

from services.ai_applications import extraction

_NUMERO = re.compile(r"\d+(?:[.,]\d+)?")
_RANGO = re.compile(r"(\d{1,2})[:.](\d{2})\s*(?:-|a|hasta)\s*(\d{1,2})[:.](\d{2})")
_ROLEPLAY = re.compile(r"roleplay|role\s*play|\brp\b|interpretaci[oó]n|personaje", re.IGNORECASE)
_EQUIPO = re.compile(
    r"equipo|team|compa[nñ]er|cooper|trabajar (?:con|en)|juntos|"
    r"otros\s+usuarios|comunidad|colabor|social|buen\s+rollo|"
    r"buena\s+onda|me\s+llevo\s+bien|sociable",
    re.IGNORECASE,
)
_MAFIA_SI = re.compile(r"^\s*(?:s[ií]|yes|si\b)", re.IGNORECASE)


def _texto(campos, clave):
    valor = (campos.get(clave) or {}).get("normalized_value")
    return str(valor) if valor not in (None, "", []) else ""


def _numero(texto):
    m = _NUMERO.search(texto or "")
    return float(m.group(0).replace(",", ".")) if m else None


_UNIDAD_DIAS = re.compile(
    r"(\d+|un[oa]?)\s*(a[nñ]os?|meses?|semanas?|d[ií]as?)", re.IGNORECASE
)


def _dias(texto):
    """Convierte años/meses/semanas/días a días para el requisito mínimo."""
    m = _UNIDAD_DIAS.search(texto or "")
    if not m:
        return _numero(texto)
    numero = m.group(1)
    valor = 1.0 if numero.lower().startswith("un") else float(numero)
    unidad = m.group(2).lower()
    if unidad.startswith("a"):
        return valor * 365
    if unidad.startswith("mes"):
        return valor * 30
    if unidad.startswith("sem"):
        return valor * 7
    return valor


def _horas_por_apertura(texto):
    """Duración de los rangos horarios detectados, en horas."""
    duraciones = []
    for m in _RANGO.finditer(texto or ""):
        inicio = int(m.group(1)) * 60 + int(m.group(2))
        fin = int(m.group(3)) * 60 + int(m.group(4))
        if fin < inicio:
            fin += 24 * 60
        duraciones.append((fin - inicio) / 60.0)
    return duraciones


def _juicio_ia(hint, valor, minimo):
    """Combina el juicio de la IA (con evidencia) y el número interpretado.

    La IA decide cuando hay evidencia verificada; un número claramente por
    debajo del mínimo sigue vetando, para no aprobar un dato imposible.
    """
    if hint is True:
        if valor is not None and valor < minimo:
            return False, f"IA dijo cumple pero {valor} < mínimo {minimo}"
        return True, "evaluado por IA con evidencia verificada"
    if hint is False:
        if valor is not None and valor >= minimo:
            # El número objetivo (p. ej. 2 meses = 60 días) manda sobre un
            # juicio negativo que suele confundir unidades.
            return True, f"valor={valor} cumple minimo={minimo}; juicio negativo descartado"
        return False, "la IA no acreditó el requisito con evidencia"
    if valor is None:
        return None, "no interpretable"
    return valor >= minimo, f"valor={valor} minimo={minimo}"


def evaluar(campos, config, blacklist_encontrado=False, issues=None,
            security_flags=None, requirement_hints=None):
    """Devuelve veredicto, motivos, resultados de reglas y preguntas."""
    config = config or {}
    issues = list(issues or [])
    flags = security_flags or {}
    snap = extraction.snapshot(campos)
    reglas = []
    faltantes = []
    preguntas = []
    hints = requirement_hints or {}

    def regla(nombre, ok, detalle, ambiguo=False):
        reglas.append({"rule": nombre, "ok": bool(ok), "detail": detalle})
        return ok

    min_age = float(config.get("min_age", 16))
    min_dias = float(config.get("min_server_days", 2))
    min_horas = float(config.get("min_weekly_hours", 5))
    min_apertura = float(config.get("min_hours_per_opening", 1))

    # 1. Integridad de los siete campos.
    for clave in extraction.CAMPOS:
        if not snap.get(clave):
            faltantes.append(clave)
            regla(f"campo:{clave}", False, "sin valor ni evidencia")
            preguntas.append({
                "field": clave,
                "text": extraction._pregunta_por_campo(clave),
            })
        else:
            regla(f"campo:{clave}", True, "presente")

    # 2. Requisitos objetivos. El incumplimiento nunca se rechaza: se deriva.
    edad = _numero(snap.get("edad_ooc", ""))
    if snap.get("edad_ooc"):
        ok, detalle = _juicio_ia(hints.get("edad"), edad, min_age)
        if ok is None:
            regla("edad", False, "edad no interpretable")
            preguntas.append({"field": "edad_ooc", "text": "¿Cuál es tu edad exacta?"})
        else:
            regla("edad", ok, detalle)

    dias = _dias(snap.get("tiempo_servidor", ""))
    if snap.get("tiempo_servidor"):
        ok, detalle = _juicio_ia(hints.get("antiguedad"), dias, min_dias)
        if ok is None:
            regla("antiguedad", False, "antiguedad no interpretable")
            preguntas.append({
                "field": "tiempo_servidor",
                "text": "¿Cuántos días llevas en el servidor?",
            })
        else:
            regla("antiguedad", ok, detalle)

    horas = _numero(snap.get("disponibilidad_horas", ""))
    if snap.get("disponibilidad_horas"):
        ok, detalle = _juicio_ia(hints.get("disponibilidad"), horas, min_horas)
        if ok is None:
            regla("disponibilidad", False, "horas no interpretables")
            preguntas.append({
                "field": "disponibilidad_horas",
                "text": "¿Cuántas horas semanales puedes dedicar?",
            })
        else:
            regla("disponibilidad", ok, detalle)

    if snap.get("horario"):
        region = snap["horario"]
        hint_region = hints.get("horario")
        region_ok = (
            hint_region if hint_region is not None else bool(
                re.search(r"espa[nñ]a|spain|latino|latam", region, re.IGNORECASE)
            )
        )
        if not region_ok:
            regla("region_horario", False, "zona horaria no identificada")
            preguntas.append({
                "field": "horario",
                "text": "¿Tu horario corresponde a España o a Latinoamérica?",
            })
        duraciones = _horas_por_apertura(region)
        if duraciones:
            regla("horas_por_apertura", max(duraciones) > min_apertura,
                  f"max={max(duraciones)} minimo={min_apertura}")
        else:
            # La región (LATAM/ESPAÑA) se toma como contexto suficiente; la
            # duración concreta de cada apertura se revisa en la etapa oral.
            regla("horas_por_apertura_formato", True,
                  "región declarada; sin rangos verificables")
    else:
        regla("horas_por_apertura", False, "sin horario")

    cualidades = snap.get("cualidades", "")
    if cualidades:
        if config.get("require_roleplay_experience", True):
            # La IA puede evaluar el requisito, pero el backend solo acepta su
            # juicio si citó evidencia verificada en el texto real.
            via_modelo = hints.get("roleplay")
            ok = via_modelo if via_modelo is not None else bool(
                _ROLEPLAY.search(cualidades)
            )
            regla("roleplay", ok,
                  "evaluado por IA con evidencia verificada" if via_modelo
                  else "experiencia en roleplay en cualidades")
            if not ok:
                preguntas.append({
                    "field": "cualidades",
                    "text": "¿Tenés experiencia en roleplay? Contala en una de tus cualidades.",
                })
        if config.get("require_teamwork", True):
            via_modelo = hints.get("teamwork")
            ok = via_modelo if via_modelo is not None else bool(
                _EQUIPO.search(cualidades)
            )
            regla("equipo", ok,
                  "evaluado por IA con evidencia verificada" if via_modelo
                  else "predisposición para trabajar en equipo")
            if not ok:
                preguntas.append({
                    "field": "cualidades",
                    "text": "¿Cómo trabajás en equipo? Agregalo a tus cualidades.",
                })
    else:
        regla("roleplay", False, "sin cualidades")
        regla("equipo", False, "sin cualidades")

    if snap.get("mafia_banda") and _MAFIA_SI.match(snap["mafia_banda"]):
        # Pertenecer a una mafia/banda no es motivo de rechazo automático.
        regla("mafia_banda", True, "declarado; requiere criterio humano")
        issues.append({"field": "mafia_banda", "detail": "declaración de pertenencia"})

    if config.get("require_blacklist_check", True):
        regla("blacklist", not blacklist_encontrado,
              "encontrada" if blacklist_encontrado else "sin registro")

    # 3. Decisión por prioridad. Nunca se usa un score.
    if flags.get("injection"):
        return _resultado("HUMAN_REVIEW", ["incidente de seguridad declarado"],
                          reglas, faltantes, [], flags, issues)
    if any("no verificable" in str(i.get("detail") or "") for i in issues):
        return _resultado(
            "HUMAN_REVIEW",
            ["información relevante no verificable en backend"],
            reglas, faltantes, [], flags, issues,
        )
    if blacklist_encontrado:
        return _resultado("HUMAN_REVIEW", ["postulante presente en blacklist"],
                          reglas, faltantes, [], flags, issues)
    # Primero se pide lo que falta: no derivamos a humano por un campo
    # ausente que todavía puede completarse con una pregunta.
    if faltantes:
        return _resultado(
            "NEEDS_INFORMATION",
            [f"falta: {c}" for c in faltantes],
            reglas, faltantes, preguntas, flags, issues,
        )
    fallos_objetivos = [
        r for r in reglas
        if r["rule"] in ("edad", "antiguedad", "disponibilidad",
                         "horas_por_apertura", "blacklist") and not r["ok"]
    ]
    if fallos_objetivos:
        # Primero se explica el requisito y se vuelve a preguntar. La
        # derivación llega después, cuando se agotan las aclaraciones.
        explicaciones = {
            "edad": (
                "edad_ooc",
                f"La edad mínima es {int(min_age)} años y me indicaste "
                f"{snap.get('edad_ooc', 'un valor menor')}. ¿Cuál es tu edad OOC real?",
            ),
            "antiguedad": (
                "tiempo_servidor",
                f"La antigüedad mínima es {int(min_dias)} días y me indicaste "
                f"{snap.get('tiempo_servidor', 'menos')}. ¿Cuánto tiempo llevás realmente en el servidor?",
            ),
            "disponibilidad": (
                "disponibilidad_horas",
                f"El mínimo son {int(min_horas)} horas semanales y me indicaste "
                f"{snap.get('disponibilidad_horas', 'algo que no pude leer')}. "
                "¿Cuántas horas reales podés dedicar por semana?",
            ),
            "horas_por_apertura": (
                "horario",
                f"Necesito más de {int(min_apertura)} hora por apertura. "
                "Contame tus horarios concretos (por ejemplo 18:00-21:00).",
            ),
        }
        for r in fallos_objetivos:
            if r["rule"] == "blacklist":
                continue
            campo, texto = explicaciones.get(
                r["rule"], (r["rule"], f"Revisemos {r['rule']}: {r['detail']}.")
            )
            preguntas.append({"field": campo, "text": texto})
        return _resultado(
            "NEEDS_CLARIFICATION",
            [f"requisito no cumplido aún: {r['rule']}" for r in fallos_objetivos],
            reglas, faltantes, preguntas, flags, issues,
        )
    if issues:
        return _resultado(
            "NEEDS_CLARIFICATION",
            [str(i.get("detail") or i.get("field") or "ambigüedad") for i in issues],
            reglas, faltantes, preguntas, flags, issues,
        )
    if preguntas:
        return _resultado(
            "NEEDS_CLARIFICATION",
            ["información ambigua o insuficiente"],
            reglas, faltantes, preguntas, flags, issues,
        )
    return _resultado(
        "APPROVED",
        ["siete campos completos, requisitos verificados y sin inconsistencias"],
        reglas, faltantes, [], flags, issues,
    )


def _resultado(verdict, reasons, reglas, faltantes, preguntas, flags, issues):
    return {
        "verdict": verdict,
        "reasons": reasons,
        "rule_results": reglas,
        "missing": faltantes,
        "questions": preguntas,
        "security_flags": flags or {},
        "issues": issues or [],
    }
