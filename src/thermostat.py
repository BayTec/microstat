import asyncio
import logger
import time
from lib.bme280 import BME280
from machine import Pin, SoftI2C
from micropython import const

READ_INTERVAL = const(5)  # seconds
FREQUENCY = const(50000)
WINDOW_SIZE = const(10)  # 10 * 5s = 50s gleitendes Fenster
MAX_CONSECUTIVE_ERRORS = const(12)  # 12 * 5s = 60s until sensor fault fail-safe
I2C_RECOVERY_ERROR_THRESHOLD = const(3)  # clock-recover bus after 3 consecutive errors
ERROR_LOG_REPEAT_INTERVAL = const(60)  # log every 60th repeated failure (~5 min)
BME280_PRIMARY_ADDR = const(0x76)
BME280_ALT_ADDR = const(0x77)


class Thermostat:
	sensor_event: asyncio.Event
	temperature: float
	humidity: float
	pressure: float
	sensor_healthy: bool

	_i2c: SoftI2C
	_scl: int
	_sda: int
	_scl_pin: Pin
	_sda_pin: Pin
	_freq: int
	_sensor: BME280 | None
	_address: int
	_temp_samples: list[float]
	_hum_samples: list[float]
	_pres_samples: list[float]
	_consecutive_errors: int

	def __init__(
		self,
		scl: int,
		sda: int,
		i2c: SoftI2C | None = None,
		freq: int = FREQUENCY,
	) -> None:
		self.sensor_event = asyncio.Event()

		self.temperature = 20.0
		self.humidity = 60.0
		self.pressure = 0.0
		self.sensor_healthy = True

		self._scl = scl
		self._sda = sda
		self._scl_pin = Pin(scl)
		self._sda_pin = Pin(sda)
		self._freq = freq
		self._temp_samples = []
		self._hum_samples = []
		self._pres_samples = []
		self._consecutive_errors = 0
		self._address = BME280_PRIMARY_ADDR

		if i2c is None:
			i2c = SoftI2C(scl=self._scl_pin, sda=self._sda_pin, freq=freq)
		self._i2c = i2c
		try:
			self._sensor = self._init_sensor()
		except Exception as e:
			scl_v, sda_v = self._read_bus_pins()
			addrs_hex = [hex(a) for a in self._scan_i2c_addrs()]
			logger.warn(
				"thermostat",
				f"BME280 init error: {e} (scl={scl_v}, sda={sda_v}, scan={addrs_hex})",
			)
			self._sensor = None

	def _read_bus_pins(self) -> tuple[int, int]:
		try:
			return self._scl_pin.value(), self._sda_pin.value()
		except Exception:
			return -1, -1

	def _recover_i2c_bus(self) -> None:
		"""Bit-bang 9 SCL pulses and STOP to release a stuck I2C slave, then re-init."""
		scl_before, sda_before = self._read_bus_pins()
		try:
			if hasattr(self._i2c, "deinit"):
				try:
					self._i2c.deinit()
				except Exception:
					pass

			scl_pin = Pin(self._scl, Pin.OPEN_DRAIN, Pin.PULL_UP, value=1)
			sda_pin = Pin(self._sda, Pin.OPEN_DRAIN, Pin.PULL_UP, value=1)
			time.sleep_us(20)

			for _ in range(9):
				scl_pin.value(0)
				time.sleep_us(20)
				scl_pin.value(1)
				time.sleep_us(20)

			# Issue STOP condition (SDA low->high while SCL high)
			sda_pin.value(0)
			time.sleep_us(20)
			scl_pin.value(1)
			time.sleep_us(20)
			sda_pin.value(1)
			time.sleep_us(20)

			try:
				self._i2c.init(scl=self._scl_pin, sda=self._sda_pin, freq=self._freq)
			except Exception:
				self._i2c = SoftI2C(
					scl=self._scl_pin, sda=self._sda_pin, freq=self._freq
				)
			scl_after, sda_after = self._read_bus_pins()
			logger.warn(
				"thermostat",
				f"I2C bus recovery (before: scl={scl_before}, sda={sda_before}; after: scl={scl_after}, sda={sda_after})",
			)
		except Exception as e:
			logger.warn("thermostat", f"I2C bus recovery error: {e}")

	def _scan_i2c_addrs(self) -> list[int]:
		try:
			return self._i2c.scan()
		except Exception:
			return []

	def _init_sensor(self) -> BME280:
		try:
			sensor = BME280(address=BME280_PRIMARY_ADDR, i2c=self._i2c)
			self._address = BME280_PRIMARY_ADDR
			logger.info("thermostat", f"BME280 ready at {hex(BME280_PRIMARY_ADDR)}")
			return sensor
		except Exception as primary_err:
			try:
				sensor = BME280(address=BME280_ALT_ADDR, i2c=self._i2c)
				self._address = BME280_ALT_ADDR
				logger.info("thermostat", f"BME280 ready at {hex(BME280_ALT_ADDR)}")
				return sensor
			except Exception:
				raise primary_err

	def _ensure_sensor(self) -> BME280:
		if self._sensor is None:
			self._sensor = self._init_sensor()
		return self._sensor

	@staticmethod
	def _push_and_avg(samples: list[float], value: float, window_size: int) -> float:
		samples.append(value)
		if len(samples) > window_size:
			samples.pop(0)
		return sum(samples) / len(samples)

	async def run(self) -> None:
		while True:
			try:
				sensor = self._ensure_sensor()
				raw_temp, raw_pres, raw_hum = sensor.read_compensated_data()
				raw_pres_hpa = raw_pres / 100

				avg_temp = self._push_and_avg(self._temp_samples, raw_temp, WINDOW_SIZE)
				avg_hum = self._push_and_avg(self._hum_samples, raw_hum, WINDOW_SIZE)
				avg_pres = self._push_and_avg(self._pres_samples, raw_pres_hpa, WINDOW_SIZE)

				self.temperature = round(avg_temp, 1)
				self.humidity = round(avg_hum, 1)
				self.pressure = round(avg_pres, 1)

				was_unhealthy = not self.sensor_healthy
				self._consecutive_errors = 0
				self.sensor_healthy = True
				if was_unhealthy:
					logger.info(
						"thermostat",
						f"BME280 recovered (temp={self.temperature}C)",
					)
				self.sensor_event.set()
			except Exception as e:
				self._consecutive_errors += 1
				self._sensor = None
				if (
					self._consecutive_errors == 1
					or self._consecutive_errors == MAX_CONSECUTIVE_ERRORS
					or self._consecutive_errors % ERROR_LOG_REPEAT_INTERVAL == 0
				):
					scl_v, sda_v = self._read_bus_pins()
					addrs_hex = [hex(a) for a in self._scan_i2c_addrs()]
					logger.warn(
						"thermostat",
						f"BME280 read error #{self._consecutive_errors}: {e} (scl={scl_v}, sda={sda_v}, scan={addrs_hex})",
					)
				if (
					self._consecutive_errors == I2C_RECOVERY_ERROR_THRESHOLD
					or self._consecutive_errors % MAX_CONSECUTIVE_ERRORS == 0
				):
					self._recover_i2c_bus()
				if (
					self._consecutive_errors >= MAX_CONSECUTIVE_ERRORS
					and self.sensor_healthy
				):
					self.sensor_healthy = False
					logger.error(
						"thermostat",
						"BME280 marked unhealthy after 60s of failures; forcing relay OFF",
					)
					self.sensor_event.set()

			await asyncio.sleep(READ_INTERVAL)