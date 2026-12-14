import json
import os
from app_config import load_config
from version import APP_VERSION

DISCOVERY_DIR = "files"
DISCOVERY_FILE = f"{DISCOVERY_DIR}/discovery.json"
OTA_PENDING_FILE = f"{DISCOVERY_DIR}/ota_pending.json"
OTA_BACKUP_DIR = "ota_backup"
SCHEMA_VERSION = 3
MAX_OTA_BOOT_ATTEMPTS = 2


def file_exists(path: str) -> bool:
	try:
		os.stat(path)
		return True
	except OSError:
		return False


def ensure_dir(path: str) -> None:
	if not file_exists(path):
		os.mkdir(path)


def _ensure_parent_dirs(path: str) -> None:
	parts = path.split("/")[:-1]
	curr = ""
	for part in parts:
		if not part:
			continue
		curr = part if not curr else f"{curr}/{part}"
		ensure_dir(curr)


def _rmtree(path: str) -> None:
	if not file_exists(path):
		return
	try:
		entries = os.listdir(path)
	except OSError:
		try:
			os.remove(path)
		except OSError:
			pass
		return
	for name in entries:
		_rmtree(f"{path}/{name}")
	try:
		os.rmdir(path)
	except OSError:
		pass


def check_ota_boot_rollback() -> None:
	"""Restore backed-up app files if a pending OTA failed to boot cleanly."""
	if not file_exists(OTA_PENDING_FILE):
		return
	try:
		with open(OTA_PENDING_FILE, "r") as f:
			pending = json.load(f)
		attempts = int(pending.get("attempts", 0)) + 1
		if attempts <= MAX_OTA_BOOT_ATTEMPTS:
			pending["attempts"] = attempts
			with open(OTA_PENDING_FILE, "w") as f:
				json.dump(pending, f)
			return

		print("OTA boot rollback triggered after failed boots")
		backed_up = set(pending.get("backed_up", []))
		for rel_path in pending.get("files", []):
			backup_path = f"{OTA_BACKUP_DIR}/{rel_path}"
			if rel_path in backed_up and file_exists(backup_path):
				_ensure_parent_dirs(rel_path)
				os.rename(backup_path, rel_path)
			elif file_exists(rel_path) and rel_path not in backed_up:
				try:
					os.remove(rel_path)
				except OSError:
					pass
		os.remove(OTA_PENDING_FILE)
		_rmtree(OTA_BACKUP_DIR)
	except Exception as e:
		print("OTA boot rollback check error:", e)


def generate_discovery_config(device_id: str) -> dict:
	return {
		"_meta": {
			"device_id": device_id,
			"schema_version": SCHEMA_VERSION,
		},
		"dev": {
			"identifiers": [f"{device_id}"],
			"name": f"Room Thermostat {device_id}",
			"model": "Microstat-v1",
			"manufacturer": "MicroFlexi",
			"sw_version": APP_VERSION,
		},
		"origin": {
			"name": "Microstat",
			"sw_version": APP_VERSION,
		},
		"availability": {
			"topic": f"{device_id}/status",
			"payload_available": "online",
			"payload_not_available": "offline",
		},
		"cmps": {
			"climate": {
				"platform": "climate",
				"name": "Room Thermostat",
				"unique_id": f"{device_id}_climate",
				"current_temperature_topic": f"{device_id}/sensor/temperature",
				"temperature_command_topic": f"{device_id}/target_temp/set",
				"temperature_state_topic": f"{device_id}/target_temp/state",
				"mode_command_topic": f"{device_id}/mode/set",
				"mode_state_topic": f"{device_id}/mode/state",
				"action_topic": f"{device_id}/action",
				"modes": ["off", "heat", "auto"],
				"min_temp": 7,
				"max_temp": 25,
				"temp_step": 0.5,
			},
			"humidity": {
				"platform": "sensor",
				"name": "Room Humidity",
				"unique_id": f"{device_id}_humidity",
				"state_topic": f"{device_id}/sensor/humidity",
				"device_class": "humidity",
				"unit_of_measurement": "%",
			},
			"pressure": {
				"platform": "sensor",
				"name": "Room Pressure",
				"unique_id": f"{device_id}_pressure",
				"state_topic": f"{device_id}/sensor/pressure",
				"device_class": "atmospheric_pressure",
				"unit_of_measurement": "hPa",
			},
			"sensor_error": {
				"platform": "binary_sensor",
				"name": "Sensor Error",
				"unique_id": f"{device_id}_sensor_error",
				"state_topic": f"{device_id}/sensor/error",
				"device_class": "problem",
				"entity_category": "diagnostic",
				"payload_on": "ON",
				"payload_off": "OFF",
			},
			"rssi": {
				"platform": "sensor",
				"name": "WiFi RSSI",
				"unique_id": f"{device_id}_rssi",
				"state_topic": f"{device_id}/system/rssi",
				"device_class": "signal_strength",
				"unit_of_measurement": "dBm",
				"entity_category": "diagnostic",
			},
			"app_version": {
				"platform": "sensor",
				"name": "Firmware Version",
				"unique_id": f"{device_id}_version",
				"state_topic": f"{device_id}/system/version",
				"entity_category": "diagnostic",
			},
			"ota_state": {
				"platform": "sensor",
				"name": "OTA Status",
				"unique_id": f"{device_id}_ota_state",
				"state_topic": f"{device_id}/ota/state",
				"entity_category": "diagnostic",
			},
			"reboot": {
				"platform": "button",
				"name": "Reboot",
				"unique_id": f"{device_id}_reboot",
				"command_topic": f"{device_id}/system/reboot",
				"payload_press": "PRESS",
				"device_class": "restart",
				"entity_category": "config",
			},
			"enable_display": {
				"platform": "switch",
				"name": "OLED Display",
				"unique_id": f"{device_id}_enable_display",
				"state_topic": f"{device_id}/config/enable_display/state",
				"command_topic": f"{device_id}/config/enable_display/set",
				"payload_on": "ON",
				"payload_off": "OFF",
				"entity_category": "config",
			},
			"enable_rotary": {
				"platform": "switch",
				"name": "Rotary Encoder",
				"unique_id": f"{device_id}_enable_rotary",
				"state_topic": f"{device_id}/config/enable_rotary_encoder/state",
				"command_topic": f"{device_id}/config/enable_rotary_encoder/set",
				"payload_on": "ON",
				"payload_off": "OFF",
				"entity_category": "config",
			},
		},
	}


def should_regenerate(path: str, current_device_id: str) -> bool:
	try:
		with open(path, "r") as f:
			data = json.load(f)

		meta = data.get("_meta", {})
		stored_id = meta.get("device_id")
		stored_version = meta.get("schema_version")
		return stored_id != current_device_id or stored_version != SCHEMA_VERSION
	except Exception:
		return True


# ---- Boot logic ----

check_ota_boot_rollback()
ID = load_config()["id"]
ensure_dir(DISCOVERY_DIR)

if not file_exists(DISCOVERY_FILE) or should_regenerate(DISCOVERY_FILE, ID):
	data = generate_discovery_config(ID)
	with open(DISCOVERY_FILE, "w") as f:
		json.dump(data, f)
	print("Discovery config generated / regenerated")
else:
	print("Discovery config is up-to-date")
