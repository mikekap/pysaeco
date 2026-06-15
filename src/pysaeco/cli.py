from __future__ import annotations

import json
from typing import Annotated

import typer

from pysaeco.avanti import parse_recipe_expression
from pysaeco.client import scan
from pysaeco.homeassistant import build_discovery_payloads
from pysaeco.mqtt import MqttSaecoClient

app = typer.Typer(help="Communicate with Saeco-family coffee machines.")


@app.command()
def scan_ble(
    timeout: Annotated[float, typer.Option(help="BLE scan duration in seconds.")] = 5.0,
    name_prefix: Annotated[
        str | None,
        typer.Option(help="Only show devices whose advertised name starts with this prefix."),
    ] = None,
) -> None:
    """Scan for nearby BLE devices."""

    clients = scan(timeout=timeout, name_prefix=name_prefix)
    for client in clients:
        typer.echo(f"{client.address}\t{client.name or '<unknown>'}")


@app.command()
def ha_discovery(
    device_id: Annotated[str, typer.Option(help="Stable device identifier.")],
    name: Annotated[str, typer.Option(help="Human-readable Home Assistant device name.")],
    mqtt_host: Annotated[
        str | None,
        typer.Option(help="MQTT broker host. If omitted, prints discovery JSON."),
    ] = None,
    mqtt_port: Annotated[int, typer.Option(help="MQTT broker port.")] = 1883,
    topic_prefix: Annotated[str, typer.Option(help="Runtime MQTT topic prefix.")] = "pysaeco",
    discovery_prefix: Annotated[
        str,
        typer.Option(help="Home Assistant discovery prefix."),
    ] = "homeassistant",
    model: Annotated[str | None, typer.Option(help="Machine model name.")] = None,
    recipe: Annotated[
        list[str] | None,
        typer.Option(help="Recipe expression to expose, e.g. Espresso(coffee_ml=45)."),
    ] = None,
) -> None:
    """Print or publish Home Assistant MQTT discovery configs."""

    recipes = [parse_recipe_expression(expression) for expression in recipe] if recipe else None
    payloads = build_discovery_payloads(
        device_id=device_id,
        name=name,
        topic_prefix=topic_prefix,
        discovery_prefix=discovery_prefix,
        model=model,
        recipes=recipes,
    )

    if mqtt_host is None:
        for payload in payloads:
            rendered = {"topic": payload.topic, "payload": payload.payload}
            typer.echo(json.dumps(rendered, indent=2))
        return

    client = MqttSaecoClient(mqtt_host, port=mqtt_port, topic_prefix=topic_prefix)
    client.publish_discovery(payloads)


if __name__ == "__main__":
    app()
