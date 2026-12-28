import threading
from types import SimpleNamespace

from pysaeco.avanti import MachineStatus, PowerState
from pysaeco.server import Server


def test_scan_finishing_during_shutdown_does_not_start_worker(tmp_path, monkeypatch):
    server = Server(str(tmp_path / "db"), None, 1883, "coffee", "homeassistant", None)

    def scan():
        server._stop_event.set()
        return [SimpleNamespace(address="AA:BB")]

    monkeypatch.setattr("pysaeco.server.scan", scan)
    monkeypatch.setattr(server, "_device_thread", lambda *args: None)
    server._discovery_worker()
    assert not server._devices


def test_server_stop_wakes_and_disconnects_active_device_threads(tmp_path) -> None:
    server = Server(
        database_path=str(tmp_path / "pysaeco.sqlite3"),
        mqtt_host=None,
        mqtt_port=1883,
        topic_prefix="coffee",
        discovery_prefix="homeassistant",
        autodiscovery_recipes=None,
    )

    class ConnectedDevice:
        address = "00:07:80:C9:43:40"
        name = "SAECO 000780C94340"
        pin = 9049
        last_status = MachineStatus(power=PowerState.ON, running=False)

        def __init__(self) -> None:
            self.is_connected = True
            self.disconnected = False
            self.polled = threading.Event()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb) -> None:
            del exc_type, exc, tb
            self.disconnected = True

        def read_status(self) -> MachineStatus:
            self.polled.set()
            return self.last_status

    device = ConnectedDevice()
    event = threading.Event()
    thread = threading.Thread(target=server._device_thread, args=(device, event), daemon=True)
    server._devices[device.address] = (thread, event, device)
    thread.start()

    assert device.polled.wait(timeout=2.0)
    server.stop()

    assert not thread.is_alive()
    assert device.disconnected is True
    assert device.address not in server._devices
