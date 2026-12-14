from contextlib import asynccontextmanager
import json
import os
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
import paho.mqtt.client as mqtt

from app.db import FleetDB
from app.ota_builder import build_manifest, read_app_version, resolve_safe_bundle_file

MQTT_HOST = os.environ.get("MQTT_HOST", "127.0.0.1")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
MQTT_USER = os.environ.get("MQTT_USER", "")
MQTT_PASSWORD = os.environ.get("MQTT_PASSWORD", "")
SRC_DIR = os.environ.get(
    "MICROSTAT_SRC_DIR",
    os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "src")),
)
DB_PATH = os.environ.get("MICROSTAT_DB_PATH", "/tmp/microstat_fleet.db")
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")

db = FleetDB(DB_PATH)


def _float_or_none(val: str) -> float | None:
    try:
        return float(val)
    except ValueError:
        return None


def _int_or_none(val: str) -> int | None:
    try:
        return int(float(val))
    except ValueError:
        return None


def _on_mqtt_connect(client: mqtt.Client, userdata: Any, flags: Any, rc: Any, props=None) -> None:
    client.subscribe("+/status")
    client.subscribe("+/action")
    client.subscribe("+/mode/state")
    client.subscribe("+/target_temp/state")
    client.subscribe("+/sensor/+")
    client.subscribe("+/system/+")
    client.subscribe("+/ota/state")
    client.subscribe("+/config/state")
    client.subscribe("+/log")
    client.subscribe("+/logs/response")


def _on_mqtt_message(client: mqtt.Client, userdata: Any, msg: mqtt.MQTTMessage) -> None:
    parts = msg.topic.split("/")
    if len(parts) < 2 or parts[0] == "homeassistant":
        return
    device_id = parts[0]
    subtopic = "/".join(parts[1:])
    payload = msg.payload.decode("utf-8", errors="replace").strip()

    if subtopic == "status":
        db.upsert_field(device_id, status=payload)
    elif subtopic == "action":
        db.upsert_field(device_id, action=payload)
    elif subtopic == "mode/state":
        db.upsert_field(device_id, mode=payload)
    elif subtopic == "target_temp/state":
        db.upsert_field(device_id, target_temperature=_float_or_none(payload))
    elif subtopic == "sensor/temperature":
        db.upsert_field(device_id, temperature=_float_or_none(payload))
    elif subtopic == "sensor/humidity":
        db.upsert_field(device_id, humidity=_float_or_none(payload))
    elif subtopic == "sensor/pressure":
        db.upsert_field(device_id, pressure=_float_or_none(payload))
    elif subtopic == "sensor/error":
        db.upsert_field(device_id, sensor_error=payload)
    elif subtopic == "system/rssi":
        db.upsert_field(device_id, rssi=_int_or_none(payload))
    elif subtopic == "system/version":
        db.upsert_field(device_id, app_version=payload)
    elif subtopic == "ota/state":
        db.upsert_field(device_id, ota_state=payload)
    elif subtopic == "config/state":
        db.handle_config_state(device_id, payload)
    elif subtopic == "log":
        try:
            entry = json.loads(payload)
            db.add_log(
                device_id=device_id,
                uptime_ms=entry.get("t"),
                lvl=str(entry.get("lvl", "INFO")),
                src=str(entry.get("src", "esp")),
                msg=str(entry.get("msg", payload)),
            )
        except Exception:
            db.add_log(device_id, None, "INFO", "raw", payload)
    elif subtopic == "logs/response":
        try:
            data = json.loads(payload)
            for entry in data.get("entries", []):
                db.add_log(
                    device_id=device_id,
                    uptime_ms=entry.get("t"),
                    lvl=str(entry.get("lvl", "INFO")),
                    src=str(entry.get("src", "esp")),
                    msg=str(entry.get("msg", "")),
                )
        except Exception:
            pass


mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
if MQTT_USER:
    mqtt_client.username_pw_set(MQTT_USER, MQTT_PASSWORD)
