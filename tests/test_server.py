import datetime
import json
from types import SimpleNamespace

from pysaeco.avanti import AvantiFrame, AvantiResponse, Espresso, MachineStatus
from pysaeco.server import Server


class FakePublish:
    def wait_for_publish(self) -> None:
        return None


class FakeMqttClient:
    def __init__(self) -> None:
        self.published = []
        self.subscriptions = []
        self.on_message = None

    def connect(self, host, port):
        self.on_connect(self, None, None, 0, None)

    def loop_start(self):
        pass

    def publish(self, topic: str, payload: str, retain: bool) -> FakePublish:
        self.published.append((topic, payload, retain))
        return FakePublish()

    def subscribe(self, topic: str) -> None:
        self.subscriptions.append(topic)


class FakeDevice:
    address = "AA:BB:CC:DD:EE:FF"
    name = "Kitchen Saeco"

    def __init__(self) -> None:
        self.calls = []
        self.last_status = None
        self.last_status_timestamp = None

    def wakeup(self) -> None:
        self.calls.append(("wakeup",))

    def standby(self) -> None:
        self.calls.append(("standby",))

    def stop_brewing(self) -> None:
        self.calls.append(("stop_brewing",))

    def pair(self, pin: int) -> None:
        self.calls.append(("pair", pin))

    def brew(self, recipe) -> None:
        self.calls.append(("brew", recipe.expression))


def test_push_discovery_publishes_retained_home_assistant_configs(tmp_path) -> None:
    server = Server(
        database_path=str(tmp_path / "pysaeco.sqlite3"),
        mqtt_host=None,
        mqtt_port=1883,
        topic_prefix="coffee",
        discovery_prefix="homeassistant",
        autodiscovery_recipes=[Espresso(coffee_ml=45)],
    )
    fake_mqtt = FakeMqttClient()
    server._mqtt_client = fake_mqtt
    device = SimpleNamespace(address="AA:BB:CC:DD:EE:FF", name="Kitchen Saeco")

    server._push_discovery(device)

    topics = [published[0] for published in fake_mqtt.published]
    assert "homeassistant/switch/aa_bb_cc_dd_ee_ff/power/config" in topics
    assert "homeassistant/button/aa_bb_cc_dd_ee_ff/brew_1_espresso/config" in topics
    assert all(retain is True for _, _, retain in fake_mqtt.published)

    power_payload = json.loads(fake_mqtt.published[0][1])
    assert power_payload["state_topic"] == "coffee/aa_bb_cc_dd_ee_ff/state"
    assert power_payload["command_topic"] == "coffee/aa_bb_cc_dd_ee_ff/command"


def test_push_status_update_publishes_retained_last_status(tmp_path) -> None:
    server = Server(
        database_path=str(tmp_path / "pysaeco.sqlite3"),
        mqtt_host=None,
        mqtt_port=1883,
        topic_prefix="coffee",
        discovery_prefix="homeassistant",
        autodiscovery_recipes=None,
    )
    fake_mqtt = FakeMqttClient()
    server._mqtt_client = fake_mqtt
    status = MachineStatus.from_avanti_frames(
        [
            AvantiFrame(
                response=AvantiResponse.READ_STATUS,
                payload=bytes([0, 0, 0, 0, 0]),
                crc_ok=True,
            )
        ]
    )
    device = SimpleNamespace(address="AA:BB:CC:DD:EE:FF", last_status=status)

    server._push_status_update(device)

    assert fake_mqtt.published[0][0] == "coffee/aa_bb_cc_dd_ee_ff/state"
    assert fake_mqtt.published[0][2] is True
    payload = json.loads(fake_mqtt.published[0][1])
    assert payload["maintenance"] is None
    assert payload["running"] is False
    assert "pin" not in payload


def test_push_status_update_only_publishes_when_status_changes(tmp_path) -> None:
    server = Server(
        database_path=str(tmp_path / "pysaeco.sqlite3"),
        mqtt_host=None,
        mqtt_port=1883,
        topic_prefix="coffee",
        discovery_prefix="homeassistant",
        autodiscovery_recipes=None,
    )
    fake_mqtt = FakeMqttClient()
    server._mqtt_client = fake_mqtt
    idle_status = MachineStatus.from_avanti_frames(
        [
            AvantiFrame(
                response=AvantiResponse.READ_STATUS,
                payload=bytes([0, 0, 0, 0, 0]),
                crc_ok=True,
            )
        ]
    )
    brewing_status = MachineStatus.from_avanti_frames(
        [
            AvantiFrame(
                response=AvantiResponse.READ_STATUS,
                payload=bytes([0, 0, 0, 80, 0]),
                crc_ok=True,
            )
        ]
    )
    device = SimpleNamespace(address="AA:BB:CC:DD:EE:FF", last_status=idle_status)

    server._push_status_update(device)
    server._push_status_update(device)
    device.last_status = brewing_status
    server._push_status_update(device)

    assert [json.loads(payload)["brew"] for _, payload, _ in fake_mqtt.published] == [
        "idle",
        "brewing",
    ]


