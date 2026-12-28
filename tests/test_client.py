import anyio

from pysaeco.avanti import (
    COMMAND_CHAR_UUID,
    SERVICE_UUID,
    AvantiNoResponseError,
    AvantiPinError,
    AvantiResponse,
    Espresso,
    crc16_ccitt,
)
from pysaeco.client import SaecoClient, scan


class FakeDevice:
    def __init__(self, address: str, name: str | None) -> None:
        self.address = address
        self.name = name


def response_packet(response: AvantiResponse, payload: bytes = b"") -> bytes:
    body = bytes([response]) + payload
    crc = crc16_ccitt(body)
    return (
        bytes([0xFE, 0xFF, 0x0F, 0x00, len(body)])
        + body
        + bytes([(crc >> 8) & 0xFF, crc & 0xFF])
    )


def test_pin_is_stored_from_constructor() -> None:
    client = SaecoClient("AA:BB:CC:DD:EE:FF", pin=1234)

    assert client.pin == 1234
    assert client.address == "AA:BB:CC:DD:EE:FF"
    assert client.name is None


def test_pair_stores_pin_before_reading_status(monkeypatch) -> None:
    client = SaecoClient("AA:BB:CC:DD:EE:FF")
    seen = {}

    def fake_read_status() -> list[object]:
        seen["pin"] = client.pin
        return []

    monkeypatch.setattr(client, "read_status", fake_read_status)

    assert client.pair(4321) == []
    assert seen["pin"] == 4321
    assert client.pin == 4321


def test_pair_restores_previous_pin_when_status_check_fails(monkeypatch) -> None:
    client = SaecoClient("AA:BB:CC:DD:EE:FF", pin=1234)

    def fake_read_status() -> list[object]:
        raise RuntimeError("bad pin")

    monkeypatch.setattr(client, "read_status", fake_read_status)

    try:
        client.pair(4321)
    except RuntimeError as exc:
        assert str(exc) == "bad pin"
    else:
        raise AssertionError("expected status check failure")

    assert client.pin == 1234


def test_pair_can_use_constructor_pin(monkeypatch) -> None:
    client = SaecoClient("AA:BB:CC:DD:EE:FF", pin=1234)
    seen = {}

    def fake_read_status() -> list[object]:
        seen["pin"] = client.pin
        return []

    monkeypatch.setattr(client, "read_status", fake_read_status)

    assert client.pair() == []
    assert seen["pin"] == 1234


def test_pin_required_for_typed_commands() -> None:
    client = SaecoClient("AA:BB:CC:DD:EE:FF")

    for call in [
        client.read_status,
        client.standby,
        client.stop_brewing,
        lambda: client.brew(Espresso()),
    ]:
        try:
            call()
        except AvantiPinError:
            pass
        else:
            raise AssertionError("expected PIN validation")


def test_wakeup_and_show_pin_do_not_require_pin(monkeypatch) -> None:
    client = SaecoClient("AA:BB:CC:DD:EE:FF")
    calls = []

    def fake_call(func: object, *args: object) -> list[object]:
        calls.append((func, args))
        return []

    monkeypatch.setattr(client, "_call", fake_call)

    assert client.wakeup() == []
    assert client.show_pin() == []
    assert len(calls) == 2


def test_write_and_collect_raises_machine_error_response() -> None:
    class FakeBleakClient:
        def __init__(self) -> None:
            self.on_response = None
            self.stopped = False

        async def start_notify(self, characteristic: str, callback: object) -> None:
            del characteristic
            self.on_response = callback

        async def write_gatt_char(
            self,
            characteristic: str,
            packet: bytes,
            response: bool,
        ) -> None:
            del characteristic, packet, response
            self.on_response(None, bytearray(response_packet(AvantiResponse.PIN_ERROR)))

        async def stop_notify(self, characteristic: str) -> None:
            del characteristic
            self.stopped = True

    fake_client = FakeBleakClient()
    client = SaecoClient("AA:BB:CC:DD:EE:FF", settle_delay=0, wait_after_write=0)
    client._client = fake_client

    try:
        anyio.run(client._write_and_collect, COMMAND_CHAR_UUID, b"")
    except AvantiPinError:
        pass
    else:
        raise AssertionError("expected PIN error response")

    assert fake_client.stopped is True


def test_read_status_requires_machine_response_frame() -> None:
    class SilentBleakClient:
        def __init__(self) -> None:
            self.stopped = False

        async def start_notify(self, characteristic: str, callback: object) -> None:
            del characteristic, callback

        async def write_gatt_char(
            self,
            characteristic: str,
            packet: bytes,
            response: bool,
        ) -> None:
            del characteristic, packet, response

        async def stop_notify(self, characteristic: str) -> None:
            del characteristic
            self.stopped = True

    fake_client = SilentBleakClient()
    client = SaecoClient("AA:BB:CC:DD:EE:FF", settle_delay=0, wait_after_write=0)
    client._client = fake_client

    try:
        anyio.run(client._read_status_frames, 1234)
    except AvantiNoResponseError as exc:
        assert "read_status" in str(exc)
    else:
        raise AssertionError("expected no-response validation")

    assert fake_client.stopped is True


