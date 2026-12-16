from framebuf import FrameBuffer, MONO_HLSB
import logger
from mode import AUTO_MODE, HEAT_MODE, OFF_MODE
from state import (
	State,
	TEMPERATURE_STATE_KEY,
	TARGET_TEMPERATURE_STATE_KEY,
	HUMIDITY_STATE_KEY,
	MODE_STATE_KEY,
	SENSOR_HEALTHY_STATE_KEY,
	WLAN_CONNECTED_STATE_KEY,
	MQTT_CONNECTED_STATE_KEY,
)
from lib.sh1106 import SH1106_I2C
from machine import Pin, SoftI2C
from micropython import const

WIDTH = const(128)
HEIGHT = const(64)
FREQUENCY = const(50000)

STATUS_ICON_Y = const(2)
WIFI_ICON_X = const(111)
WIFI_ICON_WIDTH = const(7)
MQTT_ICON_X = const(122)
MQTT_ICON_WIDTH = const(5)

MODE_ICON_X = const(0)
MODE_ICON_Y = const(0)
MODE_ICON_WIDTH = const(7)

_WIFI_ICON = (
	0b0111110,
	0b1000001,
	0b0011100,
	0b0000000,
	0b0001000,
)

_MQTT_ICON = (
	0b10001,
	0b11011,
	0b10101,
	0b10001,
	0b10001,
)

_AUTO_ICON = (
	0b0011101,
	0b0100011,
	0b1000111,
	0b0000000,
	0b1110001,
	0b1100010,
	0b1011100,
)

_HEAT_ICON = (
	0b0010000,
	0b0011100,
	0b0111110,
	0b1100011,
	0b1001001,
	0b1000001,
	0b0111110,
)

_OFF_ICON = (
	0b0001000,
	0b0101010,
	0b1001001,
	0b1000001,
	0b1000001,
	0b0100010,
	0b0011100,
)

_MODE_DISPLAY = {
	AUTO_MODE: _AUTO_ICON,
	HEAT_MODE: _HEAT_ICON,
	OFF_MODE: _OFF_ICON,
}

_DEGREE_ICON = (
	0b010,
	0b101,
	0b010,
)
_DEGREE_ICON_WIDTH = const(3)
_DEGREE_ADVANCE = const(4)

_DISPLAYED_KEYS = (
	TEMPERATURE_STATE_KEY,
	TARGET_TEMPERATURE_STATE_KEY,
	HUMIDITY_STATE_KEY,
	MODE_STATE_KEY,
	SENSOR_HEALTHY_STATE_KEY,
	WLAN_CONNECTED_STATE_KEY,
	MQTT_CONNECTED_STATE_KEY,
)


def _draw_bitmap(
	display: SH1106_I2C,
	rows: tuple[int, ...],
	width: int,
	x: int,
	y: int,
	scale: int = 1,
	color: int = 1,
) -> None:
	for row_idx, row in enumerate(rows):
		for col_idx in range(width):
			if row & (1 << (width - 1 - col_idx)):
				for dx in range(scale):
					for dy in range(scale):
						display.pixel(
							x + col_idx * scale + dx,
							y + row_idx * scale + dy,
							color,
						)


