import time
import asyncio
import logger
import network
from app_config import load_config
from micropython import const
from network import WLAN, STA_IF

CONNECT_TIMEOUT_MS = const(10_000)  # max. 10s pro Verbindungsversuch
POLL_INTERVAL_MS = const(100)  # kurze Pause für den asyncio-Loop
STATUS_CHECK_INTERVAL = const(1)  # Sekunden zwischen Verbindungsstatus-Checks
MIN_RECONNECT_INTERVAL = const(5)  # Sekunden nach Verbindungsverlust
MAX_RECONNECT_INTERVAL = const(30)  # max. Reconnect-Intervall


class WLANhandler:
    wlan: WLAN
    connection_event: asyncio.Event
    _ssid: str
    _password: str
    _connecting: bool
    _last_connected: bool
    _last_link_info: object
    _link_generation: int

    def __init__(
        self,
        device_id: str | None = None,
        ssid: str | None = None,
        password: str | None = None,
    ) -> None:
        cfg = None
        if device_id is None or ssid is None or password is None:
            cfg = load_config()
        resolved_id = device_id if device_id is not None else cfg["id"]
        self._ssid = ssid if ssid is not None else cfg["wlan_ssid"]
        self._password = password if password is not None else cfg["wlan_password"]

        self._set_hostname(resolved_id)
        self.wlan = WLAN(STA_IF)
        self.wlan.active(True)
        self._disable_power_save()
        self.connection_event = asyncio.Event()
        self._connecting = False
        self._last_connected = False
        self._last_link_info = None
        self._link_generation = 0

    @staticmethod
    def _set_hostname(hostname: str) -> None:
        if not hostname:
            return
        try:
            if hasattr(network, "hostname"):
                network.hostname(hostname)
            else:
                WLAN(STA_IF).config(dhcp_hostname=hostname)
        except Exception as e:
            logger.warn("wlan", f"Could not set WLAN hostname: {e}")

    def _disable_power_save(self) -> None:
        """Disable WiFi modem sleep to prevent missed beacons/packets after roaming."""
        try:
            if hasattr(WLAN, "PM_NONE"):
                self.wlan.config(pm=WLAN.PM_NONE)
        except Exception as e:
            logger.warn("wlan", f"Could not set WLAN power mode: {e}")

    def connected(self) -> bool:
        return self.wlan.isconnected()

    def mac_address(self) -> str:
        try:
            raw = self.wlan.config("mac")
            if isinstance(raw, (bytes, bytearray)):
                return ":".join(f"{b:02x}" for b in raw)
        except Exception:
            pass
        return ""

    def rssi(self) -> int | None:
        if not self.connected():
            return None
        try:
            return int(self.wlan.status("rssi"))
        except Exception:
            return None

    def link_generation(self) -> int:
        """Monotonic counter incremented whenever WiFi connects or changes IP."""
        return self._link_generation

    def _current_addr(self):
        try:
            return self.wlan.ipconfig("addr4")
        except Exception:
            try:
                return self.wlan.ifconfig()[0]
            except Exception:
                return None

    def _current_link_info(self):
        addr = self._current_addr()
        try:
            channel = self.wlan.config("channel")
        except Exception:
            channel = None
        return (addr, channel)

    def _update_connection_state(self) -> None:
        is_connected = self.connected()
        link_info = self._current_link_info() if is_connected else None

        if is_connected and (
            not self._last_connected or link_info != self._last_link_info
        ):
            self._link_generation += 1
            if self._last_connected:
                logger.info(
                    "wlan",
                    f"Link changed (addr={link_info[0]}, ch={link_info[1]})",
                )

        changed = is_connected != self._last_connected
        self._last_connected = is_connected
        self._last_link_info = link_info

        if changed:
            logger.info(
                "wlan", "WLAN connected" if is_connected else "WLAN disconnected"
            )
            self.connection_event.set()

    async def run(self) -> None:
        # Direkt nach dem Start einmal asynchron verbinden
        await self.connect()

        disconnected_seconds = 0
        backoff = MIN_RECONNECT_INTERVAL
        while True:
            await asyncio.sleep(STATUS_CHECK_INTERVAL)
            self._update_connection_state()

            if self.connected() or self._connecting:
                disconnected_seconds = 0
                backoff = MIN_RECONNECT_INTERVAL
                continue

            disconnected_seconds += STATUS_CHECK_INTERVAL
            if disconnected_seconds >= backoff:
                disconnected_seconds = 0
                logger.info("wlan", "Attempting WLAN reconnect...")
                await self.connect()
                if self.connected():
                    backoff = MIN_RECONNECT_INTERVAL
                else:
                    backoff = min(backoff * 2, MAX_RECONNECT_INTERVAL)

    async def connect(self) -> None:
        if self.connected() or self._connecting:
            self._update_connection_state()
            return

        self._connecting = True
        try:
            stat_connecting = getattr(network, "STAT_CONNECTING", None)
            already_connecting = (
                stat_connecting is not None and self.wlan.status() == stat_connecting
            )
            if not already_connecting:
                logger.info("wlan", "Connecting to WLAN...")
                try:
                    self.wlan.disconnect()
                except Exception:
                    pass
                self.wlan.connect(self._ssid, self._password)

            start_ms = time.ticks_ms()
            while not self.connected():
                if time.ticks_diff(time.ticks_ms(), start_ms) >= CONNECT_TIMEOUT_MS:
                    logger.warn("wlan", "Timeout trying to connect to WLAN")
                    try:
                        self.wlan.disconnect()
                    except Exception:
                        pass
                    break
                await asyncio.sleep_ms(POLL_INTERVAL_MS)

            if self.connected():
                logger.info("wlan", f"Connected to WLAN: {self._current_addr()}")
        except Exception as e:
            logger.error("wlan", f"WLAN connect error: {e}")
        finally:
            self._connecting = False
            self._update_connection_state()