def test_server_subscribes_to_command_topics(tmp_path, monkeypatch) -> None:
    fake_mqtt = FakeMqttClient()
    monkeypatch.setattr("pysaeco.server.mqtt.Client", lambda version: fake_mqtt)

    Server(
        database_path=str(tmp_path / "pysaeco.sqlite3"),
        mqtt_host="mqtt.local",
        mqtt_port=1883,
        topic_prefix="coffee",
        discovery_prefix="homeassistant",
        autodiscovery_recipes=None,
    )

    assert fake_mqtt.subscriptions == ["coffee/+/command"]
    assert fake_mqtt.on_message is not None
    fake_mqtt.on_connect(fake_mqtt, None, None, 0, None)
    assert fake_mqtt.subscriptions == ["coffee/+/command"] * 2


def test_handle_mqtt_message_dispatches_device_commands(tmp_path) -> None:
    server = Server(
        database_path=str(tmp_path / "pysaeco.sqlite3"),
        mqtt_host=None,
        mqtt_port=1883,
        topic_prefix="coffee",
        discovery_prefix="homeassistant",
        autodiscovery_recipes=None,
    )
    device = FakeDevice()
    server._devices[device.address] = (None, device)

    server.handle_mqtt_message("coffee/aa_bb_cc_dd_ee_ff/command", b'{"action":"wakeup"}')
    server.handle_mqtt_message("coffee/aa_bb_cc_dd_ee_ff/command", b'{"action":"standby"}')
    server.handle_mqtt_message("coffee/aa_bb_cc_dd_ee_ff/command", b'{"action":"stop_brewing"}')
    server.handle_mqtt_message(
        "coffee/aa_bb_cc_dd_ee_ff/command",
        b'{"action":"brew","recipe":"Espresso(coffee_ml=45)"}',
    )

    assert device.calls == [
        ("wakeup",),
        ("standby",),
        ("stop_brewing",),
        ("brew", "Espresso(coffee_ml=45, aroma=5, prebrew=1, temperature=1)"),
    ]


def test_handle_mqtt_set_pin_persists_and_pairs(tmp_path) -> None:
    server = Server(
        database_path=str(tmp_path / "pysaeco.sqlite3"),
        mqtt_host=None,
        mqtt_port=1883,
        topic_prefix="coffee",
        discovery_prefix="homeassistant",
        autodiscovery_recipes=None,
    )
    device = FakeDevice()
    server._devices[device.address] = (None, device)

    server.handle_mqtt_message(
        "coffee/aa_bb_cc_dd_ee_ff/command",
        '{"action":"set_pin","pin":"1234"}',
    )

    assert device.calls == [("pair", 1234)]
    assert server._pin_from_db(device.address) == 1234


def test_http_devices_endpoint_exposes_status_documents(tmp_path) -> None:
    server = Server(
        database_path=str(tmp_path / "pysaeco.sqlite3"),
        mqtt_host=None,
        mqtt_port=1883,
        topic_prefix="coffee",
        discovery_prefix="homeassistant",
        autodiscovery_recipes=None,
    )
    device = FakeDevice()
    device.last_status = MachineStatus.from_avanti_frames(
        [
            AvantiFrame(
                response=AvantiResponse.READ_STATUS,
                payload=bytes([0, 0, 0, 0, 0]),
                crc_ok=True,
            )
        ]
    )
    device.last_status_timestamp = datetime.datetime(2026, 1, 2, tzinfo=datetime.UTC)
    server._devices[device.address] = (None, device)

    status, content_type, body = server.handle_http_request("GET", "/api/devices")

    assert status == 200
    assert content_type == "application/json"
    payload = json.loads(body)
    assert payload[0]["slug"] == "aa_bb_cc_dd_ee_ff"
    assert payload[0]["status"]["power"] == "on"
    assert payload[0]["last_status_timestamp"] == "2026-01-02T00:00:00+00:00"


def test_http_command_endpoint_dispatches_same_actions(tmp_path) -> None:
    server = Server(
        database_path=str(tmp_path / "pysaeco.sqlite3"),
        mqtt_host=None,
        mqtt_port=1883,
        topic_prefix="coffee",
        discovery_prefix="homeassistant",
        autodiscovery_recipes=None,
    )
    device = FakeDevice()
    server._devices[device.address] = (None, device)

    status, content_type, body = server.handle_http_request(
        "POST",
        "/api/devices/aa_bb_cc_dd_ee_ff/command",
        b'{"action":"set_pin","pin":"1234"}',
    )

    assert status == 200
    assert content_type == "application/json"
    assert json.loads(body) == {"ok": True}
    assert device.calls == [("pair", 1234)]
    assert server._pin_from_db(device.address) == 1234


def test_http_status_page_is_served(tmp_path) -> None:
    server = Server(
        database_path=str(tmp_path / "pysaeco.sqlite3"),
        mqtt_host=None,
        mqtt_port=1883,
        topic_prefix="coffee",
        discovery_prefix="homeassistant",
        autodiscovery_recipes=None,
    )

    status, content_type, body = server.handle_http_request("GET", "/")

    assert status == 200
    assert content_type == "text/html; charset=utf-8"
    assert b"/api/devices" in body
