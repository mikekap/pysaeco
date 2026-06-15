import json

from pysaeco.avanti import AvantiFrame, AvantiResponse, BrewState, MachineStatus, PowerState


def test_machine_status_from_avanti_read_status_frame() -> None:
    status = MachineStatus.from_avanti_frames(
        [
            AvantiFrame(
                response=AvantiResponse.READ_STATUS,
                payload=bytes([0, 2 | 128, 2, 80, 1]),
                crc_ok=True,
            )
        ],
    )

    assert status.power == PowerState.ON
    assert status.running is True
    assert status.brew == BrewState.BREWING
    assert status.error == 0
    assert status.warning == ("refill_coffee_beans", "empty_dreg_drawer")
    assert status.maintenance == "descaling_needed"
    assert status.phase == 80
    assert status.warning2 == ("bean_hopper_door_present",)
    assert status.phase_name == "brewing"
    assert status.descaling_needed is True


def test_machine_status_json_matches_mqtt_payload_shape() -> None:
    status = MachineStatus.from_avanti_frames(
        [
            AvantiFrame(
                response=AvantiResponse.READ_STATUS,
                payload=bytes([0, 0, 0, 0, 0]),
                crc_ok=True,
            )
        ],
    )

    payload = json.loads(status.model_dump_json())

    assert payload["power"] == "on"
    assert payload["running"] is False
    assert payload["brew"] == "idle"
    assert payload["warning"] == []
    assert payload["maintenance"] is None
    assert payload["phase"] == 0
    assert payload["warning2"] == []
    assert payload["descaling_needed"] is False
    assert "pin" not in payload


def test_machine_status_running_follows_non_idle_brew_state() -> None:
    status = MachineStatus.from_avanti_frames(
        [
            AvantiFrame(
                response=AvantiResponse.READ_STATUS,
                payload=bytes([0, 0, 0, 171, 0]),
                crc_ok=True,
            )
        ],
    )

    assert status.brew == BrewState.RINSING
    assert status.running is True


def test_machine_status_without_read_status_frame_keeps_raw_frames() -> None:
    status = MachineStatus.from_avanti_frames(
        [
            AvantiFrame(
                response=AvantiResponse.PIN_ERROR,
                payload=b"",
                crc_ok=True,
            )
        ],
    )

    assert status.power == PowerState.UNKNOWN
    assert status.phase is None
    assert status.raw == {
        "transport": "ble",
        "frames": [
            {
                "response": AvantiResponse.PIN_ERROR,
                "response_name": "pin_error",
                "payload": "",
                "crc_ok": True,
            }
        ],
    }
