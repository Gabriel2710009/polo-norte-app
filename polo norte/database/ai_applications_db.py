"""Persistencia de la Fase F1 de PoloLogs AI Applications.

El módulo solo observa: crea/actualiza el estado de cada ticket de
postulación y registra los eventos de mensajes (nuevos, editados y
eliminados). No contiene lógica de IA ni ejecuta acciones sobre Discord.

Usa el pool y los helpers de ``database`` para no duplicar la conexión.
"""

import logging

import database

logger = logging.getLogger("AIApplicationsDB")

_TABLE_APPS = "ai_applications"
_TABLE_EVENTS = "ai_application_events"

VALID_STATES = ("OBSERVANDO", "PAUSADO", "HUMAN_REVIEW", "BLOQUEADO", "ARCHIVADO")
VALID_EVENT_TYPES = ("CREATE", "UPDATE", "DELETE")


def _get_conn():
    return database.get_conn()


def _close_conn(conn):
    database.close_conn(conn)


def _row_to_dict(cur):
    row = cur.fetchone()
    if row:
        cols = [desc[0] for desc in cur.description]
        return dict(zip(cols, row))
    return None


def init():
    """Crea las tablas de F1 de forma idempotente."""
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(f"""
            CREATE TABLE IF NOT EXISTS {_TABLE_APPS} (
                id SERIAL PRIMARY KEY,
                guild_id TEXT NOT NULL,
                channel_id TEXT NOT NULL UNIQUE,
                user_id TEXT,
                state TEXT NOT NULL DEFAULT 'OBSERVANDO'
                    CHECK (state IN ('OBSERVANDO', 'PAUSADO', 'HUMAN_REVIEW',
                                     'BLOQUEADO', 'ARCHIVADO')),
                mode TEXT NOT NULL DEFAULT 'dry_run',
                supervisor_status TEXT DEFAULT 'DESCONOCIDO',
                last_event_hash TEXT,
                last_seen_at TIMESTAMPTZ,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        cur.execute(f"""
            CREATE INDEX IF NOT EXISTS idx_{_TABLE_APPS}_guild
            ON {_TABLE_APPS} (guild_id)
        """)
        cur.execute(f"""
            CREATE INDEX IF NOT EXISTS idx_{_TABLE_APPS}_state
            ON {_TABLE_APPS} (state)
        """)

        cur.execute(f"""
            CREATE TABLE IF NOT EXISTS {_TABLE_EVENTS} (
                id SERIAL PRIMARY KEY,
                application_id INTEGER NOT NULL
                    REFERENCES {_TABLE_APPS} (id) ON DELETE CASCADE,
                message_id TEXT NOT NULL,
                event_type TEXT NOT NULL
                    CHECK (event_type IN ('CREATE', 'UPDATE', 'DELETE')),
                dedup_key TEXT NOT NULL UNIQUE,
                content_hash TEXT,
                version TEXT DEFAULT '',
                author_id TEXT,
                author_is_staff BOOLEAN NOT NULL DEFAULT FALSE,
                autor_categoria TEXT NOT NULL DEFAULT 'POSTULANTE',
                content TEXT,
                occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                processed_at TIMESTAMPTZ,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        cur.execute(f"""
            CREATE INDEX IF NOT EXISTS idx_{_TABLE_EVENTS}_app_occ
            ON {_TABLE_EVENTS} (application_id, occurred_at)
        """)
        cur.execute(f"""
            CREATE INDEX IF NOT EXISTS idx_{_TABLE_EVENTS}_message
            ON {_TABLE_EVENTS} (message_id)
        """)
        cur.execute(f"""
            CREATE INDEX IF NOT EXISTS idx_{_TABLE_EVENTS}_pending
            ON {_TABLE_EVENTS} (processed_at) WHERE processed_at IS NULL
        """)

        # Columnas añadidas en F2-F7. ADD COLUMN IF NOT EXISTS mantiene la
        # compatibilidad con una base ya iniciada en F1.
        columnas_apps = {
            "verdict": "TEXT",
            "clarification_attempts": "INTEGER NOT NULL DEFAULT 0",
            "last_analysis_at": "TIMESTAMPTZ",
            "blocked_at": "TIMESTAMPTZ",
            "blocked_reason": "TEXT",
            "blocked_by": "TEXT",
            "archived_at": "TIMESTAMPTZ",
            "purge_after": "TIMESTAMPTZ",
            "role_temp_assigned": "BOOLEAN NOT NULL DEFAULT FALSE",
            "channel_renamed": "BOOLEAN NOT NULL DEFAULT FALSE",
            "incident_count": "INTEGER NOT NULL DEFAULT 0",
            "provider_failures": "INTEGER NOT NULL DEFAULT 0",
            "stage": "TEXT",
        }
        for nombre, tipo in columnas_apps.items():
            cur.execute(
                f"ALTER TABLE {_TABLE_APPS} ADD COLUMN IF NOT EXISTS {nombre} {tipo}"
            )
        cur.execute(
            f"ALTER TABLE {_TABLE_EVENTS} ADD COLUMN IF NOT EXISTS purged_at TIMESTAMPTZ"
        )
        cur.execute(
            f"ALTER TABLE {_TABLE_EVENTS} ADD COLUMN IF NOT EXISTS "
            "autor_categoria TEXT NOT NULL DEFAULT 'POSTULANTE'"
        )

        cur.execute(f"""
            CREATE TABLE IF NOT EXISTS ai_application_fields (
                id SERIAL PRIMARY KEY,
                application_id INTEGER NOT NULL
                    REFERENCES {_TABLE_APPS} (id) ON DELETE CASCADE,
                field_key TEXT NOT NULL,
                raw_value TEXT,
                normalized_value TEXT,
                confidence NUMERIC,
                evidence TEXT,
                source_message_id TEXT,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (application_id, field_key)
            )
        """)
        cur.execute(f"""
            CREATE TABLE IF NOT EXISTS ai_application_questions (
                id SERIAL PRIMARY KEY,
                application_id INTEGER NOT NULL
                    REFERENCES {_TABLE_APPS} (id) ON DELETE CASCADE,
                field_key TEXT NOT NULL,
                question_text TEXT NOT NULL,
                asked_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                answered_at TIMESTAMPTZ,
                message_id TEXT,
                UNIQUE (application_id, field_key, question_text)
            )
        """)
        cur.execute(f"""
            CREATE TABLE IF NOT EXISTS ai_application_decisions (
                id SERIAL PRIMARY KEY,
                application_id INTEGER NOT NULL
                    REFERENCES {_TABLE_APPS} (id) ON DELETE CASCADE,
                verdict TEXT NOT NULL,
                reasons JSONB NOT NULL DEFAULT '[]'::jsonb,
                rule_results JSONB NOT NULL DEFAULT '[]'::jsonb,
                fields_snapshot JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                model TEXT,
                prompt_version TEXT,
                input_hash TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        cur.execute(f"""
            CREATE INDEX IF NOT EXISTS idx_ai_decisions_app
            ON ai_application_decisions (application_id, created_at DESC)
        """)
        cur.execute(f"""
            CREATE TABLE IF NOT EXISTS ai_application_incidents (
                id SERIAL PRIMARY KEY,
                application_id INTEGER NOT NULL
                    REFERENCES {_TABLE_APPS} (id) ON DELETE CASCADE,
                kind TEXT NOT NULL CHECK (kind IN ('INJECTION', 'INSULT', 'SUSPICIOUS')),
                severity TEXT NOT NULL DEFAULT 'MEDIA',
                message_id TEXT,
                content_snapshot TEXT,
                evidence JSONB NOT NULL DEFAULT '[]'::jsonb,
                state TEXT NOT NULL DEFAULT 'ABIERTO'
                    CHECK (state IN ('ABIERTO', 'RESUELTO', 'DERIVADO')),
                handled_by TEXT,
                handled_at TIMESTAMPTZ,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        cur.execute(f"""
            CREATE TABLE IF NOT EXISTS ai_application_actions (
                id SERIAL PRIMARY KEY,
                application_id INTEGER NOT NULL
                    REFERENCES {_TABLE_APPS} (id) ON DELETE CASCADE,
                action_type TEXT NOT NULL,
                target_id TEXT,
                status TEXT NOT NULL DEFAULT 'SIMULADO',
                error TEXT,
                payload TEXT,
                reply_message_id TEXT,
                idempotency_key TEXT NOT NULL UNIQUE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                executed_at TIMESTAMPTZ
            )
        """)
        # Los ALTER van DESPUÉS del CREATE: en una BD vacía, ejecutarlos antes
        # falla con "relation does not exist" y revierte toda la transacción.
        cur.execute(
            "ALTER TABLE ai_application_actions ADD COLUMN IF NOT EXISTS payload TEXT"
        )
        cur.execute(
            "ALTER TABLE ai_application_actions ADD COLUMN IF NOT EXISTS "
            "reply_message_id TEXT"
        )
        conn.commit()
        logger.info("Tablas de AI Applications F2-F7 listas (PostgreSQL)")
    except Exception as e:
        conn.rollback()
        logger.error("Error creando tablas de AI Applications: %s", e)
        raise
    finally:
        cur.close()
        _close_conn(conn)


def asegurar_aplicacion(guild_id, channel_id, user_id=None, mode="dry_run",
                        supervisor_status=None):
    """Crea o actualiza el estado del ticket. Idempotente por ``channel_id``."""
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            f"""
            INSERT INTO {_TABLE_APPS}
                (guild_id, channel_id, user_id, mode, supervisor_status, last_seen_at)
            VALUES (%s, %s, %s, %s, %s, NOW())
            ON CONFLICT (channel_id) DO UPDATE SET
                guild_id = EXCLUDED.guild_id,
                user_id = COALESCE(EXCLUDED.user_id, {_TABLE_APPS}.user_id),
                mode = EXCLUDED.mode,
                supervisor_status = COALESCE(
                    EXCLUDED.supervisor_status, {_TABLE_APPS}.supervisor_status
                ),
                last_seen_at = NOW(),
                updated_at = NOW()
            RETURNING *
            """,
            (
                str(guild_id or "0"),
                str(channel_id),
                str(user_id) if user_id is not None else None,
                str(mode or "dry_run"),
                supervisor_status,
            ),
        )
        fila = _row_to_dict(cur)
        conn.commit()
        return fila
    except Exception as e:
        conn.rollback()
        logger.warning("Error asegurando aplicación channel=%s: %s", channel_id, e)
        raise
    finally:
        cur.close()
        _close_conn(conn)


def obtener_aplicacion(channel_id):
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(f"SELECT * FROM {_TABLE_APPS} WHERE channel_id = %s", (str(channel_id),))
        return _row_to_dict(cur)
    finally:
        cur.close()
        _close_conn(conn)


def registrar_evento(application_id, message_id, event_type, dedup_key,
                     content_hash=None, version="", author_id=None,
                     author_is_staff=False, content=None, occurred_at=None,
                     autor_categoria="POSTULANTE"):
    """Inserta un evento. Devuelve su id o ``None`` si ya estaba registrado."""
    if event_type not in VALID_EVENT_TYPES:
        raise ValueError(f"Tipo de evento inválido: {event_type}")

    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            f"""
            INSERT INTO {_TABLE_EVENTS}
                (application_id, message_id, event_type, dedup_key, content_hash,
                 version, author_id, author_is_staff, autor_categoria, content, occurred_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (dedup_key) DO NOTHING
            RETURNING id
            """,
            (
                application_id,
                str(message_id),
                event_type,
                dedup_key,
                content_hash,
                version or "",
                str(author_id) if author_id is not None else None,
                bool(author_is_staff),
                autor_categoria or "POSTULANTE",
                content,
                occurred_at,
            ),
        )
        fila = cur.fetchone()
        if fila is None:
            conn.commit()
            return None
        event_id = fila[0]
        cur.execute(
            f"""
            UPDATE {_TABLE_APPS}
            SET last_event_hash = %s, last_seen_at = NOW(), updated_at = NOW()
            WHERE id = %s
            """,
            (content_hash, application_id),
        )
        conn.commit()
        return event_id
    except Exception as e:
        conn.rollback()
        logger.warning("Error registrando evento message=%s: %s", message_id, e)
        raise
    finally:
        cur.close()
        _close_conn(conn)


def marcar_procesados(event_ids):
    ids = list(event_ids)
    if not ids:
        return 0
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            f"""
            UPDATE {_TABLE_EVENTS}
            SET processed_at = NOW()
            WHERE id = ANY(%s) AND processed_at IS NULL
            """,
            (ids,),
        )
        total = cur.rowcount
        conn.commit()
        return total
    except Exception as e:
        conn.rollback()
        logger.warning("Error marcando eventos procesados: %s", e)
        raise
    finally:
        cur.close()
        _close_conn(conn)


def marcar_procesados_por_aplicacion(application_id):
    """Usado al recuperar eventos pendientes tras un reinicio."""
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            f"""
            UPDATE {_TABLE_EVENTS}
            SET processed_at = NOW()
            WHERE application_id = %s AND processed_at IS NULL
            """,
            (application_id,),
        )
        total = cur.rowcount
        conn.commit()
        return total
    except Exception as e:
        conn.rollback()
        logger.warning("Error recuperando eventos pendientes app=%s: %s", application_id, e)
        raise
    finally:
        cur.close()
        _close_conn(conn)