def _draw_status_indicator(
	display: SH1106_I2C,
	connected: bool,
	rows: tuple[int, ...],
	width: int,
	x: int,
	y: int,
) -> None:
	if not connected:
		# Single subtle baseline dot when disconnected
		display.pixel(x + width // 2, y + len(rows) - 1, 1)
		return

	_draw_bitmap(display, rows, width, x, y)


def _draw_mode_indicator(display: SH1106_I2C, mode: str) -> None:
	icon = _MODE_DISPLAY.get(mode)
	if icon is None:
		display.text(mode, MODE_ICON_X, MODE_ICON_Y)
		return

	_draw_bitmap(display, icon, MODE_ICON_WIDTH, MODE_ICON_X, MODE_ICON_Y)


def _measure_text_width(text: str, scale: int = 1) -> int:
	width = 0
	for char in text:
		width += (_DEGREE_ADVANCE if char == "°" else 8) * scale
	return width


def text_scaled(
	display: SH1106_I2C, text: str, x: int, y: int, scale: int = 2, color: int = 1
):
	if scale == 1 and "°" not in text:
		display.text(text, x, y, color)
		return

	# Temporary 8x8 framebuffer for ASCII glyph rasterization
	buf = bytearray(8)
	fb = FrameBuffer(buf, 8, 8, MONO_HLSB)

	for char in text:
		if char == "°":
			_draw_bitmap(
				display,
				_DEGREE_ICON,
				_DEGREE_ICON_WIDTH,
				x,
				y,
				scale=scale,
				color=color,
			)
			x += _DEGREE_ADVANCE * scale
			continue

		if scale == 1:
			display.text(char, x, y, color)
			x += 8
			continue

		fb.fill(0)
		fb.text(char, 0, 0, 1)

		for cx in range(8):
			for cy in range(8):
				if fb.pixel(cx, cy):
					for dx in range(scale):
						for dy in range(scale):
							display.pixel(
								x + cx * scale + dx, y + cy * scale + dy, color
							)

		x += 8 * scale


class Display:
	i2c: SoftI2C
	display: SH1106_I2C | None

	def __init__(self, scl: int, sda: int, i2c: SoftI2C | None = None) -> None:
		if i2c is None:
			self.i2c = SoftI2C(scl=Pin(scl), sda=Pin(sda), freq=FREQUENCY)
		else:
			self.i2c = i2c

		try:
			self.display = SH1106_I2C(WIDTH, HEIGHT, self.i2c)
			logger.info("display", "SH1106 OLED initialized")
		except Exception as e:
			logger.warn("display", f"OLED display unavailable, running headless: {e}")
			self.display = None

	def available(self) -> bool:
		return self.display is not None

	def handle_state_change(
		self, state: State, delta: list | None = None
	) -> None:
		display = self.display
		if display is None:
			return

		if delta is not None and not any(key in delta for key in _DISPLAYED_KEYS):
			return

		temperature = state.get(TEMPERATURE_STATE_KEY)
		target_temperature = state.get(TARGET_TEMPERATURE_STATE_KEY)
		humidity = state.get(HUMIDITY_STATE_KEY)
		mode = state.get(MODE_STATE_KEY)
		sensor_healthy = bool(state.get(SENSOR_HEALTHY_STATE_KEY))
		wlan_connected = bool(state.get(WLAN_CONNECTED_STATE_KEY))
		mqtt_connected = bool(state.get(MQTT_CONNECTED_STATE_KEY))

		try:
			display.fill(0)
			display.text(f"{humidity}%" if sensor_healthy else "--.-%", 87, 55)
			text_scaled(display, f"{target_temperature}°C", 0, 55, scale=1)
			_draw_mode_indicator(display, mode)
			_draw_status_indicator(
				display,
				wlan_connected,
				_WIFI_ICON,
				WIFI_ICON_WIDTH,
				WIFI_ICON_X,
				STATUS_ICON_Y,
			)
			_draw_status_indicator(
				display,
				mqtt_connected,
				_MQTT_ICON,
				MQTT_ICON_WIDTH,
				MQTT_ICON_X,
				STATUS_ICON_Y,
			)
			if sensor_healthy:
				temp_text = f"{temperature}°C"
				temp_x = max(0, (WIDTH - _measure_text_width(temp_text, scale=2)) // 2)
				text_scaled(display, temp_text, temp_x, 23, scale=2)
			else:
				err_text = "ERR!"
				err_x = (WIDTH - _measure_text_width(err_text, scale=2)) // 2
				text_scaled(display, err_text, err_x, 18, scale=2)
				hint_text = "CHECK SENSOR"
				hint_x = (WIDTH - _measure_text_width(hint_text, scale=1)) // 2
				display.text(hint_text, hint_x, 38)
			display.show()
		except Exception as e:
			logger.warn("display", f"OLED display update error: {e}")