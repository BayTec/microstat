import json
import os
import sqlite3
import threading
import time
from typing import Any


class FleetDB:
    """Thread-safe SQLite storage for thermostat fleet state and persistent logs."""

    def __init__(self, db_path: str) -> None:
        parent = os.path.dirname(db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS devices (
                    device_id TEXT PRIMARY KEY,
                    mac TEXT,
                    status TEXT DEFAULT 'unknown',
                    temperature REAL,
                    humidity REAL,
                    pressure REAL,
                    target_temperature REAL,
                    mode TEXT,
                    action TEXT,
                    sensor_error TEXT,
                    rssi INTEGER,
                    app_version TEXT,
                    ota_state TEXT,
                    config_json TEXT,
                    last_seen INTEGER
                );

                CREATE TABLE IF NOT EXISTS logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    received_at INTEGER NOT NULL,
                    device_id TEXT NOT NULL,
                    uptime_ms INTEGER,
                    lvl TEXT NOT NULL,
                    src TEXT NOT NULL,
                    msg TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_logs_device_id
                    ON logs(device_id, id DESC);
                """
            )
            self._conn.commit()

    def upsert_field(self, device_id: str, **fields: Any) -> None:
        if not fields:
            return
        fields["last_seen"] = int(time.time())
        cols = list(fields.keys())
        vals = [fields[c] for c in cols]
        assignments = ", ".join(f"{c} = excluded.{c}" for c in cols)
        placeholders = ", ".join("?" for _ in cols)
        sql = (
            f"INSERT INTO devices (device_id, {', '.join(cols)}) "
            f"VALUES (?, {placeholders}) "
            f"ON CONFLICT(device_id) DO UPDATE SET {assignments}"
        )
        with self._lock:
            self._conn.execute(sql, [device_id, *vals])
            self._conn.commit()

    def handle_config_state(self, device_id: str, config_json: str) -> None:
        mac = ""
        try:
            parsed = json.loads(config_json)
            if isinstance(parsed, dict):
                mac = str(parsed.get("mac") or "")
        except Exception:
            pass

        with self._lock:
            # Remove stale offline rows sharing the same hardware MAC after an ID rename
            if mac:
                self._conn.execute(
                    "DELETE FROM devices WHERE mac = ? AND device_id != ?",
                    (mac, device_id),
                )
            self._conn.execute(
                """
                INSERT INTO devices (device_id, mac, config_json, last_seen)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET
                    mac = COALESCE(NULLIF(excluded.mac, ''), devices.mac),
                    config_json = excluded.config_json,
                    last_seen = excluded.last_seen
                """,
                (device_id, mac or None, config_json, int(time.time())),
            )
            self._conn.commit()

    def add_log(
        self,
        device_id: str,
        uptime_ms: int | None,
        lvl: str,
        src: str,
        msg: str,
        max_per_device: int = 2000,
    ) -> None:
        now = int(time.time())
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO logs (received_at, device_id, uptime_ms, lvl, src, msg)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (now, device_id, uptime_ms, lvl, src, msg),
            )
            self._conn.execute(
                """
                DELETE FROM logs
                WHERE device_id = ?
                  AND id NOT IN (
                    SELECT id FROM logs WHERE device_id = ? ORDER BY id DESC LIMIT ?
                  )
                """,
                (device_id, device_id, max_per_device),
            )
            self._conn.commit()

    def list_devices(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM devices ORDER BY device_id ASC"
            ).fetchall()
        result = []
        for row in rows:
            d = dict(row)
            raw_cfg = d.pop("config_json", None)
            try:
                d["config"] = json.loads(raw_cfg) if raw_cfg else None
            except Exception:
                d["config"] = None
            result.append(d)
        return result

    def list_logs(
        self,
        device_id: str | None = None,
        level: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses = []
        params: list[Any] = []
        if device_id:
            clauses.append("device_id = ?")
            params.append(device_id)
        if level:
            clauses.append("lvl = ?")
            params.append(level.upper())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM logs {where} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