def listar_pendientes():
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            f"""
            SELECT application_id, COUNT(*) AS total
            FROM {_TABLE_EVENTS}
            WHERE processed_at IS NULL
            GROUP BY application_id
            """
        )
        cols = [desc[0] for desc in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        cur.close()
        _close_conn(conn)


def estado_resumen():
    """Contadores para /ai_estado."""
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            f"""
            SELECT
                (SELECT COUNT(*) FROM {_TABLE_APPS}) AS aplicaciones,
                (SELECT COUNT(*) FROM {_TABLE_EVENTS}) AS eventos,
                (SELECT COUNT(*) FROM {_TABLE_EVENTS}
                  WHERE processed_at IS NULL) AS pendientes,
                (SELECT MAX(occurred_at) FROM {_TABLE_EVENTS}) AS ultimo_evento,
                (SELECT COUNT(*) FROM ai_application_decisions) AS decisiones,
                (SELECT COUNT(*) FROM ai_application_incidents
                  WHERE state = 'ABIERTO') AS incidentes_abiertos,
                (SELECT COUNT(*) FROM ai_application_actions) AS acciones,
                (SELECT COUNT(*) FROM {_TABLE_APPS}
                  WHERE stage = 'ESCRITO_APROBADO') AS aprobados_escrito
            """
        )
        return _row_to_dict(cur) or {}
    finally:
        cur.close()
        _close_conn(conn)


