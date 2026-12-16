import app_config
import asyncio
import json
import logger
import machine
import mqtt
import ota
import time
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
from machine import Pin, SoftI2C, WDT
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
I2C_FREQ = const(50000)
# /--- I2C ---

# --- FIXED VALUES WLANhandler
CYCLE_INTERVAL = const(0.1)  # seconds
# /--- FIXED VALUES ---

# --- Other fixed values ---
WDT_TIMEOUT_MS = const(60_000)  # 60s Timeout als Sicherheitsnetz
CONFIG_ROLLBACK_TIMEOUT_S = const(60)  # seconds to confirm new WiFi/MQTT config
# /--- Other fixed values ---


class App:
    cfg: dict
    state: State
    persistence: StatePersistence
    rotary_encoder: RotaryEncoder | None
    relay: Relay
    thermostat: Thermostat
    display: Display | None
    wlan_handler: WLANhandler
    mqtt_handler: mqtt.MQTTHandler

    _sensor_event_subscription: Subscription
    _rotary_event_subscription: Subscription | None
    _button_event_subscription: Subscription | None
    _wlan_connection_subscription: Subscription
    _mqtt_connection_subscription: Subscription
    _relay_state_subscription: Subscription
    _state_changed_event_subscription: Subscription
    _initial_relay_synced: bool
    _reboot_pending: bool
    _ota_running: bool

    def __init__(self) -> None:
        self.cfg = app_config.load_config()
        enable_display = bool(self.cfg["enable_display"])
        enable_rotary = bool(self.cfg["enable_rotary_encoder"])

        reset_cause = (
            machine.reset_cause() if hasattr(machine, "reset_cause") else "unknown"
        )
        logger.info(
            "app",
            f"Booting id={self.cfg['id']} (reset_cause={reset_cause}, display={enable_display}, rotary={enable_rotary})",
        )

        # --- STATE ---
        self.persistence = StatePersistence()
        restored_mode, restored_target_temp = self.persistence.load()
        logger.info(
            "app",
            f"Restored state: mode={restored_mode}, target={restored_target_temp}C",
        )
        self.state = State(
            target_temperature=restored_target_temp,
            mode=restored_mode,
        )
        self._initial_relay_synced = False
        self._reboot_pending = False
        self._ota_running = False
        # /--- STATE ---

        # --- HARDWARE ---
        if enable_rotary:
            self.rotary_encoder = RotaryEncoder(
                clk=ROTARY_ENCODER_CLK_PIN,
                dt=ROTARY_ENCODER_DT_PIN,
                sw=ROTARY_ENCODER_SW_PIN,
            )
        else:
            self.rotary_encoder = None
            logger.info("app", "Rotary encoder disabled by config")

        self.relay = Relay(
            pin=RELAY_PIN,
            threshold=self.cfg["threshold"],
            min_switch_interval_ms=self.cfg["min_switch_interval_ms"],
            heat_mode_max_temp=self.cfg["heat_mode_max_temp"],
        )

        self.i2c = SoftI2C(scl=Pin(SCL_PIN), sda=Pin(SDA_PIN), freq=I2C_FREQ)
        self.thermostat = Thermostat(
            scl=SCL_PIN, sda=SDA_PIN, i2c=self.i2c, freq=I2C_FREQ
        )
        if enable_display:
            self.display = Display(scl=SCL_PIN, sda=SDA_PIN, i2c=self.i2c)
        else:
            self.display = None
            logger.info("app", "OLED display disabled by config")
        # /--- HARDWARE ---

        # --- WLAN ---
        self.wlan_handler = WLANhandler(
            device_id=self.cfg["id"],
            ssid=self.cfg["wlan_ssid"],
            password=self.cfg["wlan_password"],
        )
        # /--- WLAN ---

        # --- MQTT ---
        self.mqtt_handler = mqtt.MQTTHandler(
            self.mqtt_callback,
            state=self.state,
            wlan_handler=self.wlan_handler,
            cfg=self.cfg,
        )
        # /--- MQTT ---
        pass

    # --- MAIN LOOP ---
    async def run(self) -> None:
        wdt = WDT(timeout=WDT_TIMEOUT_MS)

        self._sensor_event_subscription = subscribe_event(
            self.thermostat.sensor_event, self._sensor_event_listener
        )

        if self.rotary_encoder is not None:
            self._rotary_event_subscription = subscribe_event(
                self.rotary_encoder.rotary_event, self._rotary_event_listener
            )

            self._button_event_subscription = subscribe_event(
                self.rotary_encoder.button_event, self._button_event_listener
            )
        else:
            self._rotary_event_subscription = None
            self._button_event_subscription = None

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

        if self.display is not None:
            self.display.handle_state_change(self.state)

        asyncio.create_task(self.thermostat.run())
        if self.rotary_encoder is not None:
            asyncio.create_task(self.rotary_encoder.run())
        asyncio.create_task(self.relay.run())
        asyncio.create_task(self.wlan_handler.run())
        asyncio.create_task(self.mqtt_handler.run())
        asyncio.create_task(self.persistence.run())
        if app_config.has_pending_verification():
            asyncio.create_task(self._config_rollback_guard())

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
        if self.rotary_encoder is None:
            return
        state = self.state
        target_temp = float(state.get(TARGET_TEMPERATURE_STATE_KEY))
        delta = self.rotary_encoder.drain_delta()
        new_target_temp = normalize_target_temperature(
            target_temp + delta * TARGET_TEMP_STEP_SIZE
        )
        logger.info("rotary", f"Target temp set to {new_target_temp}C (delta={delta})")
        state.begin()
        state.set(TARGET_TEMPERATURE_STATE_KEY, new_target_temp)
        state.commit()

    def _button_event_listener(self) -> None:
        state = self.state
        mode = state.get(MODE_STATE_KEY)
        updated_mode = next_mode(mode)
        logger.info("rotary", f"Mode cycled {mode} -> {updated_mode}")
        state.begin()
        state.set(MODE_STATE_KEY, updated_mode)
        state.commit()

    def _wlan_connection_listener(self) -> None:
        state = self.state
        state.begin()
        state.set(WLAN_CONNECTED_STATE_KEY, self.wlan_handler.connected())
        state.commit()

    def _mqtt_connection_listener(self) -> None:
        connected = self.mqtt_handler.connected()
        if connected:
            ota.confirm_pending()
        state = self.state
        state.begin()
        state.set(MQTT_CONNECTED_STATE_KEY, connected)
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
        if self.display is not None:
            self.display.handle_state_change(state, delta)
        self.mqtt_handler.handle_state_change(state, delta)
        self.persistence.handle_state_change(state, delta)

    async def _delayed_reboot(self) -> None:
        self.mqtt_handler.flush_logs(limit=20)
        await asyncio.sleep(1)
        machine.reset()

    async def _config_rollback_guard(self) -> None:
        logger.warn(
            "config",
            f"Pending network config verification ({CONFIG_ROLLBACK_TIMEOUT_S}s timeout)",
        )
        start_ms = time.ticks_ms()
        while time.ticks_diff(time.ticks_ms(), start_ms) < CONFIG_ROLLBACK_TIMEOUT_S * 1000:
            if self.mqtt_handler.connected():
                app_config.confirm_pending()
                logger.info("config", "Pending configuration confirmed online")
                return
            await asyncio.sleep(1)

        logger.error(
            "config",
            "Could not reach MQTT with new config; rolling back and rebooting",
        )
        app_config.rollback_pending()
        await asyncio.sleep(1)
        machine.reset()

    def _apply_config_patch(self, patch: dict) -> None:
        try:
            new_cfg, changed, requires_reboot, needs_rollback = (
                app_config.apply_patch(self.cfg, patch)
            )
        except Exception as e:
            logger.warn("config", f"Rejected remote config update: {e}")
            return

        if not changed:
            self.mqtt_handler.publish_config(self.cfg)
            return

        app_config.save_config(
            new_cfg,
            previous_cfg=self.cfg,
            with_rollback_guard=needs_rollback,
        )
        self.cfg = new_cfg
        self.mqtt_handler.apply_config(new_cfg)
        self.relay.update_config(
            new_cfg["threshold"],
            new_cfg["min_switch_interval_ms"],
            new_cfg["heat_mode_max_temp"],
        )
        self.mqtt_handler.publish_config(self.cfg)

        if requires_reboot and not self._reboot_pending:
            self._reboot_pending = True
            logger.info("config", f"Config updated {changed}; rebooting to apply")
            asyncio.create_task(self._delayed_reboot())
        else:
            logger.info("config", f"Live config updated {changed}")
            self.relay.handle_state_change(
                self.state, [TARGET_TEMPERATURE_STATE_KEY]
            )

    async def _run_ota(self, manifest_url: str, expected_version: str | None) -> None:
        if self._ota_running:
            return
        self._ota_running = True
        try:
            ok = await ota.perform_ota(
                manifest_url=manifest_url,
                expected_version=expected_version,
                status_cb=self.mqtt_handler.publish_ota_state,
            )
            if ok and not self._reboot_pending:
                self._reboot_pending = True
                await self._delayed_reboot()
        finally:
            self._ota_running = False

    def mqtt_callback(self, topic: bytes, msg: bytes) -> None:
        try:
            topic_str = topic.decode()
            msg_str = msg.decode().strip()
        except Exception as e:
            logger.warn("mqtt", f"MQTT decode error: {e}")
            return

        state = self.state

        if topic_str == self.mqtt_handler.target_temp_set_topic:
            try:
                value = float(msg_str)
            except ValueError:
                logger.warn("mqtt", f"Invalid target temp payload: {msg_str}")
                return

            # NaN / Inf abfangen
            if value != value or abs(value) == float("inf"):
                logger.warn("mqtt", f"Non-finite target temp payload: {msg_str}")
                return

            normalized = normalize_target_temperature(value)
            logger.info("mqtt", f"Remote target temp set to {normalized}C")
            state.begin()
            state.set(TARGET_TEMPERATURE_STATE_KEY, normalized)
            state.commit()

        elif topic_str == self.mqtt_handler.mode_set_topic:
            if msg_str not in VALID_MODES:
                logger.warn("mqtt", f"Invalid mode payload: {msg_str}")
                return
            logger.info("mqtt", f"Remote mode set to {msg_str}")
            state.begin()
            state.set(MODE_STATE_KEY, msg_str)
            state.commit()

        elif topic_str == self.mqtt_handler.logs_get_topic:
            self.mqtt_handler.publish_log_history()

        elif topic_str == self.mqtt_handler.config_get_topic:
            self.mqtt_handler.publish_config(self.cfg)

        elif topic_str == self.mqtt_handler.config_set_topic:
            try:
                patch = json.loads(msg_str)
            except Exception as e:
                logger.warn("config", f"Invalid config JSON: {e}")
                return
            self._apply_config_patch(patch)

        elif topic_str == self.mqtt_handler.enable_display_set_topic:
            if msg_str in ("ON", "OFF"):
                self._apply_config_patch({"enable_display": msg_str == "ON"})

        elif topic_str == self.mqtt_handler.enable_rotary_set_topic:
            if msg_str in ("ON", "OFF"):
                self._apply_config_patch({"enable_rotary_encoder": msg_str == "ON"})

        elif topic_str == self.mqtt_handler.ota_set_topic:
            if self._ota_running:
                logger.warn("ota", "OTA already in progress; ignoring request")
                return
            try:
                payload = json.loads(msg_str)
                manifest_url = payload.get("manifest_url")
                expected_version = payload.get("version")
            except Exception as e:
                logger.warn("ota", f"Invalid OTA payload: {e}")
                self.mqtt_handler.publish_ota_state("error", "invalid payload")
                return
            if not isinstance(manifest_url, str) or not manifest_url:
                self.mqtt_handler.publish_ota_state("error", "missing manifest_url")
                return
            asyncio.create_task(self._run_ota(manifest_url, expected_version))

        elif topic_str == self.mqtt_handler.system_reboot_topic:
            if msg_str == "PRESS" and not self._reboot_pending:
                self._reboot_pending = True
                logger.info("app", "Remote reboot requested")
                asyncio.create_task(self._delayed_reboot())

    # /--- FUNCTION DECLARATION ---


app = App()
asyncio.run(app.run())
