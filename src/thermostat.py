import asyncio
from lib.bme280 import BME280
from machine import Pin, I2C
from micropython import const

READ_INTERVAL = const(5)  # seconds
FREQUENCY = const(100000)
WINDOW_SIZE = const(10)  # 10 * 5s = 50s gleitendes Fenster


class Thermostat:
	sensor_event: asyncio.Event
	temperature: float
	humidity: float
	pressure: float

	_sensor: BME280
	_temp_samples: list[float]
	_hum_samples: list[float]
	_pres_samples: list[float]

	def __init__(self, scl: int, sda: int, i2c: I2C | None = None) -> None:
		self.sensor_event = asyncio.Event()

		self.temperature = 20.0
		self.humidity = 60.0
		self.pressure = 0.0

		self._temp_samples = []
		self._hum_samples = []
		self._pres_samples = []

		if i2c is None:
			i2c = I2C(0, scl=Pin(scl), sda=Pin(sda), freq=FREQUENCY)
		self._sensor = BME280(i2c=i2c)

	@staticmethod
	def _push_and_avg(samples: list[float], value: float, window_size: int) -> float:
		samples.append(value)
		if len(samples) > window_size:
			samples.pop(0)
		return sum(samples) / len(samples)

	async def run(self) -> None:
		while True:
			raw_temp, raw_pres, raw_hum = self._sensor.read_compensated_data()
			raw_pres_hpa = raw_pres / 100

			avg_temp = self._push_and_avg(self._temp_samples, raw_temp, WINDOW_SIZE)
			avg_hum = self._push_and_avg(self._hum_samples, raw_hum, WINDOW_SIZE)
			avg_pres = self._push_and_avg(self._pres_samples, raw_pres_hpa, WINDOW_SIZE)

			self.temperature = round(avg_temp, 1)
			self.humidity = round(avg_hum, 1)
			self.pressure = round(avg_pres, 1)

			self.sensor_event.set()

			await asyncio.sleep(READ_INTERVAL)