# ── F2-F7: estado, campos, decisiones, seguridad y auditoría ────────────────

_COLUMNAS_EDITABLES = {
    "state", "verdict", "clarification_attempts", "last_analysis_at",
    "blocked_at", "blocked_reason", "blocked_by", "archived_at",
    "purge_after", "role_temp_assigned", "channel_renamed", "incident_count",
    "user_id", "supervisor_status", "last_event_hash", "provider_failures",
    "stage",
}


def _rows_to_list(cur):
    cols = [desc[0] for desc in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def obtener_aplicacion_por_id(application_id):
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(f"SELECT * FROM {_TABLE_APPS} WHERE id = %s", (application_id,))
        return _row_to_dict(cur)
    finally:
        cur.close()
        _close_conn(conn)


def actualizar_aplicacion(application_id, **cambios):
    """Actualiza solo columnas permitidas. Devuelve la fila resultante."""
    pares = {k: v for k, v in cambios.items() if k in _COLUMNAS_EDITABLES}
    if not pares:
        return obtener_aplicacion_por_id(application_id)
    setters = ", ".join(f"{k} = %s" for k in pares)
    valores = list(pares.values()) + [application_id]
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            f"UPDATE {_TABLE_APPS} SET {setters}, updated_at = NOW() "
            "WHERE id = %s RETURNING *",
            valores,
        )
        fila = _row_to_dict(cur)
        conn.commit()
        return fila
    except Exception as e:
        conn.rollback()
        logger.warning("Error actualizando aplicación %s: %s", application_id, e)
        raise
    finally:
        cur.close()
        _close_conn(conn)


