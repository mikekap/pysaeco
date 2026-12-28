import threading
from unittest.mock import Mock

import pytest

from pysaeco.avanti import AvantiNoResponseError, MachineStatus, PowerState
from pysaeco.client import SaecoClient
from pysaeco.server import Server


@pytest.mark.parametrize("pin", [None, 9049])
def test_no_response_updates_cached_status(tmp_path, monkeypatch, pin):
    server = Server(str(tmp_path / "db"), None, 1883, "coffee", "homeassistant", None)
    device = SaecoClient("AA:BB", pin=pin)
    device.record_status(MachineStatus(power=PowerState.ON, running=True))
    monkeypatch.setattr(device, "connect", lambda: None)
    monkeypatch.setattr(device, "_client", Mock(is_connected=True))
    monkeypatch.setattr(device, "_call", Mock(side_effect=AvantiNoResponseError(message="silent")))
    monkeypatch.setattr(server, "_device_status_sleep", Mock(side_effect=StopIteration))

    with pytest.raises(StopIteration):
        server._device_thread_inner(device, threading.Event())

    assert device.last_status == MachineStatus(power=PowerState.OFF)
