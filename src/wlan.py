import time
import asyncio
import network
from config import ID, WLAN_SSID, WLAN_PASSWORD
from micropython import const
from network import WLAN, STA_IF

CONNECT_TIMEOUT_MS = const(10_000)  # max. 10s pro Verbindungsversuch
POLL_INTERVAL_MS = const(100)  # kurze Pause für den asyncio-Loop
STATUS_CHECK_INTERVAL = const(1)  # Sekunden zwischen Verbindungsstatus-Checks
RECONNECT_INTERVAL = const(30)  # Sekunden zwischen Reconnect-Versuchen


class WLANhandler:
    wlan: WLAN
    connection_event: asyncio.Event
    _connecting: bool
    _last_connected: bool

    def __init__(self) -> None:
        self._set_hostname(ID)
        self.wlan = WLAN(STA_IF)
        self.wlan.active(True)
        self.connection_event = asyncio.Event()
        self._connecting = False
        self._last_connected = False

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
            print("Could not set WLAN hostname:", e)

    def connected(self) -> bool:
        return self.wlan.isconnected()

    def _update_connection_state(self) -> None:
        is_connected = self.connected()
        if is_connected != self._last_connected:
            self._last_connected = is_connected
            self.connection_event.set()

    async def run(self) -> None:
        # Direkt nach dem Start einmal asynchron verbinden
        await self.connect()

        disconnected_seconds = 0
        while True:
            await asyncio.sleep(STATUS_CHECK_INTERVAL)
            self._update_connection_state()

            if self.connected() or self._connecting:
                disconnected_seconds = 0
                continue

            disconnected_seconds += STATUS_CHECK_INTERVAL
            if disconnected_seconds >= RECONNECT_INTERVAL:
                disconnected_seconds = 0
                print("attempting wlan reconnect...")
                await self.connect()

    async def connect(self) -> None:
        if self.connected() or self._connecting:
            self._update_connection_state()
            return

        self._connecting = True
        try:
            print("connecting to wlan...")
            self.wlan.connect(WLAN_SSID, WLAN_PASSWORD)
            start_ms = time.ticks_ms()

            while not self.connected():
                if time.ticks_diff(time.ticks_ms(), start_ms) >= CONNECT_TIMEOUT_MS:
                    print("timeout trying to connect to wlan.")
                    break
                await asyncio.sleep_ms(POLL_INTERVAL_MS)

            if self.connected():
                print("connected to wlan with:", self.wlan.ipconfig("addr4"))
        finally:
            self._connecting = False
            self._update_connection_state()