def listar_activas():
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            f"SELECT * FROM {_TABLE_APPS} WHERE archived_at IS NULL ORDER BY id DESC"
        )
        return _rows_to_list(cur)
    finally:
        cur.close()
        _close_conn(conn)


def guardar_campo(application_id, field_key, raw_value, normalized_value=None,
                  confidence=None, evidence=None, source_message_id=None):
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO ai_application_fields
                (application_id, field_key, raw_value, normalized_value,
                 confidence, evidence, source_message_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (application_id, field_key) DO UPDATE SET
                raw_value = EXCLUDED.raw_value,
                normalized_value = EXCLUDED.normalized_value,
                confidence = EXCLUDED.confidence,
                evidence = EXCLUDED.evidence,
                source_message_id = EXCLUDED.source_message_id,
                updated_at = NOW()
            """,
            (application_id, field_key, raw_value, normalized_value,
             confidence, evidence, str(source_message_id) if source_message_id else None),
        )
        conn.commit()
    except Exception as e:
        conn.rollback()
        logger.warning("Error guardando campo %s: %s", field_key, e)
        raise
    finally:
        cur.close()
        _close_conn(conn)


def obtener_campos(application_id):
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT * FROM ai_application_fields WHERE application_id = %s",
            (application_id,),
        )
        campos = {}
        for fila in _rows_to_list(cur):
            if fila.get("confidence") is not None:
                fila["confidence"] = float(fila["confidence"])
            campos[fila["field_key"]] = fila
        return campos
    finally:
        cur.close()
        _close_conn(conn)


def registrar_pregunta(application_id, field_key, question_text, message_id=None):
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO ai_application_questions
                (application_id, field_key, question_text, message_id)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (application_id, field_key, question_text) DO NOTHING
            RETURNING id
            """,
            (application_id, field_key, question_text, message_id),
        )
        fila = cur.fetchone()
        conn.commit()
        return fila[0] if fila else None
    except Exception as e:
        conn.rollback()
        logger.warning("Error registrando pregunta: %s", e)
        raise
    finally:
        cur.close()
        _close_conn(conn)


