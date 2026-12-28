from __future__ import annotations

import datetime
import logging
import sys
import threading
from collections.abc import Callable
from typing import Any

import anyio
from anyio.from_thread import BlockingPortal, start_blocking_portal
from bleak import BleakClient, BleakScanner
from bleak.backends.device import BLEDevice

from pysaeco.avanti import (
    COMMAND_CHAR_UUID,
    RESPONSE_CHAR_UUID,
    SERVICE_UUID,
    WAKEUP_CHAR_UUID,
    WAKEUP_VALUE,
    AvantiFrame,
    AvantiPinError,
    AvantiRecipe,
    AvantiResponse,
    MachineStatus,
    ResponseAssembler,
    brew_packet,
    parse_response_frame,
    raise_for_response_errors,
    read_status_packet,
    require_response,
    show_pin_packet,
    standby_packet,
    stop_brewing_packet,
)

logger = logging.getLogger(__name__)

def scan(timeout: float = 5.0, name_prefix: str | None = None) -> list[SaecoClient]:
    return anyio.run(_scan, timeout, name_prefix)


async def _bluez_connected_devices(service_uuid: str) -> list[BLEDevice]:
    """Find machines that a normal BLE scan can miss after a server restart.

    BlueZ can keep the link open after pysaeco exits unexpectedly. A connected
    machine may stop advertising, so even a longer scan won't find it. Check
    BlueZ's connected devices for the same service UUID we scan for.
    """
    if sys.platform != "linux":
        return []
    try:
        from bleak.backends.bluezdbus.defs import DEVICE_INTERFACE
        from bleak.backends.bluezdbus.manager import get_global_bluez_manager

        manager = await get_global_bluez_manager()
        # Bleak has no public API for this list. If its private cache changes,
        # fall back to the regular scan results.
        return _connected_devices(manager._properties.copy(), DEVICE_INTERFACE, service_uuid)
    except Exception:
        logger.debug("Unable to query BlueZ connected devices", exc_info=True)
        return []


def _connected_devices(properties: dict, interface: str, service_uuid: str) -> list[BLEDevice]:
    target_uuid = service_uuid.lower()
    connected: list[BLEDevice] = []
    for path, interfaces in properties.items():
        props = interfaces.get(interface)
        if not props or not props.get("Connected"):
            continue
        uuids = [u.lower() for u in props.get("UUIDs", ())]
        if target_uuid not in uuids:
            continue
        address = props.get("Address")
        if not address:
            continue
        alias = props.get("Alias")
        name = None if alias == address.replace(":", "-") else (alias or props.get("Name"))
        # Preserve the BlueZ object path so Bleak can use the existing link.
        # Passing just the address would trigger another scan for the silent device.
        connected.append(BLEDevice(address, name, {"path": path, "props": props.copy()}))
    return connected


async def _scan(timeout: float, name_prefix: str | None) -> list[SaecoClient]:
    devices = await BleakScanner.discover(timeout=timeout, service_uuids=[SERVICE_UUID])
    by_address = {device.address: device for device in devices}
    for device in await _bluez_connected_devices(SERVICE_UUID):
        by_address.setdefault(device.address, device)
    return [
        SaecoClient(device)
        for device in by_address.values()
        if name_prefix is None or (device.name or "").startswith(name_prefix)
    ]


