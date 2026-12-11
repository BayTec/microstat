import asyncio
import mqtt
from state import (
    State,
    TARGET_TEMPERATURE_STATE_KEY,
    MODE_STATE_KEY,
    TEMPERATURE_STATE_KEY,
    PRESSURE_STATE_KEY,
    HUMIDITY_STATE_KEY,
    SENSOR_HEALTHY_STATE_KEY,
    WLAN_CONNECTED_STATE_KEY,
    MQTT_CONNECTED_STATE_KEY,
    RELAY_ACTIVE_STATE_KEY,
    TARGET_TEMP_STEP_SIZE,
    normalize_target_temperature,
)
from mode import next_mode, VALID_MODES
from persistence import StatePersistence
from rotary_encoder import RotaryEncoder
from wlan import WLANhandler
from relay import Relay
from thermostat import Thermostat
from display import Display
from micropython import const
from machine import I2C, Pin, WDT
from asyncio_extensions import Subscription, subscribe_event

# --- PIN assignment ---
ROTARY_ENCODER_CLK_PIN = const(2)
ROTARY_ENCODER_DT_PIN = const(3)
ROTARY_ENCODER_SW_PIN = const(4)

RELAY_PIN = const(5)

SCL_PIN = const(22)
SDA_PIN = const(21)
# /--- PIN assignment ---

# --- I2C ---
I2C_FREQ = const(400000)
# /--- I2C ---

# --- FIXED VALUES WLANhandler
CYCLE_INTERVAL = const(0.1)  # seconds
# /--- FIXED VALUES ---

# --- Other fixed values ---
WDT_TIMEOUT_MS = const(60_000)  # 60s Timeout als Sicherheitsnetz
# /--- Other fixed values ---