def marcar_pregunta_respondida(pregunta_id):
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "UPDATE ai_application_questions SET answered_at = NOW() WHERE id = %s",
            (pregunta_id,),
        )
        conn.commit()
    except Exception as e:
        conn.rollback()
        logger.warning("Error marcando pregunta respondida: %s", e)
    finally:
        cur.close()
        _close_conn(conn)


def obtener_preguntas(application_id):
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT * FROM ai_application_questions WHERE application_id = %s "
            "ORDER BY asked_at",
            (application_id,),
        )
        return _rows_to_list(cur)
    finally:
        cur.close()
        _close_conn(conn)


def guardar_decision(application_id, verdict, reasons, rule_results,
                     fields_snapshot, model, prompt_version, input_hash):
    import json
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO ai_application_decisions
                (application_id, verdict, reasons, rule_results, fields_snapshot,
                 model, prompt_version, input_hash)
            VALUES (%s, %s, %s::jsonb, %s::jsonb, %s::jsonb, %s, %s, %s)
            RETURNING id
            """,
            (
                application_id, verdict,
                json.dumps(reasons or [], ensure_ascii=False),
                json.dumps(rule_results or [], ensure_ascii=False),
                json.dumps(fields_snapshot or {}, ensure_ascii=False, default=str),
                model, prompt_version, input_hash,
            ),
        )
        decision_id = cur.fetchone()[0]
        conn.commit()
        return decision_id
    except Exception as e:
        conn.rollback()
        logger.warning("Error guardando decisión: %s", e)
        raise
    finally:
        cur.close()
        _close_conn(conn)


def ultima_decision(application_id):
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT * FROM ai_application_decisions WHERE application_id = %s "
            "ORDER BY created_at DESC LIMIT 1",
            (application_id,),
        )
        return _row_to_dict(cur)
    finally:
        cur.close()
        _close_conn(conn)


def registrar_incidente(application_id, kind, severity, message_id,
                        content_snapshot, evidence=None):
    import json
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO ai_application_incidents
                (application_id, kind, severity, message_id, content_snapshot, evidence)
            VALUES (%s, %s, %s, %s, %s, %s::jsonb)
            RETURNING id
            """,
            (
                application_id, kind, severity,
                str(message_id) if message_id else None,
                content_snapshot,
                json.dumps(evidence or [], ensure_ascii=False, default=str),
            ),
        )
        incidente_id = cur.fetchone()[0]
        conn.commit()
        return incidente_id
    except Exception as e:
        conn.rollback()
        logger.warning("Error registrando incidente: %s", e)
        raise
    finally:
        cur.close()
        _close_conn(conn)


