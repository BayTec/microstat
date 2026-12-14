import json
import logger
import os

CONFIG_DIR = "files"
CONFIG_FILE = f"{CONFIG_DIR}/config.json"
CONFIG_BACKUP_FILE = f"{CONFIG_DIR}/config.json.bak"
CONFIG_PENDING_FILE = f"{CONFIG_DIR}/config.pending"

NETWORK_IDENTITY_KEYS = (
    "id",
    "wlan_ssid",
    "wlan_password",
    "mqtt_broker",
    "mqtt_user",
    "mqtt_password",
)

REBOOT_REQUIRED_KEYS = NETWORK_IDENTITY_KEYS + (
    "enable_display",
    "enable_rotary_encoder",
)


def _file_exists(path: str) -> bool:
    try:
        os.stat(path)
        return True
    except OSError:
        return False


def _ensure_parent_dir(path: str) -> None:
    if "/" not in path:
        return
    parent = path.rsplit("/", 1)[0]
    if parent and not _file_exists(parent):
        os.mkdir(parent)


def _write_json_atomic(path: str, data: dict) -> None:
    _ensure_parent_dir(path)
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w") as f:
        json.dump(data, f)
    os.rename(tmp_path, path)


def _seed_defaults() -> dict:
    defaults = {
        "id": "microstat",
        "wlan_ssid": "",
        "wlan_password": "",
        "mqtt_broker": "",
        "mqtt_user": "",
        "mqtt_password": "",
        "enable_display": True,
        "enable_rotary_encoder": True,
        "threshold": 0.4,
        "min_switch_interval_ms": 60_000,
        "heat_mode_max_temp": 25.0,
        "log_to_mqtt": True,
    }
    try:
        import config as bootstrap_cfg

        mapping = (
            ("id", "ID"),
            ("wlan_ssid", "WLAN_SSID"),
            ("wlan_password", "WLAN_PASSWORD"),
            ("mqtt_broker", "MQTT_BROKER"),
            ("mqtt_user", "MQTT_USER"),
            ("mqtt_password", "MQTT_PASSWORD"),
            ("enable_display", "ENABLE_DISPLAY"),
            ("enable_rotary_encoder", "ENABLE_ROTARY_ENCODER"),
        )
        for json_key, py_attr in mapping:
            if hasattr(bootstrap_cfg, py_attr):
                defaults[json_key] = getattr(bootstrap_cfg, py_attr)
    except ImportError:
        pass
    return defaults


def _is_valid_id(value: str) -> bool:
    if not value or any(ch in value for ch in ("/", "+", "#", " ", "\t", "\r", "\n")):
        return False
    return True


def _validate_field(key: str, val):
    if key == "id":
        if not isinstance(val, str) or not _is_valid_id(val.strip()):
            raise ValueError("Invalid device id")
        return val.strip()
    if key in (
        "wlan_ssid",
        "wlan_password",
        "mqtt_broker",
        "mqtt_user",
        "mqtt_password",
    ):
        if not isinstance(val, str):
            raise ValueError(f"{key} must be a string")
        return val
    if key in ("enable_display", "enable_rotary_encoder", "log_to_mqtt"):
        if not isinstance(val, bool):
            raise ValueError(f"{key} must be a boolean")
        return val
    if key == "threshold":
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise ValueError("threshold must be numeric")
        f = float(val)
        if f != f or abs(f) == float("inf"):
            raise ValueError("threshold must be finite")
        return min(2.0, max(0.1, round(f, 2)))
    if key == "min_switch_interval_ms":
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise ValueError("min_switch_interval_ms must be numeric")
        return min(600_000, max(5_000, int(val)))
    if key == "heat_mode_max_temp":
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise ValueError("heat_mode_max_temp must be numeric")
        f = float(val)
        if f != f or abs(f) == float("inf"):
            raise ValueError("heat_mode_max_temp must be finite")
        return min(35.0, max(10.0, round(f, 1)))
    raise ValueError(f"Unknown config key: {key}")


