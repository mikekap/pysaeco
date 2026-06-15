# pysaeco

`pysaeco` is an early-stage Python library and CLI for communicating with Saeco-family
coffee machines over Bluetooth LE.

It uses [`bleak`](https://github.com/hbldh/bleak) for cross-platform BLE support and
can emit Home Assistant MQTT discovery payloads.

## Install for development

```bash
uv sync --extra dev
```

## CLI

```bash
uv run pysaeco scan-ble
uv run pysaeco ha-discovery --device-id saeco-kitchen --name "Kitchen Saeco"
```

## Library sketch

```python
from pysaeco import SaecoClient
from pysaeco.avanti import Espresso

with SaecoClient("AA:BB:CC:DD:EE:FF", pin=1234) as client:
    status = client.read_status()
    client.brew(Espresso(coffee_ml=45))
```

## Development notes

- Keep BLE client details in `pysaeco.client`.
- Keep Avanti protocol packets, responses, recipes, and parsed status in `pysaeco.avanti`.
- Put Home Assistant discovery entities in `pysaeco.homeassistant.discovery`.
