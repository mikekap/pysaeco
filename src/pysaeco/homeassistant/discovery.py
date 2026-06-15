from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pysaeco.avanti import AVANTI_RECIPES, AvantiRecipe, command_message


@dataclass(frozen=True)
class DiscoveryPayload:
    topic: str
    payload: dict[str, Any]


SGB_WARNING_PROBLEMS: tuple[tuple[str, str], ...] = (
    ("refill_water_tank", "Refill Water Tank"),
    ("refill_coffee_beans", "Add Beans"),
    ("empty_drip_tray", "Empty Drip Tray"),
    ("close_front_door", "Close Front Door"),
    ("insert_brew_group", "Insert Brew Group"),
    ("insert_dreg_drawer", "Insert Grounds Drawer"),
    ("close_bean_hopper", "Close Bean Hopper"),
    ("empty_dreg_drawer", "Empty Grounds Container"),
)


def build_discovery_payloads(
    *,
    device_id: str,
    name: str,
    topic_prefix: str = "pysaeco",
    discovery_prefix: str = "homeassistant",
    model: str | None = None,
    recipes: list[AvantiRecipe] | tuple[AvantiRecipe, ...] | None = None,
) -> list[DiscoveryPayload]:
    slug = _slugify(device_id)
    base_topic = f"{topic_prefix.strip('/')}/{slug}"
    device = {
        key: value
        for key, value in {
            "identifiers": (slug,),
            "name": name,
            "manufacturer": "Saeco",
            "model": model,
        }.items()
        if value is not None
    }

    payloads = [
        _switch(
            discovery_prefix,
            slug,
            "power",
            name="Power",
            state_topic=f"{base_topic}/state",
            value_template="{{ 'ON' if value_json.power == 'on' else 'OFF' }}",
            command_topic=f"{base_topic}/command",
            payload_on=command_message("wakeup"),
            payload_off=command_message("standby"),
            device=device,
        ),
        _binary_sensor(
            discovery_prefix,
            slug,
            "running",
            name="Running",
            state_topic=f"{base_topic}/state",
            value_template=(
                "{{ 'ON' if value_json.running or value_json.brew == 'brewing' else 'OFF' }}"
            ),
            device_class="running",
            payload_on="ON",
            payload_off="OFF",
            device=device,
        ),
        _binary_sensor(
            discovery_prefix,
            slug,
            "descaling_needed",
            name="Descaling Needed",
            state_topic=f"{base_topic}/state",
            value_template="{{ value_json.descaling_needed }}",
            device_class="problem",
            payload_on="true",
            payload_off="false",
            device=device,
        ),
        _text(
            discovery_prefix,
            slug,
            "pin",
            name="PIN",
            state_topic=f"{base_topic}/state",
            value_template="{{ value_json.pin | default('') }}",
            command_topic=f"{base_topic}/command",
            command_template='{"action":"set_pin","pin":"{{ value }}"}',
            icon="mdi:dialpad",
            device=device,
        ),
        _button(
            discovery_prefix,
            slug,
            "stop_brewing",
            name="Stop Brewing",
            command_topic=f"{base_topic}/command",
            payload_press=command_message("stop_brewing"),
            icon="mdi:stop-circle",
            device=device,
        ),
    ]

    for object_id, sensor_name in SGB_WARNING_PROBLEMS:
        payloads.append(
            _binary_sensor(
                discovery_prefix,
                slug,
                object_id,
                name=sensor_name,
                state_topic=f"{base_topic}/state",
                value_template=(
                    f"{{{{ 'ON' if '{object_id}' in (value_json.warning | default([])) "
                    "else 'OFF' }}"
                ),
                device_class="problem",
                payload_on="ON",
                payload_off="OFF",
                device=device,
            )
        )

    for recipe in AVANTI_RECIPES if recipes is None else recipes:
        payloads.append(
            _button(
                discovery_prefix,
                slug,
                f"brew_{recipe.slug}",
                name=f"Brew {recipe.name}",
                command_topic=f"{base_topic}/command",
                payload_press=command_message(
                    "brew",
                    recipe=recipe.expression,
                ),
                icon="mdi:coffee",
                device=device,
            )
        )

    return payloads


