import json
import time
from micropython import const

LEVEL_DEBUG = const(10)
LEVEL_INFO = const(20)
LEVEL_WARN = const(30)
LEVEL_ERROR = const(40)

_LEVEL_NAMES = {
    LEVEL_DEBUG: "DEBUG",
    LEVEL_INFO: "INFO",
    LEVEL_WARN: "WARN",
    LEVEL_ERROR: "ERROR",
}

MAX_HISTORY_ENTRIES = const(80)
MAX_MQTT_QUEUE_ENTRIES = const(40)

_boot_ms = time.ticks_ms()
_min_level = LEVEL_INFO
_history: list[tuple[int, str, str, str]] = []
_mqtt_queue: list[str] = []


def set_level(level: int) -> None:
    global _min_level
    _min_level = level


def _uptime_ms() -> int:
    return time.ticks_diff(time.ticks_ms(), _boot_ms)


def log(level: int, source: str, message: str) -> None:
    """Record a structured log entry to serial, ring buffer, and MQTT queue."""
    if level < _min_level:
        return

    uptime = _uptime_ms()
    level_name = _LEVEL_NAMES.get(level, "INFO")
    print(f"[{uptime}ms] {level_name} [{source}] {message}")

    entry = (uptime, level_name, source, message)
    _history.append(entry)
    if len(_history) > MAX_HISTORY_ENTRIES:
        _history.pop(0)

    payload = json.dumps(
        {"t": uptime, "lvl": level_name, "src": source, "msg": message}
    )
    _mqtt_queue.append(payload)
    if len(_mqtt_queue) > MAX_MQTT_QUEUE_ENTRIES:
        _mqtt_queue.pop(0)


def debug(source: str, message: str) -> None:
    log(LEVEL_DEBUG, source, message)


def info(source: str, message: str) -> None:
    log(LEVEL_INFO, source, message)


def warn(source: str, message: str) -> None:
    log(LEVEL_WARN, source, message)


def error(source: str, message: str) -> None:
    log(LEVEL_ERROR, source, message)


def drain_mqtt_queue(limit: int = 10) -> list[str]:
    """Pop up to `limit` queued JSON log payloads for MQTT publishing."""
    if not _mqtt_queue:
        return []
    batch = _mqtt_queue[:limit]
    del _mqtt_queue[:limit]
    return batch


def get_history_json() -> str:
    """Serialize the in-memory log ring buffer as JSON."""
    entries = [
        {"t": t, "lvl": lvl, "src": src, "msg": msg}
        for t, lvl, src, msg in _history
    ]
    return json.dumps({"count": len(entries), "entries": entries})


def clear() -> None:
    _history.clear()
    _mqtt_queue.clear()
