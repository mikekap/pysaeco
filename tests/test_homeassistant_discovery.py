from pysaeco.avanti import Cappuccino, Espresso
from pysaeco.homeassistant import build_discovery_payloads


def test_builds_home_assistant_discovery_topics() -> None:
    payloads = build_discovery_payloads(device_id="Kitchen Saeco", name="Kitchen Saeco")

    state_payloads = [payload for payload in payloads if "state_topic" in payload.payload]

    assert [payload.topic for payload in state_payloads] == [
        "homeassistant/switch/kitchen_saeco/power/config",
        "homeassistant/binary_sensor/kitchen_saeco/running/config",
        "homeassistant/binary_sensor/kitchen_saeco/descaling_needed/config",
        "homeassistant/text/kitchen_saeco/pin/config",
        "homeassistant/binary_sensor/kitchen_saeco/refill_water_tank/config",
        "homeassistant/binary_sensor/kitchen_saeco/refill_coffee_beans/config",
        "homeassistant/binary_sensor/kitchen_saeco/empty_drip_tray/config",
        "homeassistant/binary_sensor/kitchen_saeco/close_front_door/config",
        "homeassistant/binary_sensor/kitchen_saeco/insert_brew_group/config",
        "homeassistant/binary_sensor/kitchen_saeco/insert_dreg_drawer/config",
        "homeassistant/binary_sensor/kitchen_saeco/close_bean_hopper/config",
        "homeassistant/binary_sensor/kitchen_saeco/empty_dreg_drawer/config",
    ]


def test_discovery_payloads_share_device_metadata() -> None:
    payloads = build_discovery_payloads(
        device_id="saeco-123",
        name="Kitchen Saeco",
        model="Xelsis",
    )

    state_payloads = [payload for payload in payloads if "state_topic" in payload.payload]
    for payload in state_payloads:
        assert payload.payload["device"] == {
            "identifiers": ("saeco_123",),
            "name": "Kitchen Saeco",
            "manufacturer": "Saeco",
            "model": "Xelsis",
        }
        assert payload.payload["state_topic"] == "pysaeco/saeco_123/state"


def test_builds_home_assistant_command_buttons() -> None:
    payloads = build_discovery_payloads(device_id="saeco-123", name="Kitchen Saeco")
    by_object_id = {payload.payload["object_id"]: payload for payload in payloads}

    assert by_object_id["saeco_123_power"].topic == "homeassistant/switch/saeco_123/power/config"
    assert by_object_id["saeco_123_power"].payload["state_topic"] == "pysaeco/saeco_123/state"
    assert by_object_id["saeco_123_power"].payload["command_topic"] == "pysaeco/saeco_123/command"
    assert by_object_id["saeco_123_power"].payload["payload_on"] == '{"action":"wakeup"}'
    assert by_object_id["saeco_123_power"].payload["payload_off"] == '{"action":"standby"}'
    assert "saeco_123_wakeup" not in by_object_id
    assert "saeco_123_standby" not in by_object_id
    assert by_object_id["saeco_123_stop_brewing"].payload["payload_press"] == (
        '{"action":"stop_brewing"}'
    )


def test_builds_home_assistant_status_helpers() -> None:
    payloads = build_discovery_payloads(device_id="saeco-123", name="Kitchen Saeco")
    by_object_id = {payload.payload["object_id"]: payload for payload in payloads}

    assert by_object_id["saeco_123_running"].payload["device_class"] == "running"
    assert by_object_id["saeco_123_pin"].topic == "homeassistant/text/saeco_123/pin/config"
    assert by_object_id["saeco_123_pin"].payload["command_template"] == (
        '{"action":"set_pin","pin":"{{ value }}"}'
    )
    assert by_object_id["saeco_123_refill_coffee_beans"].payload["name"] == "Add Beans"
    assert by_object_id["saeco_123_refill_coffee_beans"].payload["device_class"] == "problem"
    assert by_object_id["saeco_123_refill_coffee_beans"].payload["value_template"] == (
        "{{ 'ON' if 'refill_coffee_beans' in (value_json.warning | default([])) else 'OFF' }}"
    )
    assert by_object_id["saeco_123_empty_dreg_drawer"].payload["name"] == (
        "Empty Grounds Container"
    )
    assert by_object_id["saeco_123_empty_dreg_drawer"].payload["value_template"] == (
        "{{ 'ON' if 'empty_dreg_drawer' in (value_json.warning | default([])) else 'OFF' }}"
    )


def test_builds_home_assistant_recipe_buttons() -> None:
    payloads = build_discovery_payloads(
        device_id="saeco-123",
        name="Kitchen Saeco",
        recipes=[
            Espresso(coffee_ml=45),
        ],
    )
    recipe = next(payload for payload in payloads if payload.payload["name"] == "Brew Espresso")

    assert recipe.topic == "homeassistant/button/saeco_123/brew_1_espresso/config"
    assert recipe.payload["payload_press"] == (
        '{"action":"brew","recipe":"Espresso(coffee_ml=45, aroma=5, prebrew=1, temperature=1)"}'
    )


def test_builds_home_assistant_custom_recipe_buttons() -> None:
    payloads = build_discovery_payloads(
        device_id="saeco-123",
        name="Kitchen Saeco",
        recipes=[Cappuccino(coffee_ml=90, milk_ml=100)],
    )
    recipe = next(payload for payload in payloads if payload.payload["name"] == "Brew Cappuccino")

    assert recipe.payload["payload_press"] == (
        '{"action":"brew","recipe":"Cappuccino(coffee_ml=90, aroma=5, '
        'prebrew=1, temperature=1, milk_ml=100)"}'
    )


def test_includes_builtin_recipe_buttons_by_default() -> None:
    payloads = build_discovery_payloads(device_id="saeco-123", name="Kitchen Saeco")
    recipe_names = [payload.payload["name"] for payload in payloads if payload.topic.startswith(
        "homeassistant/button/saeco_123/brew_"
    )]

    assert recipe_names == [
        "Brew Espresso",
        "Brew Coffee",
        "Brew American Coffee",
        "Brew Cappuccino",
    ]