def _sensor(
    discovery_prefix: str,
    slug: str,
    object_id: str,
    *,
    name: str,
    state_topic: str,
    value_template: str,
    icon: str,
    device: dict[str, Any],
) -> DiscoveryPayload:
    unique_id = f"{slug}_{object_id}"
    return DiscoveryPayload(
        topic=f"{discovery_prefix.strip('/')}/sensor/{slug}/{object_id}/config",
        payload={
            "name": name,
            "unique_id": unique_id,
            "object_id": unique_id,
            "state_topic": state_topic,
            "value_template": value_template,
            "icon": icon,
            "device": device,
        },
    )


def _switch(
    discovery_prefix: str,
    slug: str,
    object_id: str,
    *,
    name: str,
    state_topic: str,
    value_template: str,
    command_topic: str,
    payload_on: str,
    payload_off: str,
    device: dict[str, Any],
) -> DiscoveryPayload:
    unique_id = f"{slug}_{object_id}"
    return DiscoveryPayload(
        topic=f"{discovery_prefix.strip('/')}/switch/{slug}/{object_id}/config",
        payload={
            "name": name,
            "unique_id": unique_id,
            "object_id": unique_id,
            "state_topic": state_topic,
            "value_template": value_template,
            "command_topic": command_topic,
            "payload_on": payload_on,
            "payload_off": payload_off,
            "state_on": "ON",
            "state_off": "OFF",
            "device": device,
        },
    )


def _binary_sensor(
    discovery_prefix: str,
    slug: str,
    object_id: str,
    *,
    name: str,
    state_topic: str,
    value_template: str,
    device_class: str,
    payload_on: str,
    payload_off: str,
    device: dict[str, Any],
) -> DiscoveryPayload:
    unique_id = f"{slug}_{object_id}"
    return DiscoveryPayload(
        topic=f"{discovery_prefix.strip('/')}/binary_sensor/{slug}/{object_id}/config",
        payload={
            "name": name,
            "unique_id": unique_id,
            "object_id": unique_id,
            "state_topic": state_topic,
            "value_template": value_template,
            "device_class": device_class,
            "payload_on": payload_on,
            "payload_off": payload_off,
            "device": device,
        },
    )


def _text(
    discovery_prefix: str,
    slug: str,
    object_id: str,
    *,
    name: str,
    state_topic: str,
    value_template: str,
    command_topic: str,
    command_template: str,
    icon: str,
    device: dict[str, Any],
) -> DiscoveryPayload:
    unique_id = f"{slug}_{object_id}"
    return DiscoveryPayload(
        topic=f"{discovery_prefix.strip('/')}/text/{slug}/{object_id}/config",
        payload={
            "name": name,
            "unique_id": unique_id,
            "object_id": unique_id,
            "state_topic": state_topic,
            "value_template": value_template,
            "command_topic": command_topic,
            "command_template": command_template,
            "mode": "text",
            "icon": icon,
            "device": device,
        },
    )


def _button(
    discovery_prefix: str,
    slug: str,
    object_id: str,
    *,
    name: str,
    command_topic: str,
    payload_press: str,
    icon: str,
    device: dict[str, Any],
) -> DiscoveryPayload:
    unique_id = f"{slug}_{object_id}"
    return DiscoveryPayload(
        topic=f"{discovery_prefix.strip('/')}/button/{slug}/{object_id}/config",
        payload={
            "name": name,
            "unique_id": unique_id,
            "object_id": unique_id,
            "command_topic": command_topic,
            "payload_press": payload_press,
            "icon": icon,
            "device": device,
        },
    )


def _slugify(value: str) -> str:
    return "".join(char.lower() if char.isalnum() else "_" for char in value).strip("_")
