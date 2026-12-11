import asyncio
import json
from config import ID, MQTT_BROKER, MQTT_PASSWORD, MQTT_USER
from micropython import const
from state import (
    HUMIDITY_STATE_KEY,
    MODE_STATE_KEY,
    PRESSURE_STATE_KEY,
    State,
    TARGET_TEMPERATURE_STATE_KEY,
    TEMPERATURE_STATE_KEY,
)
from umqtt.simple import MQTTClient
from network import STA_IF, WLAN

CHECK_INTERVAL = const(1)  # seconds
RECONNECT_INTERVAL = const(30)  # seconds

DISCOVER = f"homeassistant/device/{ID}/config"
STATUS = f"{ID}/status"
TARGET_TEMP_STATE = f"{ID}/target_temp/state"
TARGET_TEMP_SET = f"{ID}/target_temp/set"
MODE_STATE = f"{ID}/mode/state"
MODE_SET = f"{ID}/mode/set"
SENSOR_TEMPERATURE = f"{ID}/sensor/temperature"
SENSOR_HUMIDITY = f"{ID}/sensor/humidity"
SENSOR_PRESSURE = f"{ID}/sensor/pressure"


class MQTTHandler:
    client: MQTTClient
    connection_event: asyncio.Event
    _connected: bool
    _state: State | None

    def __init__(self, callback, state: State | None = None) -> None:
        self.callback = callback
        self.connection_event = asyncio.Event()
        self._connected = False
        self._state = state

        client = MQTTClient(
            client_id=ID,
            server=MQTT_BROKER,
            user=MQTT_USER,
            password=MQTT_PASSWORD,
            keepalive=60,
        )
        client.set_last_will(STATUS, "offline", retain=True)
        client.set_callback(self.callback)
        self.client = client

    def connected(self) -> bool:
        return self._connected

    def _set_connected(self, connected: bool) -> None:
        if self._connected == connected:
            return
        self._connected = connected
        self.connection_event.set()

    def set_state(self, state: State) -> None:
        self._state = state

    async def run(self) -> None:
        self.connect()

        while True:
            if self.connected():
                if not WLAN(STA_IF).isconnected():
                    self._set_connected(False)
                    continue
                try:
                    self.client.check_msg()
                    await asyncio.sleep(CHECK_INTERVAL)
                except Exception as e:
                    print("MQTT check_msg error:", e)
                    self._set_connected(False)
            else:
                await asyncio.sleep(RECONNECT_INTERVAL)
                self.connect()

    def _publish_discovery(self) -> None:
        try:
            with open("files/discovery.json", "r") as f:
                discovery_data = json.load(f)

            if isinstance(discovery_data, dict):
                discovery_data.pop("_meta", None)

            self.client.publish(DISCOVER, json.dumps(discovery_data), retain=True)
        except Exception as e:
            print("MQTT discovery publish error:", e)

    def connect(self) -> None:
        if self._connected:
            return

        if not WLAN(STA_IF).isconnected():
            print("Skipping MQTT connect: WLAN not connected.")
            self._set_connected(False)
            return

        try:
            print("connecting to mqtt broker...")
            self.client.connect()
            print("mqtt broker connected.")
            self._set_connected(True)

            self._publish_discovery()
            self.client.subscribe(TARGET_TEMP_SET)
            self.client.subscribe(MODE_SET)
            self.client.publish(STATUS, "online", retain=True)

            # Aktuellen Zustand direkt nach dem Verbinden/Reconnect synchronisieren
            self.publish_full_state()
        except Exception as e:
            print("MQTT connection failed:", e)
            self._set_connected(False)

    def publish(self, topic: str, msg: str, retain: bool = False) -> None:
        if not self._connected:
            return

        try:
            self.client.publish(topic, msg, retain)
        except Exception as e:
            print("MQTT publish error:", e)
            self._set_connected(False)

    def publish_full_state(self, state: State | None = None) -> None:
        target_state = state if state is not None else self._state
        if not self._connected or target_state is None:
            return

        self.publish(SENSOR_TEMPERATURE, str(target_state.get(TEMPERATURE_STATE_KEY)))
        self.publish(SENSOR_HUMIDITY, str(target_state.get(HUMIDITY_STATE_KEY)))
        self.publish(SENSOR_PRESSURE, str(target_state.get(PRESSURE_STATE_KEY)))
        self.publish(
            TARGET_TEMP_STATE, str(target_state.get(TARGET_TEMPERATURE_STATE_KEY))
        )
        self.publish(MODE_STATE, str(target_state.get(MODE_STATE_KEY)))

    def handle_state_change(self, state: State, delta: list) -> None:
        if not self._connected:
            return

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