def test_scan_filters_by_avanti_service_uuid(monkeypatch) -> None:
    seen = {}

    async def fake_discover(*, timeout: float, service_uuids: list[str]) -> list[object]:
        seen["timeout"] = timeout
        seen["service_uuids"] = service_uuids
        return []

    monkeypatch.setattr("pysaeco.client.BleakScanner.discover", fake_discover)

    assert scan(timeout=1.5) == []
    assert seen == {"timeout": 1.5, "service_uuids": [SERVICE_UUID]}


def test_scan_returns_disconnected_clients_and_applies_name_filter(monkeypatch) -> None:
    async def fake_discover(*, timeout: float, service_uuids: list[str]) -> list[FakeDevice]:
        del timeout, service_uuids
        return [
            FakeDevice("AA:BB:CC:DD:EE:01", "Saeco Avanti"),
            FakeDevice("AA:BB:CC:DD:EE:02", "Other"),
            FakeDevice("AA:BB:CC:DD:EE:03", None),
        ]

    monkeypatch.setattr("pysaeco.client.BleakScanner.discover", fake_discover)

    clients = scan(name_prefix="Saeco")

    assert len(clients) == 1
    assert isinstance(clients[0], SaecoClient)
    assert clients[0].address == "AA:BB:CC:DD:EE:01"
    assert clients[0].name == "Saeco Avanti"
    assert clients[0]._address_or_device == "AA:BB:CC:DD:EE:01"


def test_connect_failure_cleans_up_blocking_portal(monkeypatch) -> None:
    exited = []

    class FakePortal:
        def call(self, func: object, *args: object) -> object:
            del func, args
            raise TimeoutError("connect timed out")

    class FakePortalCM:
        def __enter__(self) -> FakePortal:
            return FakePortal()

        def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
            exited.append((exc_type, exc, tb))

    monkeypatch.setattr("pysaeco.client.start_blocking_portal", lambda: FakePortalCM())
    client = SaecoClient("AA:BB:CC:DD:EE:FF")

    try:
        client.connect()
    except TimeoutError:
        pass
    else:
        raise AssertionError("expected connect timeout")

    assert client._portal is None
    assert client._portal_cm is None
    assert client.is_connected is False
    assert len(exited) == 1


def test_on_disconnect_clears_client_and_invokes_callback() -> None:
    events = []
    client = SaecoClient(
        "AA:BB:CC:DD:EE:FF",
        disconnected_callback=lambda: events.append("disconnected"),
    )
    fake_bleak = object()
    client._client = fake_bleak

    assert client.is_connected is True
    client._on_disconnect(fake_bleak)
    assert client.is_connected is False
    assert events == ["disconnected"]


def test_transient_disconnect_callback_during_connect_does_not_clear_client(monkeypatch) -> None:
    events = []

    class RetryingBleakClient:
        def __init__(self, address_or_device, *, timeout, disconnected_callback, services) -> None:
            del address_or_device, timeout, services
            self._disconnected_callback = disconnected_callback
            self.is_connected = False

        async def connect(self) -> None:
            # BlueZ backend can fire disconnected_callback during an internal connect retry
            self._disconnected_callback(self)
            self.is_connected = True

        async def disconnect(self) -> None:
            self.is_connected = False

    monkeypatch.setattr("pysaeco.client.BleakClient", RetryingBleakClient)
    client = SaecoClient(
        "AA:BB:CC:DD:EE:FF",
        disconnected_callback=lambda: events.append("disconnected"),
    )

    with client:
        assert client.is_connected is True
        assert events == []


def test_scan_includes_already_connected_bluez_devices(monkeypatch) -> None:
    from bleak.backends.device import BLEDevice

    bluez_dev = BLEDevice(
        "00:07:80:C9:43:40",
        "SAECO 000780C94340",
        {"path": "/org/bluez/hci0/dev_00_07_80_C9_43_40", "props": {}},
    )

    async def fake_discover(*, timeout: float, service_uuids: list[str]) -> list[BLEDevice]:
        del timeout, service_uuids
        return []

    async def fake_bluez_connected(service_uuid: str) -> list[BLEDevice]:
        assert service_uuid == SERVICE_UUID
        return [bluez_dev]

    monkeypatch.setattr("pysaeco.client.BleakScanner.discover", fake_discover)
    monkeypatch.setattr("pysaeco.client._bluez_connected_devices", fake_bluez_connected)

    clients = scan(timeout=1.0)

    assert len(clients) == 1
    assert clients[0].address == "00:07:80:C9:43:40"
    assert clients[0].name == "SAECO 000780C94340"
    assert clients[0]._address_or_device is bluez_dev



