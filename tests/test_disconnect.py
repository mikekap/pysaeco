import threading

from pysaeco.avanti import AvantiFrame, AvantiPinError, MachineStatus
from pysaeco.server import Server


def test_unpaired_device_thread_exits_and_deregisters_on_ble_disconnect(tmp_path) -> None:
    server = Server(
        database_path=str(tmp_path / "pysaeco.sqlite3"),
        mqtt_host=None,
        mqtt_port=1883,
        topic_prefix="coffee",
        discovery_prefix="homeassistant",
        autodiscovery_recipes=None,
    )

    class UnpairedDisconnectingDevice:
        address = "00:07:80:C9:43:40"
        name = "SAECO 000780C94340"
        pin = None
        last_status = None

        def __init__(self) -> None:
            self.is_connected = True
            self.shown = threading.Event()
            self.show_pin_calls = 0

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb) -> None:
            del exc_type, exc, tb

        def read_status(self) -> MachineStatus:
            raise AvantiPinError(message="PIN is required for this command")

        def show_pin(self) -> list[AvantiFrame]:
            self.show_pin_calls += 1
            self.shown.set()
            return []

        def simulate_ble_disconnect(self) -> None:
            self.is_connected = False
            self.on_disconnect()

    device = UnpairedDisconnectingDevice()
    event = threading.Event()
    thread = threading.Thread(target=server._device_thread, args=(device, event), daemon=True)
    server._devices[device.address] = (thread, event, device)
    thread.start()

    assert device.shown.wait(timeout=2.0)
    assert device.show_pin_calls == 1
    device.simulate_ble_disconnect()
    thread.join(timeout=2.0)

    assert not thread.is_alive()
    assert device.address not in server._devices
