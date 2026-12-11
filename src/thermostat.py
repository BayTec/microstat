import asyncio
from lib.bme280 import BME280
from machine import Pin, I2C
from micropython import const

READ_INTERVAL = const(5)  # seconds
FREQUENCY = const(100000)
WINDOW_SIZE = const(10)  # 10 * 5s = 50s gleitendes Fenster
MAX_CONSECUTIVE_ERRORS = const(12)  # 12 * 5s = 60s until sensor fault fail-safe


class Thermostat:
	sensor_event: asyncio.Event
	temperature: float
	humidity: float
	pressure: float
	sensor_healthy: bool

	_i2c: I2C
	_sensor: BME280 | None
	_temp_samples: list[float]
	_hum_samples: list[float]
	_pres_samples: list[float]
	_consecutive_errors: int

	def __init__(self, scl: int, sda: int, i2c: I2C | None = None) -> None:
		self.sensor_event = asyncio.Event()

		self.temperature = 20.0
		self.humidity = 60.0
		self.pressure = 0.0
		self.sensor_healthy = True

		self._temp_samples = []
		self._hum_samples = []
		self._pres_samples = []
		self._consecutive_errors = 0

		if i2c is None:
			i2c = I2C(0, scl=Pin(scl), sda=Pin(sda), freq=FREQUENCY)
		self._i2c = i2c
		try:
			self._sensor = BME280(i2c=i2c)
		except Exception as e:
			print("BME280 init error:", e)
			self._sensor = None

	def _ensure_sensor(self) -> BME280:
		if self._sensor is None:
			self._sensor = BME280(i2c=self._i2c)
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

				self._consecutive_errors = 0
				self.sensor_healthy = True
				self.sensor_event.set()
			except Exception as e:
				self._consecutive_errors += 1
				self._sensor = None
				print("BME280 read error:", e)
				if self._consecutive_errors >= MAX_CONSECUTIVE_ERRORS and self.sensor_healthy:
					self.sensor_healthy = False
					self.sensor_event.set()

			await asyncio.sleep(READ_INTERVAL)