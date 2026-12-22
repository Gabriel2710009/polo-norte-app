import json
import os
import time
import logging
import psycopg2
import psycopg2.pool
from psycopg2 import OperationalError

DATABASE_URL = os.getenv("DATABASE_URL")
logger = logging.getLogger("Database")
_RETRIES = 6
_RETRY_DELAYS = [2, 4, 8, 16, 30, 60]
_CONN_KWARGS = {
    "connect_timeout": 30,
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 5,
}

_pool = None
_initialized = False


def _get_pool():
    global _pool
    if _pool is None:
        _pool = psycopg2.pool.SimpleConnectionPool(1, 5, DATABASE_URL, **_CONN_KWARGS)
    return _pool


def _try_conn():
    last_exc = None
    for attempt in range(1, _RETRIES + 1):
        conn = None
        try:
            conn = _get_pool().getconn()
            cur = conn.cursor()
            cur.execute("SELECT 1")
            cur.close()
            return conn
        except OperationalError as e:
            if conn:
                conn.close()
            last_exc = e
            if attempt < _RETRIES:
                delay = _RETRY_DELAYS[attempt - 1]
                logger.warning(
                    "Intento %s/%s falló, reintentando en %ss: %s",
                    attempt, _RETRIES, delay, e,
                )
                time.sleep(delay)
            else:
                logger.error("Error de conexión DB tras %s intentos: %s", _RETRIES, e)
        except Exception as e:
            if conn:
                conn.close()
            logger.error("Error en DB: %s", e)
            raise
    raise last_exc


def get_conn():
    return _try_conn()


def close_conn(conn):
    if conn and not conn.closed:
        _get_pool().putconn(conn)


def init():
    global _initialized
    if _initialized:
        logger.debug("DB ya inicializada, omitiendo")
        return
    logger.info("Inicializando base de datos...")
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS fichaje_registros (
            id SERIAL PRIMARY KEY,
            user_id TEXT NOT NULL,
            username TEXT DEFAULT '',
            clock_in_at TIMESTAMP NOT NULL DEFAULT NOW(),
            clock_out_at TIMESTAMP,
            taser_retirado BOOLEAN DEFAULT FALSE,
            taser_devuelto BOOLEAN DEFAULT FALSE,
            alerta_enviada BOOLEAN DEFAULT FALSE
        )
    """)
    conn.commit()

    try:
        cur.execute(
            "ALTER TABLE fichaje_registros ADD COLUMN ultimo_dm_at TIMESTAMP DEFAULT NULL"
        )
        conn.commit()
    except Exception:
        conn.rollback()

    try:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS stash_reportes (
                id SERIAL PRIMARY KEY,
                user_id TEXT NOT NULL,
                channel_id TEXT DEFAULT '',
                stash_id TEXT DEFAULT '',
                log_url TEXT DEFAULT '',
                items TEXT DEFAULT '',
                estado TEXT NOT NULL DEFAULT 'pendiente',
                pregunta_message_id TEXT DEFAULT '',
                respuesta TEXT DEFAULT '',
                creado_at TIMESTAMP NOT NULL DEFAULT NOW(),
                actualizado_at TIMESTAMP
            )
        """)
        conn.commit()
    except Exception:
        conn.rollback()

    try:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS steam_usuarios (
                id SERIAL PRIMARY KEY,
                discord_id TEXT NOT NULL UNIQUE,
                steam_url TEXT DEFAULT '',
                steam_vanity TEXT DEFAULT '',
                steam_id64 TEXT DEFAULT '',
                steam_name TEXT DEFAULT '',
                player_name TEXT DEFAULT '',
                player_tag TEXT DEFAULT '',
                steam_identifier TEXT DEFAULT '',
                creado_at TIMESTAMP NOT NULL DEFAULT NOW(),
                actualizado_at TIMESTAMP
            )
        """)
        conn.commit()
    except Exception:
        conn.rollback()

    cur.close()
    close_conn(conn)
    logger.info("Tabla fichaje_registros lista.")

    init_toggles()

    try:
        from database import config_db
        config_db.init()
    except Exception as e:
        logger.error("Error inicializando tablas de config: %s", e)

    _initialized = True


def init_toggles():
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS toggle_estados (
            nombre TEXT PRIMARY KEY,
            activo BOOLEAN NOT NULL DEFAULT FALSE
        )
    """)
    cur.execute(
        "INSERT INTO toggle_estados (nombre, activo) VALUES ('items', FALSE) ON CONFLICT (nombre) DO NOTHING"
    )
    cur.execute(
        "INSERT INTO toggle_estados (nombre, activo) VALUES ('fichaje', FALSE) ON CONFLICT (nombre) DO NOTHING"
    )
    cur.execute(
        "INSERT INTO toggle_estados (nombre, activo) VALUES ('taser_dm', TRUE) ON CONFLICT (nombre) DO NOTHING"
    )
    cur.execute(
        "INSERT INTO toggle_estados (nombre, activo) VALUES ('stash_pregunta', FALSE) ON CONFLICT (nombre) DO NOTHING"
    )
    conn.commit()
    cur.close()
    close_conn(conn)
    logger.info("Tabla toggle_estados lista.")


