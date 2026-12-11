import asyncio
import json
import time
from config import ID, MQTT_BROKER, MQTT_PASSWORD, MQTT_USER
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

CHECK_INTERVAL = const(1)  # seconds
MIN_RECONNECT_INTERVAL = const(2)  # seconds
MAX_RECONNECT_INTERVAL = const(30)  # seconds
KEEPALIVE_S = const(60)  # seconds
PING_INTERVAL_MS = const(25_000)  # send MQTT PINGREQ well before keepalive expires
SOCKET_TIMEOUT_S = const(5)  # seconds

DISCOVER = f"homeassistant/device/{ID}/config"
STATUS = f"{ID}/status"
TARGET_TEMP_STATE = f"{ID}/target_temp/state"
TARGET_TEMP_SET = f"{ID}/target_temp/set"
MODE_STATE = f"{ID}/mode/state"
MODE_SET = f"{ID}/mode/set"
ACTION_STATE = f"{ID}/action"
SENSOR_TEMPERATURE = f"{ID}/sensor/temperature"
SENSOR_HUMIDITY = f"{ID}/sensor/humidity"
SENSOR_PRESSURE = f"{ID}/sensor/pressure"
SENSOR_ERROR = f"{ID}/sensor/error"


class MQTTHandler:
    client: MQTTClient
    connection_event: asyncio.Event
    _connected: bool
    _state: State | None
    _wlan_handler: object
    _last_tx_ms: int
    _connected_link_generation: int
    _discovery_published: bool

    def __init__(
        self,
        callback,
        state: State | None = None,
        wlan_handler: object = None,
    ) -> None:
        self.callback = callback
        self.connection_event = asyncio.Event()
        self._connected = False
        self._state = state
        self._wlan_handler = wlan_handler
        self._last_tx_ms = time.ticks_ms()
        self._connected_link_generation = 0
        self._discovery_published = False
        self.client = self._create_client()

    def _create_client(self) -> MQTTClient:
        client = MQTTClient(
            client_id=ID,
            server=MQTT_BROKER,
            user=MQTT_USER,
            password=MQTT_PASSWORD,
            keepalive=KEEPALIVE_S,
        )
        client.set_last_will(STATUS, "offline", retain=True)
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
                    print("WLAN changed or dropped; resetting MQTT connection.")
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

                    await asyncio.sleep(CHECK_INTERVAL)
                except Exception as e:
                    print("MQTT loop error:", e)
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
            print("MQTT discovery load error:", e)
            return

        if isinstance(discovery_data, dict):
            discovery_data.pop("_meta", None)

        self.client.publish(DISCOVER, json.dumps(discovery_data), retain=True)

    def connect(self) -> None:
        if self._connected:
            return

        if not self._wlan_connected():
            self._disconnect()
            return

        try:
            self._close_client()
            self.client = self._create_client()
            print("connecting to mqtt broker...")
            self.client.connect(timeout=SOCKET_TIMEOUT_S)
            self._set_socket_timeout()

            if not self._discovery_published:
                self._publish_discovery()
                self._discovery_published = True
            self.client.subscribe(TARGET_TEMP_SET)
            self.client.subscribe(MODE_SET)
            self._set_socket_timeout()
            self.client.publish(STATUS, "online", retain=True)

            self._last_tx_ms = time.ticks_ms()
            self._connected_link_generation = self._wlan_link_generation()
            print("mqtt broker connected.")
            self._set_connected(True)

            # Aktuellen Zustand direkt nach dem Verbinden/Reconnect synchronisieren
            self.publish_full_state()
        except Exception as e:
            print("MQTT connection failed:", e)
            self._disconnect()

    def publish(self, topic: str, msg: str, retain: bool = False) -> None:
        if not self._connected:
            return

        try:
            self._set_socket_timeout()
            self.client.publish(topic, msg, retain)
            self._last_tx_ms = time.ticks_ms()
        except Exception as e:
            print("MQTT publish error:", e)
            self._disconnect()

    def publish_full_state(self, state: State | None = None) -> None:
        target_state = state if state is not None else self._state
        if not self._connected or target_state is None:
            return

        sensor_healthy = bool(target_state.get(SENSOR_HEALTHY_STATE_KEY))
        self.publish(SENSOR_ERROR, "OFF" if sensor_healthy else "ON")
        if sensor_healthy:
            self.publish(
                SENSOR_TEMPERATURE, str(target_state.get(TEMPERATURE_STATE_KEY))
            )
            self.publish(SENSOR_HUMIDITY, str(target_state.get(HUMIDITY_STATE_KEY)))
            self.publish(SENSOR_PRESSURE, str(target_state.get(PRESSURE_STATE_KEY)))
        self.publish(
            TARGET_TEMP_STATE, str(target_state.get(TARGET_TEMPERATURE_STATE_KEY))
        )
        self.publish(MODE_STATE, str(target_state.get(MODE_STATE_KEY)))
        self.publish(ACTION_STATE, self._resolve_action(target_state))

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
            self.publish(SENSOR_ERROR, "OFF" if sensor_healthy else "ON")
        if TEMPERATURE_STATE_KEY in delta:
            self.publish(SENSOR_TEMPERATURE, str(state.get(TEMPERATURE_STATE_KEY)))
        if HUMIDITY_STATE_KEY in delta:
            self.publish(SENSOR_HUMIDITY, str(state.get(HUMIDITY_STATE_KEY)))
        if PRESSURE_STATE_KEY in delta:
            self.publish(SENSOR_PRESSURE, str(state.get(PRESSURE_STATE_KEY)))
        if TARGET_TEMPERATURE_STATE_KEY in delta:
            self.publish(
                TARGET_TEMP_STATE, str(state.get(TARGET_TEMPERATURE_STATE_KEY))
            )
        if MODE_STATE_KEY in delta:
            self.publish(MODE_STATE, str(state.get(MODE_STATE_KEY)))
        if RELAY_ACTIVE_STATE_KEY in delta or MODE_STATE_KEY in delta:
            self.publish(ACTION_STATE, self._resolve_action(state))