mqtt_client.on_connect = _on_mqtt_connect
mqtt_client.on_message = _on_mqtt_message


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        mqtt_client.connect_async(MQTT_HOST, MQTT_PORT, keepalive=60)
        mqtt_client.loop_start()
    except Exception as e:
        print("Initial MQTT connect_async warning:", e)
    yield
    try:
        mqtt_client.loop_stop()
        mqtt_client.disconnect()
    except Exception:
        pass
    db.close()


app = FastAPI(title="Microstat Fleet Manager", lifespan=lifespan)

static_dir = os.path.join(os.path.dirname(__file__), "static")
app.mount("/static", StaticFiles(directory=static_dir), name="static")


def _base_url(request: Request) -> str:
    if PUBLIC_BASE_URL:
        return PUBLIC_BASE_URL
    return str(request.base_url).rstrip("/")


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    with open(os.path.join(static_dir, "index.html"), "r", encoding="utf-8") as f:
        return HTMLResponse(f.read())


@app.get("/api/devices")
def api_devices() -> dict[str, Any]:
    return {
        "latest_version": read_app_version(SRC_DIR),
        "devices": db.list_devices(),
    }


@app.get("/api/logs")
def api_logs(
    device_id: str | None = None,
    level: str | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    return {"logs": db.list_logs(device_id=device_id, level=level, limit=limit)}


@app.post("/api/devices/{device_id}/control")
async def api_control(device_id: str, request: Request) -> dict[str, str]:
    body = await request.json()
    if "mode" in body:
        mqtt_client.publish(f"{device_id}/mode/set", str(body["mode"]))
    if "target_temperature" in body:
        mqtt_client.publish(
            f"{device_id}/target_temp/set", str(body["target_temperature"])
        )
    return {"status": "sent"}


@app.post("/api/devices/{device_id}/config")
async def api_set_config(device_id: str, request: Request) -> dict[str, str]:
    patch = await request.json()
    mqtt_client.publish(f"{device_id}/config/set", json.dumps(patch))
    return {"status": "sent"}


@app.post("/api/devices/{device_id}/reboot")
def api_reboot(device_id: str) -> dict[str, str]:
    mqtt_client.publish(f"{device_id}/system/reboot", "PRESS")
    return {"status": "sent"}


@app.post("/api/devices/{device_id}/logs/fetch")
def api_fetch_logs(device_id: str) -> dict[str, str]:
    mqtt_client.publish(f"{device_id}/logs/get", "1")
    return {"status": "requested"}


@app.post("/api/devices/{device_id}/ota")
def api_trigger_ota(device_id: str, request: Request) -> dict[str, str]:
    base = _base_url(request)
    version = read_app_version(SRC_DIR)
    payload = {
        "version": version,
        "manifest_url": f"{base}/ota/manifest.json",
    }
    mqtt_client.publish(f"{device_id}/ota/set", json.dumps(payload))
    return {"status": "triggered", "version": version}


@app.post("/api/ota/all")
def api_trigger_ota_all(request: Request) -> dict[str, Any]:
    base = _base_url(request)
    version = read_app_version(SRC_DIR)
    payload = json.dumps(
        {"version": version, "manifest_url": f"{base}/ota/manifest.json"}
    )
    triggered = []
    for dev in db.list_devices():
        if dev.get("status") == "online":
            did = dev["device_id"]
            mqtt_client.publish(f"{did}/ota/set", payload)
            triggered.append(did)
    return {"status": "triggered", "version": version, "devices": triggered}


@app.get("/ota/manifest.json")
def ota_manifest(request: Request) -> dict[str, Any]:
    base = _base_url(request)
    return build_manifest(SRC_DIR, base_url=f"{base}/ota/files")


@app.get("/ota/files/{rel_path:path}")
def ota_file(rel_path: str) -> FileResponse:
    full_path = resolve_safe_bundle_file(SRC_DIR, rel_path)
    if full_path is None:
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(full_path, media_type="text/plain")
