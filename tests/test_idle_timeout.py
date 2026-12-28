import threading
from unittest.mock import Mock

import pytest

from pysaeco import cli
from pysaeco.avanti import (
    AvantiCommandError,
    AvantiNoResponseError,
    BrewState,
    MachineStatus,
    PowerState,
)
from pysaeco.server import Server


class ScriptedDevice:
    address = "00:07:80:C9:43:40"
    name = "SAECO 000780C94340"

    def __init__(self, statuses: list[MachineStatus | Exception], *, pin: int | None = 9049):
        self._statuses = list(statuses)
        self.pin = pin
        self.is_connected = True
        self.on_disconnect = None
        self.last_status: MachineStatus | None = None
        self.standby_calls = 0
        self.standby_error: Exception | None = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        del exc_type, exc, tb

    def record_status(self, status: MachineStatus) -> MachineStatus:
        self.last_status = status
        return status

    def read_status(self) -> MachineStatus:
        if not self._statuses:
            raise StopIteration
        item = self._statuses.pop(0)
        if isinstance(item, Exception):
            raise item
        return self.record_status(item)

    def wakeup(self) -> None:
        pass

    def standby(self) -> None:
        self.standby_calls += 1
        if self.standby_error is not None:
            raise self.standby_error


def _idle_on() -> MachineStatus:
    return MachineStatus(power=PowerState.ON, running=False, brew=BrewState.IDLE)


def _brewing() -> MachineStatus:
    return MachineStatus(power=PowerState.ON, running=True, brew=BrewState.BREWING)


def _run_polls(server: Server, device: ScriptedDevice, times: list[float], monkeypatch) -> None:
    clock = iter(times)
    monkeypatch.setattr("pysaeco.server.time.monotonic", lambda: next(clock))
    monkeypatch.setattr(server, "_device_status_sleep", lambda d, ev: None)
    with pytest.raises(StopIteration):
        server._device_thread_inner(device, threading.Event())


def test_idle_timeout_sends_standby_after_configured_duration(tmp_path, monkeypatch) -> None:
    server = Server(
        str(tmp_path / "db"),
        None,
        1883,
        "coffee",
        "homeassistant",
        None,
        idle_timeout=600,
    )
    device = ScriptedDevice([_idle_on(), _idle_on(), _idle_on()])

    _run_polls(server, device, [100.0, 699.0, 700.0], monkeypatch)

    assert device.standby_calls == 1


def test_idle_timeout_resets_when_machine_brews(tmp_path, monkeypatch) -> None:
    server = Server(
        str(tmp_path / "db"),
        None,
        1883,
        "coffee",
        "homeassistant",
        None,
        idle_timeout=600,
    )
    device = ScriptedDevice([_idle_on(), _idle_on(), _brewing(), _idle_on(), _idle_on()])

    # First idle starts at 100, still idle at 650 (<700), brews, resumes idle at 700,
    # still below 1300 at 1250 -> no standby yet.
    _run_polls(server, device, [100.0, 650.0, 700.0, 1250.0], monkeypatch)

    assert device.standby_calls == 0


def test_idle_timeout_resets_after_power_off(tmp_path, monkeypatch) -> None:
    server = Server(
        str(tmp_path / "db"),
        None,
        1883,
        "coffee",
        "homeassistant",
        None,
        idle_timeout=600,
    )
    device = ScriptedDevice(
        [
            _idle_on(),
            AvantiNoResponseError(message="silent"),
            _idle_on(),
            _idle_on(),
        ]
    )

    _run_polls(server, device, [100.0, 900.0, 1499.0], monkeypatch)

    assert device.standby_calls == 0


def test_idle_timeout_resets_on_user_command(tmp_path, monkeypatch) -> None:
    server = Server(
        str(tmp_path / "db"),
        None,
        1883,
        "coffee",
        "homeassistant",
        None,
        idle_timeout=600,
    )
    device = ScriptedDevice([])
    device.record_status(_idle_on())

    times = iter([100.0, 500.0, 1099.0, 1100.0])
    monkeypatch.setattr("pysaeco.server.time.monotonic", lambda: next(times))

    server._check_idle_standby(device)
    server._handle_command(device, {"action": "wakeup"})
    server._check_idle_standby(device)
    server._check_idle_standby(device)
    assert device.standby_calls == 0

    server._check_idle_standby(device)
    assert device.standby_calls == 1


@pytest.mark.parametrize("idle_timeout", [None, 0, 0.0])
def test_idle_timeout_disabled_never_sends_standby(
    tmp_path, monkeypatch, idle_timeout
) -> None:
    server = Server(
        str(tmp_path / "db"),
        None,
        1883,
        "coffee",
        "homeassistant",
        None,
        idle_timeout=idle_timeout,
    )
    device = ScriptedDevice([_idle_on(), _idle_on()])

    _run_polls(server, device, [0.0, 99999.0], monkeypatch)

    assert device.standby_calls == 0


def test_negative_idle_timeout_rejected(tmp_path) -> None:
    with pytest.raises(ValueError, match="non-negative"):
        Server(
            str(tmp_path / "db"),
            None,
            1883,
            "coffee",
            "homeassistant",
            None,
            idle_timeout=-1,
        )


def test_idle_timeout_does_not_spam_standby_or_crash_on_protocol_error(
    tmp_path, monkeypatch
) -> None:
    server = Server(
        str(tmp_path / "db"),
        None,
        1883,
        "coffee",
        "homeassistant",
        None,
        idle_timeout=600,
    )
    device = ScriptedDevice([_idle_on(), _idle_on(), _idle_on()])
    device.standby_error = AvantiCommandError(message="busy")

    # Poll 1 @ 0 sets idle_since=0; Poll 2 @ 600 sends standby (errors, timer cleared);
    # Poll 3 @ 610 restarts timer at 610 instead of immediately spamming standby again.
    _run_polls(server, device, [0.0, 600.0, 610.0], monkeypatch)

    assert device.standby_calls == 1


def test_cli_idle_timeout_option(monkeypatch) -> None:
    captured = {}

    class DummyServer:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def serve_forever(self) -> None:
            pass

    monkeypatch.setattr(cli, "Server", DummyServer)
    monkeypatch.setattr(cli.signal, "signal", Mock())

    cli.main(["--no-mqtt", "--no-http"])
    assert captured["idle_timeout"] == 1800.0

    cli.main(["--no-mqtt", "--no-http", "--idle-timeout", "900"])
    assert captured["idle_timeout"] == 900.0

    cli.main(["--no-mqtt", "--no-http", "--idle-timeout", "0"])
    assert captured["idle_timeout"] is None

    with pytest.raises(SystemExit):
        cli.main(["--no-mqtt", "--no-http", "--idle-timeout", "-5"])