def get_toggle(nombre: str) -> bool:
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute("SELECT activo FROM toggle_estados WHERE nombre = %s", (nombre,))
    row = cur.fetchone()
    cur.close()
    close_conn(conn)
    return row[0] if row else False


def set_toggle(nombre: str, activo: bool):
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute("UPDATE toggle_estados SET activo = %s WHERE nombre = %s", (activo, nombre))
    conn.commit()
    cur.close()
    close_conn(conn)
    logger.debug("Toggle %s = %s", nombre, activo)


def insert_clock_in(user_id: str, username: str) -> int:
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO fichaje_registros (user_id, username) VALUES (%s, %s) RETURNING id",
        (user_id, username),
    )
    row_id = cur.fetchone()[0]
    conn.commit()
    cur.close()
    close_conn(conn)
    logger.debug("Clock-in insertado: user=%s id=%s", user_id, row_id)
    return row_id


def get_active_clock_in(user_id: str):
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT * FROM fichaje_registros WHERE user_id = %s AND clock_out_at IS NULL ORDER BY id DESC LIMIT 1",
        (user_id,),
    )
    row = cur.fetchone()
    cur.close()
    close_conn(conn)
    return row


def close_clock_in(user_id: str) -> int | None:
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT id FROM fichaje_registros WHERE user_id = %s AND clock_out_at IS NULL ORDER BY id DESC LIMIT 1",
        (user_id,),
    )
    row = cur.fetchone()
    if not row:
        cur.close()
        close_conn(conn)
        logger.debug("No se encontró clock-in activo para %s", user_id)
        return None
    record_id = row[0]
    cur.execute("UPDATE fichaje_registros SET clock_out_at = NOW() WHERE id = %s", (record_id,))
    conn.commit()
    cur.close()
    close_conn(conn)
    logger.debug("Clock-out cerrado: user=%s record=%s", user_id, record_id)
    return record_id


def set_taser_retirado(record_id: int):
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute("UPDATE fichaje_registros SET taser_retirado = TRUE WHERE id = %s", (record_id,))
    conn.commit()
    cur.close()
    close_conn(conn)
    logger.debug("Taser retirado marcado: record=%s", record_id)


def mark_taser_retirado_activo(user_id: str) -> bool:
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT id FROM fichaje_registros WHERE user_id = %s AND clock_out_at IS NULL LIMIT 1",
        (user_id,),
    )
    row = cur.fetchone()
    if not row:
        cur.close()
        close_conn(conn)
        logger.debug("Sin clock-in activo para marcar taser retirado: user=%s", user_id)
        return False
    cur.execute(
        "UPDATE fichaje_registros SET taser_retirado = TRUE WHERE id = %s AND taser_retirado = FALSE",
        (row[0],),
    )
    conn.commit()
    cur.close()
    close_conn(conn)
    logger.debug("Taser retirado marcado (activo): user=%s", user_id)
    return True


