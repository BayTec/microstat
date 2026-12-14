from asyncio import Event, ThreadSafeFlag, create_task, sleep_ms
import logger
import machine
import time
from machine import Pin
from micropython import const

ROTARY_DEBOUNCE = const(50)  # milliseconds
BUTTON_DEBOUNCE = const(40)  # milliseconds
BUTTON_COOLDOWN_MS = const(300)  # minimum ms between accepted mode button presses


class RotaryEncoder:
	rotary_event: Event
	button_event: Event

	_rotary_flag: ThreadSafeFlag
	_button_flag: ThreadSafeFlag

	_delta: int
	_last_button_ms: int
	_clk: Pin
	_dt: Pin
	_sw: Pin

	def __init__(self, clk: int, dt: int, sw: int) -> None:
		self.rotary_event = Event()
		self.button_event = Event()

		self._rotary_flag = ThreadSafeFlag()
		self._button_flag = ThreadSafeFlag()

		self._delta = 0
		self._last_button_ms = time.ticks_add(time.ticks_ms(), -BUTTON_COOLDOWN_MS)

		self._clk = Pin(clk, Pin.IN, Pin.PULL_UP)
		self._dt = Pin(dt, Pin.IN, Pin.PULL_UP)
		self._sw = Pin(sw, Pin.IN, Pin.PULL_UP)

		self._clk.irq(
			trigger=Pin.IRQ_FALLING | Pin.IRQ_RISING,
			handler=self._rotary_irq_callback,
		)
		self._sw.irq(trigger=Pin.IRQ_FALLING, handler=self._button_irq_callback)

	async def run(self) -> None:
		create_task(self._rotary_flag_listener())
		await self._button_flag_listener()

	def drain_delta(self) -> int:
		if hasattr(machine, "disable_irq"):
			irq_state = machine.disable_irq()
			delta = self._delta
			self._delta = 0
			machine.enable_irq(irq_state)
			return delta

		delta = self._delta
		self._delta -= delta
		return delta

	def _rotary_irq_callback(self, _) -> None:
		self._delta += 1 if self._clk.value() != self._dt.value() else -1
		self._rotary_flag.set()

	def _button_irq_callback(self, _) -> None:
		if self._sw.value() == 0:
			self._button_flag.set()

	async def _rotary_flag_listener(self) -> None:
		while True:
			await self._rotary_flag.wait()
			await sleep_ms(ROTARY_DEBOUNCE)
			self.rotary_event.set()

	async def _button_flag_listener(self) -> None:
		while True:
			await self._button_flag.wait()
			await sleep_ms(BUTTON_DEBOUNCE)
			# Reject transient noise/EMI spikes that do not hold the button LOW
			if self._sw.value() != 0:
				logger.debug("rotary", "Ignored transient button glitch")
				continue

			now = time.ticks_ms()
			if time.ticks_diff(now, self._last_button_ms) < BUTTON_COOLDOWN_MS:
				continue

			self._last_button_ms = now
			# Wait for release so bounce on release cannot re-trigger immediately
			while self._sw.value() == 0:
				await sleep_ms(20)
			await sleep_ms(BUTTON_DEBOUNCE)

			logger.info("rotary", "Mode button pressed")
			self.button_event.set()