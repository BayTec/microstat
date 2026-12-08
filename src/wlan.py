import time
import asyncio
import network
from config import ID, WLAN_SSID, WLAN_PASSWORD
from micropython import const
from network import WLAN, STA_IF

CONNECT_TIMEOUT_MS = const(10_000)  # max. 10s pro Verbindungsversuch
POLL_INTERVAL_MS = const(100)  # kurze Pause für den asyncio-Loop
RECONNECT_INTERVAL = const(30)  # Sekunden zwischen Reconnect-Versuchen


class WLANhandler:
    wlan: WLAN
    _connecting: bool

    def __init__(self) -> None:
        self._set_hostname(ID)
        self.wlan = WLAN(STA_IF)
        self.wlan.active(True)
        self._connecting = False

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

    async def run(self) -> None:
        # Direkt nach dem Start einmal asynchron verbinden
        await self.connect()

        while True:
            await asyncio.sleep(RECONNECT_INTERVAL)
            if not self.connected() and not self._connecting:
                print("attempting wlan reconnect...")
                await self.connect()

    async def connect(self) -> None:
        if self.connected() or self._connecting:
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