def set_taser_devuelto(user_id: str):
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT id, alerta_enviada FROM fichaje_registros WHERE user_id = %s"
        " AND taser_retirado = TRUE AND taser_devuelto = FALSE ORDER BY id DESC LIMIT 1",
        (user_id,),
    )
    row = cur.fetchone()
    if row:
        record_id, tuvo_alerta = row[0], row[1]
        cur.execute(
            "UPDATE fichaje_registros SET taser_devuelto = TRUE, ultimo_dm_at = NOW() WHERE id = %s",
            (record_id,),
        )
        conn.commit()
        cur.close()
        close_conn(conn)
        logger.info("Taser devuelto marcado para %s (record=%s)", user_id, record_id)
        return {"record_id": record_id, "tuvo_alerta": tuvo_alerta}
    cur.close()
    close_conn(conn)
    logger.info("No se encontró registro pendiente de devolución para %s", user_id)
    return None


def get_pending_alerts():
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute(
        """SELECT * FROM fichaje_registros
           WHERE taser_retirado = TRUE AND taser_devuelto = FALSE
             AND clock_out_at IS NOT NULL AND alerta_enviada = FALSE"""
    )
    rows = cur.fetchall()
    cur.close()
    close_conn(conn)
    logger.debug("Pending alerts: %s", len(rows))
    return rows


def mark_alerta_enviada(record_id: int):
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute("UPDATE fichaje_registros SET alerta_enviada = TRUE WHERE id = %s", (record_id,))
    conn.commit()
    cur.close()
    close_conn(conn)
    logger.debug("Alerta marcada como enviada: record=%s", record_id)


def set_ultimo_dm(record_id: int):
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute("UPDATE fichaje_registros SET ultimo_dm_at = NOW() WHERE id = %s", (record_id,))
    conn.commit()
    cur.close()
    close_conn(conn)
    logger.debug("ultimo_dm_at actualizado: record=%s", record_id)


def get_username(user_id: str) -> str | None:
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute(
        "SELECT username FROM fichaje_registros WHERE user_id = %s AND username != '' ORDER BY id DESC LIMIT 1",
        (user_id,),
    )
    row = cur.fetchone()
    cur.close()
    close_conn(conn)
    return row[0] if row else None


def get_records_para_recordatorio():
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute(
        """SELECT id, user_id FROM fichaje_registros
           WHERE taser_retirado = TRUE AND taser_devuelto = FALSE
             AND ultimo_dm_at IS NOT NULL
             AND ultimo_dm_at < NOW() - INTERVAL '24 hours'"""
    )
    rows = cur.fetchall()
    cur.close()
    close_conn(conn)
    logger.debug("Records para recordatorio: %s", len(rows))
    return rows


# --- stash_reportes: pregunta por ítem ilegal dejado en stash ---