def _sanitize_loaded(raw: dict, defaults: dict) -> dict:
    cfg = dict(defaults)
    for key, val in raw.items():
        if key not in defaults:
            continue
        try:
            cfg[key] = _validate_field(key, val)
        except ValueError:
            pass
    return cfg


def load_config(path: str = CONFIG_FILE) -> dict:
    """Load config from JSON, seeding from config.py defaults if missing."""
    defaults = _seed_defaults()
    try:
        with open(path, "r") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            return _sanitize_loaded(raw, defaults)
    except OSError:
        pass
    except Exception as e:
        logger.warn("config", f"Invalid config file, using defaults: {e}")

    try:
        _write_json_atomic(path, defaults)
    except Exception as e:
        logger.warn("config", f"Failed to seed {path}: {e}")
    return defaults


def apply_patch(current: dict, patch: dict) -> tuple[dict, list[str], bool, bool]:
    """Validate and apply a config patch.

    Returns (updated_cfg, changed_keys, requires_reboot, needs_network_rollback_guard).
    """
    if not isinstance(patch, dict):
        raise ValueError("Config payload must be a JSON object")

    candidate = dict(current)
    for key, val in patch.items():
        if key not in current:
            continue
        candidate[key] = _validate_field(key, val)

    changed = [k for k in current if candidate[k] != current[k]]
    requires_reboot = any(k in REBOOT_REQUIRED_KEYS for k in changed)
    needs_rollback = any(k in NETWORK_IDENTITY_KEYS for k in changed)
    return candidate, changed, requires_reboot, needs_rollback


def save_config(
    new_cfg: dict,
    previous_cfg: dict | None = None,
    with_rollback_guard: bool = False,
    path: str = CONFIG_FILE,
    backup_path: str = CONFIG_BACKUP_FILE,
    pending_path: str = CONFIG_PENDING_FILE,
) -> None:
    if with_rollback_guard and previous_cfg is not None:
        _write_json_atomic(backup_path, previous_cfg)
        _ensure_parent_dir(pending_path)
        with open(pending_path, "w") as f:
            f.write("pending")
    _write_json_atomic(path, new_cfg)


def has_pending_verification(pending_path: str = CONFIG_PENDING_FILE) -> bool:
    return _file_exists(pending_path)


def confirm_pending(
    backup_path: str = CONFIG_BACKUP_FILE,
    pending_path: str = CONFIG_PENDING_FILE,
) -> None:
    for p in (pending_path, backup_path):
        try:
            os.remove(p)
        except OSError:
            pass


def rollback_pending(
    path: str = CONFIG_FILE,
    backup_path: str = CONFIG_BACKUP_FILE,
    pending_path: str = CONFIG_PENDING_FILE,
) -> bool:
    """Restore previous config backup if present and clear pending marker."""
    restored = False
    if _file_exists(backup_path):
        os.rename(backup_path, path)
        restored = True
    try:
        os.remove(pending_path)
    except OSError:
        pass
    return restored


def public_config_view(cfg: dict, mac: str = "") -> dict:
    """Return a sanitized config payload safe to publish over MQTT (omits passwords)."""
    return {
        "id": cfg["id"],
        "mac": mac,
        "wlan_ssid": cfg["wlan_ssid"],
        "has_wlan_password": bool(cfg["wlan_password"]),
        "mqtt_broker": cfg["mqtt_broker"],
        "mqtt_user": cfg["mqtt_user"],
        "has_mqtt_password": bool(cfg["mqtt_password"]),
        "enable_display": cfg["enable_display"],
        "enable_rotary_encoder": cfg["enable_rotary_encoder"],
        "threshold": cfg["threshold"],
        "min_switch_interval_ms": cfg["min_switch_interval_ms"],
        "heat_mode_max_temp": cfg["heat_mode_max_temp"],
        "log_to_mqtt": cfg["log_to_mqtt"],
    }
