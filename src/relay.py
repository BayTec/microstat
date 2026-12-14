import asyncio
import logger
import time
from mode import HEAT_MODE, OFF_MODE
from micropython import const
from machine import Pin
from state import (
	MODE_STATE_KEY,
	SENSOR_HEALTHY_STATE_KEY,
	State,
	TARGET_TEMPERATURE_STATE_KEY,
	TEMPERATURE_STATE_KEY,
)

THRESHOLD = const(0.4)  # °C Spielraum um die Solltemperatur
HEAT_MODE_MAX_TEMP = const(25.0)  # °C Sicherheitslimit im HEAT_MODE
MIN_SWITCH_INTERVAL_MS = const(60_000)  # mind. 60s zwischen Schaltvorgängen


class Relay:
	state_changed_event: asyncio.Event
	_pin: Pin
	_is_on: bool
	_last_switch_ms: int
	_desired_on: bool | None
	_desired_reason: str
	_pending_event: asyncio.Event
	_threshold: float
	_min_switch_interval_ms: int
	_heat_mode_max_temp: float

	def __init__(
		self,
		pin: int,
		threshold: float = THRESHOLD,
		min_switch_interval_ms: int = MIN_SWITCH_INTERVAL_MS,
		heat_mode_max_temp: float = HEAT_MODE_MAX_TEMP,
	) -> None:
		self.state_changed_event = asyncio.Event()
		self._pin = Pin(pin, Pin.OUT, value=1)  # 1 = aus, 0 = ein
		self._is_on = False
		self._threshold = threshold
		self._min_switch_interval_ms = min_switch_interval_ms
		self._heat_mode_max_temp = heat_mode_max_temp
		self._last_switch_ms = time.ticks_add(time.ticks_ms(), -min_switch_interval_ms)
		self._desired_on = None
		self._desired_reason = ""
		self._pending_event = asyncio.Event()

	def update_config(
		self,
		threshold: float,
		min_switch_interval_ms: int,
		heat_mode_max_temp: float,
	) -> None:
		self._threshold = threshold
		self._min_switch_interval_ms = min_switch_interval_ms
		self._heat_mode_max_temp = heat_mode_max_temp

	def _apply_pin(self, turn_on: bool, now: int, reason: str) -> None:
		self._is_on = turn_on
		self._pin.value(0 if turn_on else 1)
		self._last_switch_ms = now
		logger.info(
			"relay", f"Switched {'ON' if turn_on else 'OFF'} ({reason})"
		)
		self.state_changed_event.set()

	def _set_state(self, turn_on: bool, reason: str) -> None:
		previous_desired = self._desired_on
		self._desired_on = turn_on
		self._desired_reason = reason
		if self._is_on == turn_on:
			return

		now = time.ticks_ms()
		remaining = self._min_switch_interval_ms - time.ticks_diff(
			now, self._last_switch_ms
		)
		if remaining > 0:
			if previous_desired != turn_on:
				logger.info(
					"relay",
					f"Deferring {'ON' if turn_on else 'OFF'} for {remaining}ms ({reason})",
				)
			self._pending_event.set()
			return

		self._apply_pin(turn_on, now, reason)

	async def run(self) -> None:
		"""Apply deferred relay transitions once the minimum switch cooldown elapses."""
		while True:
			await self._pending_event.wait()
			while True:
				self._pending_event.clear()
				if self._desired_on is None or self._is_on == self._desired_on:
					break
				now = time.ticks_ms()
				remaining = self._min_switch_interval_ms - time.ticks_diff(
					now, self._last_switch_ms
				)
				if remaining <= 0:
					self._apply_pin(
						self._desired_on, now, f"{self._desired_reason}, cooldown"
					)
					break
				await asyncio.sleep_ms(remaining)

	def handle_state_change(self, state: State, delta: list) -> None:
		if not any(
			key in delta
			for key in (
				TEMPERATURE_STATE_KEY,
				TARGET_TEMPERATURE_STATE_KEY,
				MODE_STATE_KEY,
				SENSOR_HEALTHY_STATE_KEY,
			)
		):
			return

		if not state.get(SENSOR_HEALTHY_STATE_KEY):
			self._set_state(False, "sensor_unhealthy")
			return

		temperature = state.get(TEMPERATURE_STATE_KEY)
		target_temperature = state.get(TARGET_TEMPERATURE_STATE_KEY)
		mode = state.get(MODE_STATE_KEY)

		if mode == OFF_MODE:
			self._set_state(False, "off_mode")
		elif mode == HEAT_MODE:
			# Für Durchfluss-Kalibrierung aktiv, aber sicherheitshalber begrenzt
			under_limit = temperature < self._heat_mode_max_temp
			self._set_state(
				under_limit,
				f"heat_mode temp={temperature}C",
			)
		else:
			if target_temperature is None or temperature is None:
				return
			if temperature <= target_temperature - self._threshold:
				self._set_state(
					True,
					f"auto temp={temperature}C <= {target_temperature - self._threshold}C",
				)
			elif temperature >= target_temperature + self._threshold:
				self._set_state(
					False,
					f"auto temp={temperature}C >= {target_temperature + self._threshold}C",
				)
			elif MODE_STATE_KEY in delta or TARGET_TEMPERATURE_STATE_KEY in delta:
				logger.info(
					"relay",
					f"Holding {'ON' if self._is_on else 'OFF'} in auto deadband (temp={temperature}C, target={target_temperature}C)",
				)

	def status(self) -> bool:
		return self._is_on