class SaecoClient:
    def __init__(
        self,
        address_or_device: str | BLEDevice,
        *,
        name: str | None = None,
        pin: int | None = None,
        timeout: float = 15.0,
        settle_delay: float = 0.25,
        wait_after_write: float = 1.0,
    ) -> None:
        self._address_or_device = address_or_device
        self._name = name
        self._client: BleakClient | None = None
        self._portal_cm: object | None = None
        self._portal: BlockingPortal | None = None
        self._timeout = timeout
        self._settle_delay = settle_delay
        self._wait_after_write = wait_after_write
        self.on_disconnect: Callable[[], None] | None = None
        self._lock = threading.RLock()

        self._pin = pin

        self._last_status = None
        self._last_status_timestamp = None

    @property
    def last_status(self) -> MachineStatus | None:
        return self._last_status
    
    @property
    def last_status_timestamp(self) -> datetime.datetime:
        return self._last_status_timestamp

    @property
    def pin(self) -> str:
        with self._lock:
            return self._pin

    @property
    def address(self) -> str:
        if isinstance(self._address_or_device, str):
            return self._address_or_device
        return self._address_or_device.address

    @property
    def name(self) -> str | None:
        if self._name is not None:
            return self._name
        if isinstance(self._address_or_device, str):
            return None
        return self._address_or_device.name

    @property
    def is_connected(self) -> bool:
        with self._lock:
            client = self._client
            return client is not None and client.is_connected

    def connect(self) -> None:
        with self._lock:
            self._connect_locked()

    def disconnect(self) -> None:
        with self._lock:
            if self._portal is None:
                return
            try:
                self._portal.call(self._disconnect)
            finally:
                portal_cm = self._portal_cm
                self._portal = None
                self._portal_cm = None
                if portal_cm is not None:
                    portal_cm.__exit__(None, None, None)

    def __enter__(self) -> SaecoClient:
        self.connect()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        del exc_type, exc, traceback
        self.disconnect()

    def read_status(self) -> MachineStatus:
        frames = self._call(self._read_status_frames, self._require_pin())
        return self.record_status(MachineStatus.from_avanti_frames(frames))

    def record_status(self, status: MachineStatus) -> MachineStatus:
        self._last_status = status
        self._last_status_timestamp = datetime.datetime.now(datetime.UTC)
        return self._last_status

    def wakeup(self) -> list[AvantiFrame]:
        return self._call(self._wakeup)

    def show_pin(self) -> list[AvantiFrame]:
        return self._call(self._show_pin)

    def pair(self, pin: int | None = None) -> list[AvantiFrame]:
        with self._lock:
            previous_pin = self._pin
            if pin is not None:
                self._pin = pin
            try:
                return self.read_status()
            except Exception:
                if pin is not None:
                    self._pin = previous_pin
                raise

    def standby(self) -> list[AvantiFrame]:
        return self._call(self._standby, self._require_pin())

    def stop_brewing(self) -> list[AvantiFrame]:
        return self._call(self._stop_brewing, self._require_pin())

    def brew(self, recipe: AvantiRecipe) -> list[AvantiFrame]:
        return self._call(self._brew, recipe, self._require_pin())

    def _call(self, func: Any, *args: object) -> Any:
        with self._lock:
            if self._portal is None:
                self._connect_locked()
            if self._portal is None:
                raise RuntimeError("BLE client is not connected")
            return self._portal.call(func, *args)

    def _connect_locked(self) -> None:
        if self._portal is not None:
            return
        portal_cm = start_blocking_portal()
        portal = portal_cm.__enter__()
        try:
            self._portal_cm = portal_cm
            self._portal = portal
            portal.call(self._connect)
        except BaseException:
            self._client = None
            self._portal = None
            self._portal_cm = None
            portal_cm.__exit__(None, None, None)
            raise

    def _on_disconnect(self, client: Any) -> None:
        if self._client is not client:
            return

        logger.warning(f"Client {self.address} disconnected!")
        self._client = None
        callback = self.on_disconnect
        if callback is not None:
            callback()

    async def _connect(self) -> None:
        client = self._client
        if client is None:
            client = BleakClient(
                self._address_or_device,
                timeout=self._timeout,
                disconnected_callback=self._on_disconnect,
                services=[SERVICE_UUID],
            )
        await client.connect()
        if not client.is_connected:
            raise RuntimeError("BLE client disconnected during connect")
        self._client = client
        logger.info(f"Client {self.address} connected!")

    async def _disconnect(self) -> None:
        client = self._client
        self._client = None
        if client is not None and client.is_connected:
            await client.disconnect()

    async def _wakeup(self) -> list[AvantiFrame]:
        return await self._write_and_collect(WAKEUP_CHAR_UUID, WAKEUP_VALUE)

    async def _show_pin(self) -> list[AvantiFrame]:
        return await self._write_command(show_pin_packet(), AvantiResponse.SHOW_PIN)

    async def _read_status_frames(self, handle: int) -> list[AvantiFrame]:
        return await self._write_command(
            read_status_packet(handle=handle),
            AvantiResponse.READ_STATUS,
        )

    async def _standby(self, handle: int) -> list[AvantiFrame]:
        return await self._write_command(
            standby_packet(handle=handle),
            AvantiResponse.ENTER_STANDBY,
        )

    async def _stop_brewing(self, handle: int) -> list[AvantiFrame]:
        return await self._write_command(
            stop_brewing_packet(handle=handle),
            AvantiResponse.STOP_BREWING,
        )

    async def _brew(self, recipe: AvantiRecipe, handle: int) -> list[AvantiFrame]:
        return await self._write_command(
            brew_packet(recipe, handle=handle),
            AvantiResponse.BREW_PRODUCT,
        )

    async def _write_command(
        self,
        packet: bytes,
        expected_response: AvantiResponse,
    ) -> list[AvantiFrame]:
        frames = await self._write_and_collect(COMMAND_CHAR_UUID, packet)
        require_response(frames, expected_response)
        return frames

    async def _write_and_collect(self, characteristic: str, packet: bytes) -> list[AvantiFrame]:
        client = self._active_client()
        raw_frames: list[bytes] = []
        assembler = ResponseAssembler()

        def on_response(sender: Any, data: bytearray) -> None:
            del sender
            raw_frames.extend(assembler.feed(bytes(data)))

        await client.start_notify(RESPONSE_CHAR_UUID, on_response)

        try:
            if self._settle_delay > 0:
                await anyio.sleep(self._settle_delay)
            await client.write_gatt_char(characteristic, packet, response=True)
            if self._wait_after_write > 0:
                await anyio.sleep(self._wait_after_write)
        finally:
            if self._client is client and client.is_connected:
                await client.stop_notify(RESPONSE_CHAR_UUID)

        frames = [frame for raw in raw_frames if (frame := parse_response_frame(raw)) is not None]
        try:
            raise_for_response_errors(frames)
        except AvantiPinError:
            self._pin = None
            raise
        return frames

    def _active_client(self) -> BleakClient:
        if self._client is None:
            raise RuntimeError("BLE client is not connected")
        return self._client

    def _require_pin(self) -> int:
        if self.pin is None:
            raise AvantiPinError(message="PIN is required for this command")
        if not 0 <= self.pin <= 0xFFFF:
            raise ValueError("PIN must fit in 16 bits")
        return self.pin
