import asyncio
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
	_last_switch_ms: int
	_desired_on: bool | None
	_pending_event: asyncio.Event

	def __init__(self, pin: int) -> None:
		self.state_changed_event = asyncio.Event()
		self._pin = Pin(pin, Pin.OUT, value=1)  # 1 = aus, 0 = ein
		self._last_switch_ms = time.ticks_add(time.ticks_ms(), -MIN_SWITCH_INTERVAL_MS)
		self._desired_on = None
		self._pending_event = asyncio.Event()

	def _apply_pin(self, desired_value: int, now: int) -> None:
		self._pin.value(desired_value)
		self._last_switch_ms = now
		self.state_changed_event.set()

	def _set_state(self, turn_on: bool) -> None:
		self._desired_on = turn_on
		desired_value = 0 if turn_on else 1
		if self._pin.value() == desired_value:
			return

		now = time.ticks_ms()
		if time.ticks_diff(now, self._last_switch_ms) < MIN_SWITCH_INTERVAL_MS:
			self._pending_event.set()
			return

		self._apply_pin(desired_value, now)

	async def run(self) -> None:
		"""Apply deferred relay transitions once the minimum switch cooldown elapses."""
		while True:
			await self._pending_event.wait()
			while True:
				self._pending_event.clear()
				if self._desired_on is None:
					break
				desired_value = 0 if self._desired_on else 1
				if self._pin.value() == desired_value:
					break
				now = time.ticks_ms()
				remaining = MIN_SWITCH_INTERVAL_MS - time.ticks_diff(now, self._last_switch_ms)
				if remaining <= 0:
					self._apply_pin(desired_value, now)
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
			self._set_state(False)
			return

		temperature = state.get(TEMPERATURE_STATE_KEY)
		target_temperature = state.get(TARGET_TEMPERATURE_STATE_KEY)
		mode = state.get(MODE_STATE_KEY)

		if mode == OFF_MODE:
			self._set_state(False)
		elif mode == HEAT_MODE:
			# Für Durchfluss-Kalibrierung aktiv, aber sicherheitshalber bis max. 25.0 °C begrenzt
			self._set_state(temperature < HEAT_MODE_MAX_TEMP)
		else:
			if target_temperature is None or temperature is None:
				return
			if temperature <= target_temperature - THRESHOLD:
				self._set_state(True)
			elif temperature >= target_temperature + THRESHOLD:
				self._set_state(False)

	def status(self) -> bool:
		return self._pin.value() == 0