def actualizar_incidente(incidente_id, state, handled_by=None):
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "UPDATE ai_application_incidents SET state = %s, handled_by = %s, "
            "handled_at = NOW() WHERE id = %s",
            (state, str(handled_by) if handled_by else None, incidente_id),
        )
        conn.commit()
    except Exception as e:
        conn.rollback()
        logger.warning("Error actualizando incidente: %s", e)
    finally:
        cur.close()
        _close_conn(conn)


def listar_incidentes(application_id=None, solo_abiertos=True):
    sql = "SELECT * FROM ai_application_incidents WHERE 1=1"
    params = []
    if application_id is not None:
        sql += " AND application_id = %s"
        params.append(application_id)
    if solo_abiertos:
        sql += " AND state = 'ABIERTO'"
    sql += " ORDER BY created_at DESC"
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(sql, params)
        return _rows_to_list(cur)
    finally:
        cur.close()
        _close_conn(conn)


def registrar_accion(application_id, action_type, target_id, idempotency_key,
                     status="SIMULADO", error=None, payload=None,
                     reply_message_id=None):
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO ai_application_actions
                (application_id, action_type, target_id, status, error, payload,
                 reply_message_id, idempotency_key)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (idempotency_key) DO NOTHING
            RETURNING id
            """,
            (application_id, action_type, str(target_id) if target_id else None,
             status, error, payload,
             str(reply_message_id) if reply_message_id else None,
             idempotency_key),
        )
        fila = cur.fetchone()
        conn.commit()
        return fila[0] if fila else None
    except Exception as e:
        conn.rollback()
        logger.warning("Error registrando acción: %s", e)
        raise
    finally:
        cur.close()
        _close_conn(conn)


def existe_respuesta_para_mensaje(application_id, reply_message_id):
    """Impide más de un mensaje saliente por mensaje original del ticket."""
    if not reply_message_id:
        return False
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT 1 FROM ai_application_actions WHERE application_id = %s "
            "AND action_type = 'SEND_TICKET_MESSAGE' AND reply_message_id = %s LIMIT 1",
            (application_id, str(reply_message_id)),
        )
        return cur.fetchone() is not None
    finally:
        cur.close()
        _close_conn(conn)


def existe_accion(idempotency_key):
    """Comprueba la clave antes de ejecutar una acción (idempotencia)."""
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT 1 FROM ai_application_actions WHERE idempotency_key = %s",
            (idempotency_key,),
        )
        return cur.fetchone() is not None
    finally:
        cur.close()
        _close_conn(conn)


def actualizar_accion(action_id, status, error=None):
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "UPDATE ai_application_actions SET status = %s, error = %s, "
            "executed_at = CASE WHEN %s = 'EJECUTADO' THEN NOW() ELSE executed_at END "
            "WHERE id = %s",
            (status, error, status, action_id),
        )
        conn.commit()
    except Exception as e:
        conn.rollback()
        logger.warning("Error actualizando acción: %s", e)
    finally:
        cur.close()
        _close_conn(conn)


def listar_acciones(application_id):
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT * FROM ai_application_actions WHERE application_id = %s ORDER BY id",
            (application_id,),
        )
        return _rows_to_list(cur)
    finally:
        cur.close()
        _close_conn(conn)


def obtener_eventos(application_id, limite=60):
    """Últimos `limite` eventos, en orden cronológico.

    Se corta desde el final: en un ticket largo importan los mensajes
    recientes, no los primeros.
    """
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            f"SELECT * FROM ("
            f"  SELECT * FROM {_TABLE_EVENTS} WHERE application_id = %s "
            "   ORDER BY occurred_at DESC, id DESC LIMIT %s"
            ") AS recientes ORDER BY occurred_at, id",
            (application_id, limite),
        )
        return _rows_to_list(cur)
    finally:
        cur.close()
        _close_conn(conn)


def contar_eventos_aplicacion(application_id):
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            f"SELECT COUNT(*) FROM {_TABLE_EVENTS} WHERE application_id = %s",
            (application_id,),
        )
        fila = cur.fetchone()
        return fila[0] if fila else 0
    finally:
        cur.close()
        _close_conn(conn)


def archivar_aplicacion(application_id, purge_days=7, verdict=None):
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            f"""
            UPDATE {_TABLE_APPS}
            SET archived_at = NOW(),
                purge_after = NOW() + (%s || ' days')::interval,
                state = 'ARCHIVADO',
                verdict = COALESCE(%s, verdict),
                updated_at = NOW()
            WHERE id = %s
            """,
            (str(purge_days), verdict, application_id),
        )
        conn.commit()
    except Exception as e:
        conn.rollback()
        logger.warning("Error archivando aplicación %s: %s", application_id, e)
        raise
    finally:
        cur.close()
        _close_conn(conn)


def listar_para_purgar():
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            f"SELECT id FROM {_TABLE_APPS} WHERE archived_at IS NOT NULL "
            "AND purge_after IS NOT NULL AND purge_after <= NOW()"
        )
        return [fila[0] for fila in cur.fetchall()]
    finally:
        cur.close()
        _close_conn(conn)


def purgar_conversacion(application_id):
    """Borra los cuerpos, conserva hashes e IDs para auditoría."""
    conn = _get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            f"UPDATE {_TABLE_EVENTS} SET content = NULL, purged_at = NOW() "
            "WHERE application_id = %s AND purged_at IS NULL",
            (application_id,),
        )
        eventos = cur.rowcount
        cur.execute(
            "UPDATE ai_application_fields SET raw_value = NULL, evidence = NULL "
            "WHERE application_id = %s",
            (application_id,),
        )
        cur.execute(
            "UPDATE ai_application_incidents SET content_snapshot = NULL "
            "WHERE application_id = %s",
            (application_id,),
        )
        conn.commit()
        return eventos
    except Exception as e:
        conn.rollback()
        logger.warning("Error purgando conversación %s: %s", application_id, e)
        raise
    finally:
        cur.close()
        _close_conn(conn)
