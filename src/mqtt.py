import asyncio
import json
import logger
import time
from app_config import load_config, public_config_view
from micropython import const
from mode import OFF_MODE
from state import (
    HUMIDITY_STATE_KEY,
    MODE_STATE_KEY,
    PRESSURE_STATE_KEY,
    RELAY_ACTIVE_STATE_KEY,
    SENSOR_HEALTHY_STATE_KEY,
    State,
    TARGET_TEMPERATURE_STATE_KEY,
    TEMPERATURE_STATE_KEY,
)
from umqtt.simple import MQTTClient
from network import STA_IF, WLAN
from version import APP_VERSION

CHECK_INTERVAL = const(1)  # seconds
MIN_RECONNECT_INTERVAL = const(2)  # seconds
MAX_RECONNECT_INTERVAL = const(30)  # seconds
KEEPALIVE_S = const(60)  # seconds
PING_INTERVAL_MS = const(25_000)  # send MQTT PINGREQ well before keepalive expires
RSSI_INTERVAL_MS = const(30_000)  # seconds between RSSI diagnostic checks
SOCKET_TIMEOUT_S = const(5)  # seconds


class MQTTHandler:
    client: MQTTClient
    connection_event: asyncio.Event
    _cfg: dict
    _id: str
    _broker: str
    _user: str
    _password: str
    _log_to_mqtt: bool
    _connected: bool
    _state: State | None
    _wlan_handler: object
    _last_tx_ms: int
    _last_rssi_ms: int
    _last_rssi_val: int | None
    _connected_link_generation: int
    _discovery_published: bool

    def __init__(
        self,
        callback,
        state: State | None = None,
        wlan_handler: object = None,
        cfg: dict | None = None,
    ) -> None:
        self.callback = callback
        self.connection_event = asyncio.Event()
        self._cfg = cfg if cfg is not None else load_config()
        self._id = self._cfg["id"]
        self._broker = self._cfg["mqtt_broker"]
        self._user = self._cfg["mqtt_user"]
        self._password = self._cfg["mqtt_password"]
        self._log_to_mqtt = bool(self._cfg.get("log_to_mqtt", True))

        device_id = self._id
        self.discover_topic = f"homeassistant/device/{device_id}/config"
        self.status_topic = f"{device_id}/status"
        self.target_temp_state_topic = f"{device_id}/target_temp/state"
        self.target_temp_set_topic = f"{device_id}/target_temp/set"
        self.mode_state_topic = f"{device_id}/mode/state"
        self.mode_set_topic = f"{device_id}/mode/set"
        self.action_topic = f"{device_id}/action"
        self.sensor_temp_topic = f"{device_id}/sensor/temperature"
        self.sensor_hum_topic = f"{device_id}/sensor/humidity"
        self.sensor_pres_topic = f"{device_id}/sensor/pressure"
        self.sensor_err_topic = f"{device_id}/sensor/error"
        self.log_topic = f"{device_id}/log"
        self.logs_get_topic = f"{device_id}/logs/get"
        self.logs_response_topic = f"{device_id}/logs/response"
        self.config_set_topic = f"{device_id}/config/set"
        self.config_get_topic = f"{device_id}/config/get"
        self.config_state_topic = f"{device_id}/config/state"
        self.enable_display_set_topic = f"{device_id}/config/enable_display/set"
        self.enable_display_state_topic = f"{device_id}/config/enable_display/state"
        self.enable_rotary_set_topic = f"{device_id}/config/enable_rotary_encoder/set"
        self.enable_rotary_state_topic = (
            f"{device_id}/config/enable_rotary_encoder/state"
        )
        self.system_reboot_topic = f"{device_id}/system/reboot"
        self.system_rssi_topic = f"{device_id}/system/rssi"
        self.system_version_topic = f"{device_id}/system/version"
        self.ota_set_topic = f"{device_id}/ota/set"
        self.ota_state_topic = f"{device_id}/ota/state"

        self._connected = False
        self._state = state
        self._wlan_handler = wlan_handler
        self._last_tx_ms = time.ticks_ms()
        self._last_rssi_ms = time.ticks_ms()
        self._last_rssi_val = None
        self._connected_link_generation = 0
        self._discovery_published = False
        self.client = self._create_client()

    def apply_config(self, cfg: dict) -> None:
        self._cfg = cfg
        self._log_to_mqtt = bool(cfg.get("log_to_mqtt", True))

    def _create_client(self) -> MQTTClient:
        client = MQTTClient(
            client_id=self._id,
            server=self._broker,
            user=self._user,
            password=self._password,
            keepalive=KEEPALIVE_S,
        )
        client.set_last_will(self.status_topic, "offline", retain=True)
        client.set_callback(self.callback)
        return client

    def _close_client(self) -> None:
        sock = getattr(self.client, "sock", None)
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
            self.client.sock = None

    def _set_socket_timeout(self) -> None:
        sock = getattr(self.client, "sock", None)
        if sock is not None and hasattr(sock, "settimeout"):
            sock.settimeout(SOCKET_TIMEOUT_S)

    def _wlan_connected(self) -> bool:
        if self._wlan_handler is not None:
            return self._wlan_handler.connected()
        return WLAN(STA_IF).isconnected()

    def _wlan_link_generation(self) -> int:
        if self._wlan_handler is not None:
            return self._wlan_handler.link_generation()
        return 0

    def connected(self) -> bool:
        return self._connected

    def _set_connected(self, connected: bool) -> None:
        if self._connected == connected:
            return
        self._connected = connected
        self.connection_event.set()

    def _disconnect(self) -> None:
        self._close_client()
        self._set_connected(False)

    def set_state(self, state: State) -> None:
        self._state = state

    async def run(self) -> None:
        self.connect()
        backoff = MIN_RECONNECT_INTERVAL

        while True:
            if self.connected():
                backoff = MIN_RECONNECT_INTERVAL
                if (
                    not self._wlan_connected()
                    or self._wlan_link_generation() != self._connected_link_generation
                ):
                    logger.warn("mqtt", "WLAN changed or dropped; resetting MQTT")
                    self._disconnect()
                    continue

                try:
                    self.client.check_msg()
                    # umqtt.simple.wait_msg() resets blocking mode; restore socket timeout
                    self._set_socket_timeout()

                    now = time.ticks_ms()
                    if time.ticks_diff(now, self._last_tx_ms) >= PING_INTERVAL_MS:
                        self.client.ping()
                        self._last_tx_ms = now

                    if time.ticks_diff(now, self._last_rssi_ms) >= RSSI_INTERVAL_MS:
                        self._last_rssi_ms = now
                        self.publish_rssi()

                    self.flush_logs()

                    await asyncio.sleep(CHECK_INTERVAL)
                except Exception as e:
                    logger.warn("mqtt", f"MQTT loop error: {e}")
                    self._disconnect()
            else:
                if not self._wlan_connected():
                    backoff = MIN_RECONNECT_INTERVAL
                    await asyncio.sleep(CHECK_INTERVAL)
                    continue

                self.connect()
                if self.connected():
                    backoff = MIN_RECONNECT_INTERVAL
                    continue

                wait_remaining = backoff
                backoff = min(backoff * 2, MAX_RECONNECT_INTERVAL)
                while wait_remaining > 0 and self._wlan_connected():
                    await asyncio.sleep(CHECK_INTERVAL)
                    wait_remaining -= CHECK_INTERVAL

    def _publish_discovery(self) -> None:
        try:
            with open("files/discovery.json", "r") as f:
                discovery_data = json.load(f)
        except Exception as e:
            logger.warn("mqtt", f"MQTT discovery load error: {e}")
            return

        if isinstance(discovery_data, dict):
            discovery_data.pop("_meta", None)

        self.client.publish(
            self.discover_topic, json.dumps(discovery_data), retain=True
        )

    def connect(self) -> None:
        if self._connected:
            return

        if not self._wlan_connected():
            self._disconnect()
            return

        try:
            self._close_client()
            self.client = self._create_client()
            logger.info("mqtt", "Connecting to MQTT broker...")
            self.client.connect(timeout=SOCKET_TIMEOUT_S)
            self._set_socket_timeout()

            if not self._discovery_published:
                self._publish_discovery()
                self._discovery_published = True
            self.client.subscribe(self.target_temp_set_topic)
            self.client.subscribe(self.mode_set_topic)
            self.client.subscribe(self.logs_get_topic)
            self.client.subscribe(self.config_set_topic)
            self.client.subscribe(self.config_get_topic)
            self.client.subscribe(self.enable_display_set_topic)
            self.client.subscribe(self.enable_rotary_set_topic)
            self.client.subscribe(self.system_reboot_topic)
            self.client.subscribe(self.ota_set_topic)
            self._set_socket_timeout()
            self.client.publish(self.status_topic, "online", retain=True)
            self.client.publish(self.system_version_topic, APP_VERSION, retain=True)

            self._last_tx_ms = time.ticks_ms()
            self._last_rssi_ms = time.ticks_ms()
            self._last_rssi_val = None
            self._connected_link_generation = self._wlan_link_generation()
            logger.info("mqtt", "MQTT broker connected")
            self._set_connected(True)

            # Aktuellen Zustand direkt nach dem Verbinden/Reconnect synchronisieren
            self.publish_full_state()
            self.publish_config()
            self.publish_rssi(force=True)
            self.publish_ota_state("idle")
        except Exception as e:
            logger.warn("mqtt", f"MQTT connection failed: {e}")
            self._disconnect()

    def publish(self, topic: str, msg: str, retain: bool = False) -> None:
        if not self._connected:
            return

        try:
            self._set_socket_timeout()
            self.client.publish(topic, msg, retain)
            self._last_tx_ms = time.ticks_ms()
        except Exception as e:
            logger.warn("mqtt", f"MQTT publish error: {e}")
            self._disconnect()

    def flush_logs(self, limit: int = 10) -> None:
        if not self._connected:
            return
        batch = logger.drain_mqtt_queue(limit=limit)
        if not self._log_to_mqtt:
            return
        for entry_json in batch:
            if not self._connected:
                break
            self.publish(self.log_topic, entry_json)

    def publish_log_history(self) -> None:
        if not self._connected:
            return
        self.publish(self.logs_response_topic, logger.get_history_json())

    def publish_config(self, cfg: dict | None = None) -> None:
        if not self._connected:
            return
        target_cfg = cfg if cfg is not None else self._cfg
        mac = (
            self._wlan_handler.mac_address()
            if self._wlan_handler is not None
            and hasattr(self._wlan_handler, "mac_address")
            else ""
        )
        self.publish(
            self.config_state_topic,
            json.dumps(public_config_view(target_cfg, mac=mac)),
            retain=True,
        )
        self.publish(
            self.enable_display_state_topic,
            "ON" if target_cfg.get("enable_display", True) else "OFF",
            retain=True,
        )
        self.publish(
            self.enable_rotary_state_topic,
            "ON" if target_cfg.get("enable_rotary_encoder", True) else "OFF",
            retain=True,
        )

    def publish_rssi(self, force: bool = False) -> None:
        if not self._connected or self._wlan_handler is None:
            return
        if not hasattr(self._wlan_handler, "rssi"):
            return
        rssi_val = self._wlan_handler.rssi()
        if rssi_val is None:
            return
        if (
            not force
            and self._last_rssi_val is not None
            and abs(rssi_val - self._last_rssi_val) < 2
        ):
            return
        self._last_rssi_val = rssi_val
        self.publish(self.system_rssi_topic, str(rssi_val))

    def publish_ota_state(self, state: str, detail: str = "") -> None:
        if not self._connected:
            return
        text = state if not detail else f"{state}: {detail}"
        self.publish(self.ota_state_topic, text)

    def publish_full_state(self, state: State | None = None) -> None:
        target_state = state if state is not None else self._state
        if not self._connected or target_state is None:
            return

        sensor_healthy = bool(target_state.get(SENSOR_HEALTHY_STATE_KEY))
        self.publish(self.sensor_err_topic, "OFF" if sensor_healthy else "ON")
        if sensor_healthy:
            self.publish(
                self.sensor_temp_topic,
                str(target_state.get(TEMPERATURE_STATE_KEY)),
            )
            self.publish(
                self.sensor_hum_topic, str(target_state.get(HUMIDITY_STATE_KEY))
            )
            self.publish(
                self.sensor_pres_topic, str(target_state.get(PRESSURE_STATE_KEY))
            )
        self.publish(
            self.target_temp_state_topic,
            str(target_state.get(TARGET_TEMPERATURE_STATE_KEY)),
        )
        self.publish(self.mode_state_topic, str(target_state.get(MODE_STATE_KEY)))
        self.publish(self.action_topic, self._resolve_action(target_state))

    @staticmethod
    def _resolve_action(state: State) -> str:
        if state.get(RELAY_ACTIVE_STATE_KEY):
            return "heating"
        if state.get(MODE_STATE_KEY) == OFF_MODE:
            return "off"
        return "idle"

    def handle_state_change(self, state: State, delta: list) -> None:
        if not self._connected:
            return

        if SENSOR_HEALTHY_STATE_KEY in delta:
            sensor_healthy = bool(state.get(SENSOR_HEALTHY_STATE_KEY))
            self.publish(self.sensor_err_topic, "OFF" if sensor_healthy else "ON")
        if TEMPERATURE_STATE_KEY in delta:
            self.publish(
                self.sensor_temp_topic, str(state.get(TEMPERATURE_STATE_KEY))
            )
        if HUMIDITY_STATE_KEY in delta:
            self.publish(self.sensor_hum_topic, str(state.get(HUMIDITY_STATE_KEY)))
        if PRESSURE_STATE_KEY in delta:
            self.publish(self.sensor_pres_topic, str(state.get(PRESSURE_STATE_KEY)))
        if TARGET_TEMPERATURE_STATE_KEY in delta:
            self.publish(
                self.target_temp_state_topic,
                str(state.get(TARGET_TEMPERATURE_STATE_KEY)),
            )
        if MODE_STATE_KEY in delta:
            self.publish(self.mode_state_topic, str(state.get(MODE_STATE_KEY)))
        if RELAY_ACTIVE_STATE_KEY in delta or MODE_STATE_KEY in delta:
            self.publish(self.action_topic, self._resolve_action(state))
