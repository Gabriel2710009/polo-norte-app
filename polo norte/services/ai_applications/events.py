"""Normalización, deduplicación y debounce de eventos de mensajes (F1).

La clave de deduplicación combina el ID del mensaje, el tipo de evento,
una versión (created_at / edited_at) y el hash del contenido. Dos mensajes
distintos con el mismo texto producen claves distintas porque cambia el ID.
Las ediciones legítimas generan una clave nueva sin borrar el evento original.
"""

import asyncio
import hashlib
import logging

logger = logging.getLogger("AIApplicationsEvents")


def content_hash(content):
    """Hash corto y estable del contenido; cadena vacía si no hay contenido."""
    if not content:
        return ""
    if not isinstance(content, str):
        content = str(content)
    return hashlib.sha256(content.encode("utf-8", "replace")).hexdigest()[:16]


def event_version(message, event_type):
    """Marca temporal estable del evento, tomada de Discord, no del reloj local."""
    if message is None:
        return ""
    attr = "edited_at" if event_type == "UPDATE" else "created_at"
    value = getattr(message, attr, None)
    if value is None:
        return ""
    isoformat = getattr(value, "isoformat", None)
    if callable(isoformat):
        return isoformat()
    return str(value)


def dedup_key(channel_id, message_id, event_type, version, hash_value):
    """Clave única e idempotente para un evento concreto de un mensaje."""
    return "{}:{}:{}:{}:{}".format(
        channel_id,
        message_id,
        event_type,
        version or "-",
        hash_value or "-",
    )


class Debouncer:
    """Agrupa eventos por canal antes de "procesarlos" (en F1, solo logs).

    Los eventos ya están persistidos cuando se llama a ``schedule``: el
    debounce nunca descarta información, solo retrasa el aviso de procesamiento.
    Es seguro ante concurrencia porque toda la mutación interna va por un lock.
    """

    def __init__(self, delay_seconds, flush_callback):
        try:
            self.delay = max(0.0, float(delay_seconds))
        except (TypeError, ValueError):
            self.delay = 3.0
        self.flush_callback = flush_callback
        self._pending = {}
        self._timers = {}
        self._tasks = set()
        self._lock = asyncio.Lock()

    async def schedule(self, channel_id, event_id):
        key = str(channel_id)
        async with self._lock:
            self._pending.setdefault(key, set()).add(event_id)
            anterior = self._timers.pop(key, None)
            if anterior is not None:
                anterior.cancel()
            if self.delay <= 0:
                self._create_task(key)
            else:
                loop = asyncio.get_running_loop()
                self._timers[key] = loop.call_later(self.delay, lambda: self._create_task(key))

    def _create_task(self, channel_id):
        task = asyncio.create_task(self.flush(channel_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def flush(self, channel_id):
        key = str(channel_id)
        async with self._lock:
            self._timers.pop(key, None)
            ids = set(self._pending.pop(key, set()))
        if ids:
            await self.flush_callback(key, ids)

    async def close(self):
        async with self._lock:
            for timer in self._timers.values():
                timer.cancel()
            for task in list(self._tasks):
                task.cancel()
            self._timers.clear()
            self._pending.clear()
            self._tasks.clear()