def crear_stash_reporte(user_id, channel_id=None, stash_id="", log_url="",
                        items=None, estado="pendiente", pregunta_message_id=""):
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute(
        """INSERT INTO stash_reportes
               (user_id, channel_id, stash_id, log_url, items, estado, pregunta_message_id)
           VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        (
            str(user_id or ""),
            str(channel_id or ""),
            str(stash_id or ""),
            str(log_url or ""),
            json.dumps(items or [], ensure_ascii=False),
            str(estado or "pendiente"),
            str(pregunta_message_id or ""),
        ),
    )
    row = cur.fetchone()
    conn.commit()
    cur.close()
    close_conn(conn)
    reporte_id = row[0] if row else None
    logger.debug("stash_reporte creado: user=%s id=%s estado=%s", user_id, reporte_id, estado)
    return reporte_id


def _stash_reporte_dict(row):
    if not row:
        return None
    claves = ("id", "user_id", "channel_id", "stash_id", "log_url", "items",
              "estado", "pregunta_message_id", "respuesta")
    return dict(zip(claves, row))


def get_stash_reporte_pendiente(user_id):
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute(
        """SELECT id, user_id, channel_id, stash_id, log_url, items,
                  estado, pregunta_message_id, respuesta
             FROM stash_reportes
            WHERE user_id = %s AND estado = 'pendiente'
            ORDER BY id DESC LIMIT 1""",
        (str(user_id or ""),),
    )
    row = cur.fetchone()
    cur.close()
    close_conn(conn)
    return _stash_reporte_dict(row)


def get_stash_reporte_pendiente_por_canal(channel_id):
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute(
        """SELECT id, user_id, channel_id, stash_id, log_url, items,
                  estado, pregunta_message_id, respuesta
             FROM stash_reportes
            WHERE channel_id = %s AND estado = 'pendiente'
            ORDER BY id DESC LIMIT 1""",
        (str(channel_id or ""),),
    )
    row = cur.fetchone()
    cur.close()
    close_conn(conn)
    return _stash_reporte_dict(row)


def marcar_stash_reporte_respondido(reporte_id, respuesta):
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute(
        """UPDATE stash_reportes
              SET estado = 'respondido', respuesta = %s, actualizado_at = NOW()
            WHERE id = %s AND estado = 'pendiente'""",
        (str(respuesta or ""), reporte_id),
    )
    conn.commit()
    ok = bool(cur.rowcount)
    cur.close()
    close_conn(conn)
    return ok


# --- steam_usuarios: resolución Steam -> Discord ---

def contar_steam_usuarios() -> int:
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM steam_usuarios")
    row = cur.fetchone()
    cur.close()
    close_conn(conn)
    return int(row[0]) if row else 0


def upsert_steam_usuario(discord_id, steam_url="", steam_vanity="", steam_id64="",
                         steam_name="", player_name="", player_tag="",
                         steam_identifier=""):
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute(
        """INSERT INTO steam_usuarios
               (discord_id, steam_url, steam_vanity, steam_id64, steam_name,
                player_name, player_tag, steam_identifier)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (discord_id) DO UPDATE SET
               steam_url = CASE WHEN EXCLUDED.steam_url <> '' THEN EXCLUDED.steam_url ELSE steam_usuarios.steam_url END,
               steam_vanity = CASE WHEN EXCLUDED.steam_vanity <> '' THEN EXCLUDED.steam_vanity ELSE steam_usuarios.steam_vanity END,
               steam_id64 = CASE WHEN EXCLUDED.steam_id64 <> '' THEN EXCLUDED.steam_id64 ELSE steam_usuarios.steam_id64 END,
               steam_name = CASE WHEN EXCLUDED.steam_name <> '' THEN EXCLUDED.steam_name ELSE steam_usuarios.steam_name END,
               player_name = CASE WHEN EXCLUDED.player_name <> '' THEN EXCLUDED.player_name ELSE steam_usuarios.player_name END,
               player_tag = CASE WHEN EXCLUDED.player_tag <> '' THEN EXCLUDED.player_tag ELSE steam_usuarios.player_tag END,
               steam_identifier = CASE WHEN EXCLUDED.steam_identifier <> '' THEN EXCLUDED.steam_identifier ELSE steam_usuarios.steam_identifier END,
               actualizado_at = NOW()
           RETURNING id""",
        (
            str(discord_id or ""),
            str(steam_url or ""),
            str(steam_vanity or ""),
            str(steam_id64 or ""),
            str(steam_name or ""),
            str(player_name or ""),
            str(player_tag or ""),
            str(steam_identifier or ""),
        ),
    )
    row = cur.fetchone()
    conn.commit()
    cur.close()
    close_conn(conn)
    return row[0] if row else None


def listar_steam_usuarios():
    conn = _try_conn()
    cur = conn.cursor()
    cur.execute(
        """SELECT discord_id, steam_url, steam_vanity, steam_id64, steam_name,
                  player_name, player_tag, steam_identifier
             FROM steam_usuarios"""
    )
    rows = cur.fetchall()
    cur.close()
    close_conn(conn)
    claves = ("discord_id", "steam_url", "steam_vanity", "steam_id64",
              "steam_name", "player_name", "player_tag", "steam_identifier")
    return [dict(zip(claves, row)) for row in rows]
