import re

def _strip_emoji(line: str) -> str:
    return re.sub(r'^`[^`]+`\s*', '', line).strip()

def extract_items(text: str) -> list[dict]:
    items = []
    for line in text.strip().split("\n"):
        cleaned = _strip_emoji(line)
        if "item" not in cleaned.lower() and "\U0001f52b" not in cleaned and "\u25aa" not in cleaned.lower():
            continue
        m = re.search(r"x(\d+)\s+(.+)", cleaned, re.IGNORECASE)
        if m:
            items.append({"name": m.group(2).strip().rstrip("`"), "quantity": int(m.group(1))})
    return items

def parse_embed(text: str) -> dict:
    result = {
        "action": None, "player": None, "player_raw": None,
        "player_tag": None, "player_src": None,
        "negocio": None, "armario": None,
        "identifier": None,
        "discord": None, "discord_id": None, "stash_id": None,
        "items": [], "coords": None,
    }

    title = text.strip().split("\n")[0].upper() if text.strip() else ""
    if "ARMARIO:" in title and "GUARDADO" in title:
        result["action"] = "STASH"
    elif "ARMARIO:" in title and "RETIRADO" in title:
        result["action"] = "RETRIEVE"
    elif re.search(r"GUARDAR|GUARD\u00d3|METIDO|DEPOSITO|DEP\u00d3SITO", title):
        result["action"] = "STASH"
    elif re.search(r"SACAR|SAC\u00d3|RETIRO", title):
        result["action"] = "RETRIEVE"

    for line in text.split("\n"):
        l = _strip_emoji(line)
        # Formato nuevo: "**Jugador:** valor" (los dos puntos adentro del bold).
        l = re.sub(r"\*\*([^*]+):\*\*", r"**\1**:", l)
        if not l:
            continue

        m = re.search(r"\*\*Jugador\*\*:\s*(.+)", l, re.IGNORECASE)
        if not m:
            m = re.search(r"Jugador:\s*(.+)", l, re.IGNORECASE)
        if m:
            valor_jugador = m.group(1).strip().lstrip("\U0001f60a").strip()
            result["player_raw"] = valor_jugador
            tag_m = re.match(r"\[\#(\d+)\s*\|\s*src\s*(\d+)\]\s*(.+)", valor_jugador)
            if tag_m:
                result["player_tag"] = tag_m.group(1)
                result["player_src"] = tag_m.group(2)
                result["player"] = tag_m.group(3).strip()
            else:
                tag_m = re.match(r"\[(\d+)\]\s*(.+)", valor_jugador)
                if tag_m:
                    result["player_tag"] = tag_m.group(1)
                    result["player"] = tag_m.group(2).strip()
                else:
                    result["player"] = valor_jugador

        m = re.search(r"\*\*Negocio\*\*:\s*(.+)", l, re.IGNORECASE)
        if m:
            result["negocio"] = m.group(1).strip()

        m = re.search(r"\*\*Acci", l, re.IGNORECASE)
        if m:
            accion_m = re.search(r":\s*(.+)", l)
            if accion_m:
                accion_txt = accion_m.group(1).strip().lower()
                if accion_txt.startswith(("meti", "guard")):
                    result["action"] = "STASH"
                elif accion_txt.startswith(("sac", "retir")):
                    result["action"] = "RETRIEVE"

        m = re.search(r"\*\*Objeto\*\*:\s*x?(\d+)?\s*(.+)", l, re.IGNORECASE)
        if m:
            qty = int(m.group(1)) if m.group(1) else 1
            valor_obj = m.group(2).strip()
            codigo_m = re.search(r"(.+?)\s*\(`([^`]+)`\)\s*$", valor_obj)
            nombre_obj = codigo_m.group(2).strip() if codigo_m else valor_obj.strip("`")
            result["items"].append({"name": nombre_obj, "quantity": qty})

        m = re.search(r"\*\*Armario\*\*:\s*(.+)", l, re.IGNORECASE)
        if m:
            result["armario"] = m.group(1).strip()

        m = re.search(r"\*\*Identificador\*\*:\s*(.+)", l, re.IGNORECASE)
        if not m:
            m = re.search(r"Identificador:\s*(.+)", l, re.IGNORECASE)
        if m:
            result["identifier"] = m.group(1).strip()

        m = re.search(r"\*\*Discord\*\*:\s*(.+)", l, re.IGNORECASE)
        if not m:
            m = re.search(r"Discord:\s*(.+)", l, re.IGNORECASE)
        if m:
            raw = m.group(1).strip()
            result["discord"] = raw
            id_m = re.search(r"(\d{17,20})", raw)
            if id_m:
                result["discord_id"] = id_m.group(1)

        m = re.search(r"\*\*ID\*\*:\s*(.+)", l, re.IGNORECASE)
        if not m:
            m = re.search(r"(?:\U0001f522)?\s*ID:\s*(.+)", l, re.IGNORECASE)
        if m:
            result["stash_id"] = m.group(1).strip()

        m = re.search(r"\*\*Item\*\*:\s*x?(\d+)?\s*(.+)", l, re.IGNORECASE)
        if not m:
            m = re.search(r"Item:\s*x?(\d+)?\s*(.+)", l, re.IGNORECASE)
        if m:
            qty = int(m.group(1)) if m.group(1) else 1
            name = m.group(2).strip().rstrip("`")
            result["items"].append({"name": name, "quantity": qty})

        m = re.search(r"\*\*Coordenadas\*\*:\s*(.+)", l, re.IGNORECASE)
        if not m:
            m = re.search(r"Coordenadas:\s*(.+)", l, re.IGNORECASE)
        if m:
            result["coords"] = m.group(1).strip().strip("`")

    if not result.get("stash_id") and (result.get("negocio") or result.get("armario")):
        partes = [p for p in (result.get("negocio"), result.get("armario")) if p]
        result["stash_id"] = ":".join(partes)

    return result
