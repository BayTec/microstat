import asyncio
import json
import logger
import os
import time
from micropython import const
from mode import AUTO_MODE, VALID_MODES
from state import (
    DEFAULT_TARGET_TEMP,
    MODE_STATE_KEY,
    State,
    TARGET_TEMPERATURE_STATE_KEY,
    normalize_target_temperature,
)

PERSISTENCE_DIR = "files"
STATE_FILE = f"{PERSISTENCE_DIR}/state.json"
SAVE_DEBOUNCE_MS = const(500)


def _ensure_parent_dir(path: str) -> None:
    if "/" not in path:
        return
    parent = path.rsplit("/", 1)[0]
    if not parent:
        return
    try:
        os.stat(parent)
    except OSError:
        os.mkdir(parent)


def _parse_mode(raw_mode) -> str:
    if isinstance(raw_mode, str) and raw_mode in VALID_MODES:
        return raw_mode
    return AUTO_MODE


def _parse_target_temperature(raw_temp) -> float:
    if isinstance(raw_temp, bool) or not isinstance(raw_temp, (int, float)):
        return DEFAULT_TARGET_TEMP
    value = float(raw_temp)
    if value != value or abs(value) == float("inf"):
        return DEFAULT_TARGET_TEMP
    return normalize_target_temperature(value)


class StatePersistence:
    """Persist and restore user-configured thermostat settings across reboots."""

    _path: str
    _delay_ms: int
    _dirty_event: asyncio.Event
    _pending_data: dict | None
    _last_change_ms: int

    def __init__(
        self, path: str = STATE_FILE, delay_ms: int = SAVE_DEBOUNCE_MS
    ) -> None:
        self._path = path
        self._delay_ms = delay_ms
        self._dirty_event = asyncio.Event()
        self._pending_data = None
        self._last_change_ms = 0

    def load(self) -> tuple[str, float]:
        """Load and validate persisted (mode, target_temperature) from flash."""
        try:
            with open(self._path, "r") as f:
                data = json.load(f)
        except Exception:
            return AUTO_MODE, DEFAULT_TARGET_TEMP

        if not isinstance(data, dict):
            return AUTO_MODE, DEFAULT_TARGET_TEMP

        mode = _parse_mode(data.get(MODE_STATE_KEY))
        target_temp = _parse_target_temperature(
            data.get(TARGET_TEMPERATURE_STATE_KEY)
        )
        return mode, target_temp

    def handle_state_change(self, state: State, delta: list) -> None:
        """Schedule a debounced save when mode or target temperature changes."""
        if (
            MODE_STATE_KEY not in delta
            and TARGET_TEMPERATURE_STATE_KEY not in delta
        ):
            return

        self._pending_data = {
            MODE_STATE_KEY: state.get(MODE_STATE_KEY),
            TARGET_TEMPERATURE_STATE_KEY: state.get(TARGET_TEMPERATURE_STATE_KEY),
        }
        self._last_change_ms = time.ticks_ms()
        self._dirty_event.set()

    def _save(self, data: dict) -> None:
        """Write state atomically via a temporary file to prevent corruption on power loss."""
        try:
            _ensure_parent_dir(self._path)
            tmp_path = f"{self._path}.tmp"
            with open(tmp_path, "w") as f:
                json.dump(data, f)
            os.rename(tmp_path, self._path)
        except Exception as e:
            logger.warn("persistence", f"Failed to persist state: {e}")

    async def run(self) -> None:
        while True:
            await self._dirty_event.wait()
            while True:
                self._dirty_event.clear()
                elapsed = time.ticks_diff(time.ticks_ms(), self._last_change_ms)
                remaining = self._delay_ms - elapsed
                if remaining <= 0:
                    break
                await asyncio.sleep_ms(remaining)

            if self._pending_data is not None:
                data = self._pending_data
                self._pending_data = None
                self._save(data)
