import json

from pysaeco.avanti import AvantiFrame, AvantiResponse, MachineStatus
from pysaeco.mqtt.client import MqttSaecoClient


class FakePublish:
    def wait_for_publish(self) -> None:
        return None


class FakeMqttClient:
    def __init__(self) -> None:
        self.published = []
        self.disconnected = False

    def publish(self, topic: str, payload: str, retain: bool) -> FakePublish:
        self.published.append((topic, payload, retain))
        return FakePublish()

    def disconnect(self) -> None:
        self.disconnected = True


def test_publish_status_keeps_null_maintenance_but_omits_unset_pin(monkeypatch) -> None:
    fake_client = FakeMqttClient()
    status = MachineStatus.from_avanti_frames(
        [
            AvantiFrame(
                response=AvantiResponse.READ_STATUS,
                payload=bytes([0, 0, 0, 0, 0]),
                crc_ok=True,
            )
        ]
    )
    mqtt_client = MqttSaecoClient("mqtt.local", topic_prefix="coffee")

    monkeypatch.setattr(mqtt_client, "_connected_client", lambda: fake_client)

    mqtt_client.publish_status("kitchen", status)

    assert fake_client.published[0][0] == "coffee/kitchen/state"
    assert fake_client.published[0][2] is True
    payload = json.loads(fake_client.published[0][1])
    assert payload["maintenance"] is None
    assert "pin" not in payload
    assert fake_client.disconnected is True
