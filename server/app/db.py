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
                    last_seen INTEGER,
                    hidden INTEGER NOT NULL DEFAULT 0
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
            cols = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(devices)").fetchall()
            }
            if "hidden" not in cols:
                self._conn.execute(
                    "ALTER TABLE devices ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0"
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

    def list_devices(self, include_hidden: bool = False) -> list[dict[str, Any]]:
        where = "" if include_hidden else "WHERE hidden = 0 "
        order = "hidden ASC, device_id ASC" if include_hidden else "device_id ASC"
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM devices {where}ORDER BY {order}"
            ).fetchall()
        result = []
        for row in rows:
            d = dict(row)
            d["hidden"] = bool(d.get("hidden", 0))
            raw_cfg = d.pop("config_json", None)
            try:
                d["config"] = json.loads(raw_cfg) if raw_cfg else None
            except Exception:
                d["config"] = None
            result.append(d)
        return result

    def count_hidden_devices(self) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS cnt FROM devices WHERE hidden = 1"
            ).fetchone()
        return int(row["cnt"]) if row else 0

    def set_hidden(self, device_id: str, hidden: bool) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE devices SET hidden = ? WHERE device_id = ?",
                (1 if hidden else 0, device_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def delete_device(self, device_id: str, delete_logs: bool = True) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM devices WHERE device_id = ?",
                (device_id,),
            )
            if delete_logs:
                self._conn.execute(
                    "DELETE FROM logs WHERE device_id = ?",
                    (device_id,),
                )
            self._conn.commit()
            return cur.rowcount > 0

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