class App:
    state: State
    persistence: StatePersistence
    rotary_encoder: RotaryEncoder
    relay: Relay
    thermostat: Thermostat
    display: Display
    wlan_handler: WLANhandler
    mqtt_handler: mqtt.MQTTHandler

    _sensor_event_subscription: Subscription
    _rotary_event_subscription: Subscription
    _button_event_subscription: Subscription
    _wlan_connection_subscription: Subscription
    _mqtt_connection_subscription: Subscription
    _relay_state_subscription: Subscription
    _state_changed_event_subscription: Subscription
    _initial_relay_synced: bool

    def __init__(self) -> None:
        # --- STATE ---
        self.persistence = StatePersistence()
        restored_mode, restored_target_temp = self.persistence.load()
        self.state = State(
            target_temperature=restored_target_temp,
            mode=restored_mode,
        )
        self._initial_relay_synced = False
        # /--- STATE ---

        # --- HARDWARE ---
        self.rotary_encoder = RotaryEncoder(
            clk=ROTARY_ENCODER_CLK_PIN,
            dt=ROTARY_ENCODER_DT_PIN,
            sw=ROTARY_ENCODER_SW_PIN,
        )

        self.relay = Relay(pin=RELAY_PIN)

        self.i2c = I2C(0, scl=Pin(SCL_PIN), sda=Pin(SDA_PIN), freq=I2C_FREQ)
        self.thermostat = Thermostat(scl=SCL_PIN, sda=SDA_PIN, i2c=self.i2c)
        self.display = Display(scl=SCL_PIN, sda=SDA_PIN, i2c=self.i2c)
        # /--- HARDWARE ---

        # --- WLAN ---
        self.wlan_handler = WLANhandler()
        # /--- WLAN ---

        # --- MQTT ---
        self.mqtt_handler = mqtt.MQTTHandler(
            self.mqtt_callback,
            state=self.state,
            wlan_handler=self.wlan_handler,
        )
        # /--- MQTT ---
        pass

    # --- MAIN LOOP ---
    async def run(self) -> None:
        wdt = WDT(timeout=WDT_TIMEOUT_MS)

        self._sensor_event_subscription = subscribe_event(
            self.thermostat.sensor_event, self._sensor_event_listener
        )

        self._rotary_event_subscription = subscribe_event(
            self.rotary_encoder.rotary_event, self._rotary_event_listener
        )

        self._button_event_subscription = subscribe_event(
            self.rotary_encoder.button_event, self._button_event_listener
        )

        self._wlan_connection_subscription = subscribe_event(
            self.wlan_handler.connection_event, self._wlan_connection_listener
        )

        self._mqtt_connection_subscription = subscribe_event(
            self.mqtt_handler.connection_event, self._mqtt_connection_listener
        )

        self._relay_state_subscription = subscribe_event(
            self.relay.state_changed_event, self._relay_state_listener
        )

        self._state_changed_event_subscription = subscribe_event(
            self.state.changed_event, self._state_changed_event_listener
        )

        self.display.handle_state_change(self.state)

        asyncio.create_task(self.thermostat.run())
        asyncio.create_task(self.rotary_encoder.run())
        asyncio.create_task(self.relay.run())
        asyncio.create_task(self.wlan_handler.run())
        asyncio.create_task(self.mqtt_handler.run())
        asyncio.create_task(self.persistence.run())

        while True:
            wdt.feed()
            await asyncio.sleep(CYCLE_INTERVAL)

    # /--- MAIN LOOP ---

    # --- FUNCTION DECLARATION ---
    def _sensor_event_listener(self) -> None:
        thermostat = self.thermostat

        state = self.state
        state.begin()
        state.set(SENSOR_HEALTHY_STATE_KEY, thermostat.sensor_healthy)
        if thermostat.sensor_healthy:
            state.set(TEMPERATURE_STATE_KEY, thermostat.temperature)
            state.set(HUMIDITY_STATE_KEY, thermostat.humidity)
            state.set(PRESSURE_STATE_KEY, thermostat.pressure)
        state.commit()

        if not self._initial_relay_synced and thermostat.sensor_healthy:
            self._initial_relay_synced = True
            self.relay.handle_state_change(state, [TEMPERATURE_STATE_KEY])

    def _rotary_event_listener(self) -> None:
        state = self.state
        target_temp = float(state.get(TARGET_TEMPERATURE_STATE_KEY))
        delta = self.rotary_encoder.drain_delta()
        new_target_temp = normalize_target_temperature(
            target_temp + delta * TARGET_TEMP_STEP_SIZE
        )
        state.begin()
        state.set(TARGET_TEMPERATURE_STATE_KEY, new_target_temp)
        state.commit()

    def _button_event_listener(self) -> None:
        state = self.state
        mode = state.get(MODE_STATE_KEY)
        state.begin()
        state.set(MODE_STATE_KEY, next_mode(mode))
        state.commit()

    def _wlan_connection_listener(self) -> None:
        state = self.state
        state.begin()
        state.set(WLAN_CONNECTED_STATE_KEY, self.wlan_handler.connected())
        state.commit()

    def _mqtt_connection_listener(self) -> None:
        state = self.state
        state.begin()
        state.set(MQTT_CONNECTED_STATE_KEY, self.mqtt_handler.connected())
        state.commit()

    def _relay_state_listener(self) -> None:
        state = self.state
        state.begin()
        state.set(RELAY_ACTIVE_STATE_KEY, self.relay.status())
        state.commit()

    def _state_changed_event_listener(self) -> None:
        state = self.state
        delta = state.drain_delta()

        if not delta:
            return

        self.relay.handle_state_change(state, delta)
        self.display.handle_state_change(state, delta)
        self.mqtt_handler.handle_state_change(state, delta)
        self.persistence.handle_state_change(state, delta)

    def mqtt_callback(self, topic: bytes, msg: bytes) -> None:
        try:
            topic_str = topic.decode()
            msg_str = msg.decode().strip()
        except Exception as e:
            print("MQTT decode error:", e)
            return

        state = self.state

        if topic_str == mqtt.TARGET_TEMP_SET:
            try:
                value = float(msg_str)
            except ValueError:
                print("Invalid target temp payload:", msg_str)
                return

            # NaN / Inf abfangen
            if value != value or abs(value) == float("inf"):
                print("Non-finite target temp payload:", msg_str)
                return

            normalized = normalize_target_temperature(value)
            state.begin()
            state.set(TARGET_TEMPERATURE_STATE_KEY, normalized)
            state.commit()

        elif topic_str == mqtt.MODE_SET:
            if msg_str not in VALID_MODES:
                print("Invalid mode payload:", msg_str)
                return
            state.begin()
            state.set(MODE_STATE_KEY, msg_str)
            state.commit()

    # /--- FUNCTION DECLARATION ---


app = App()
asyncio.run(app.run())
