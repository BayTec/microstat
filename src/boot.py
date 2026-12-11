import json
import os
from config import ID

DISCOVERY_DIR = "files"
DISCOVERY_FILE = f"{DISCOVERY_DIR}/discovery.json"
SCHEMA_VERSION = 2


def file_exists(path: str) -> bool:
	try:
		os.stat(path)
		return True
	except OSError:
		return False


def ensure_dir(path: str) -> None:
	if not file_exists(path):
		os.mkdir(path)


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
		},
		"origin": {
			"name": "Microstat",
			"sw_version": "1.0",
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

ensure_dir(DISCOVERY_DIR)

if not file_exists(DISCOVERY_FILE) or should_regenerate(DISCOVERY_FILE, ID):
	data = generate_discovery_config(ID)
	with open(DISCOVERY_FILE, "w") as f:
		json.dump(data, f)
	print("Discovery config generated / regenerated")
else:
	print("Discovery config is up-to-date")