from __future__ import annotations

import argparse
import logging
import signal
from collections.abc import Sequence
from pathlib import Path

from pysaeco.avanti import AvantiRecipe, parse_recipe_expression
from pysaeco.server import Server


def main(argv: Sequence[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    recipes = _parse_recipes(args.recipe)
    mqtt_host = None if args.no_mqtt else args.mqtt_host
    http_host = None if args.no_http else args.http_host

    server = Server(
        database_path=str(args.database),
        mqtt_host=mqtt_host,
        mqtt_port=args.mqtt_port,
        topic_prefix=args.topic_prefix,
        discovery_prefix=args.discovery_prefix,
        autodiscovery_recipes=recipes,
        http_host=http_host,
        http_port=args.http_port,
    )
    # Let SIGTERM use the same graceful shutdown path as Ctrl+C.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    server.serve_forever()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the pysaeco BLE/MQTT/HTTP server.")
    parser.add_argument(
        "--database",
        type=Path,
        default=Path.home() / ".pysaeco.sqlite3",
        help="SQLite database for persisted device PINs. Default: %(default)s",
    )
    parser.add_argument(
        "--mqtt-host",
        default="localhost",
        help="MQTT broker host. Default: %(default)s",
    )
    parser.add_argument(
        "--mqtt-port",
        type=int,
        default=1883,
        help="MQTT broker port. Default: %(default)s",
    )
    parser.add_argument(
        "--no-mqtt",
        action="store_true",
        help="Disable MQTT and Home Assistant discovery publishing.",
    )
    parser.add_argument(
        "--topic-prefix",
        default="pysaeco",
        help="MQTT runtime topic prefix. Default: %(default)s",
    )
    parser.add_argument(
        "--discovery-prefix",
        default="homeassistant",
        help="Home Assistant MQTT discovery prefix. Default: %(default)s",
    )
    parser.add_argument(
        "--http-host",
        default="127.0.0.1",
        help="HTTP API/UI bind host. Default: %(default)s",
    )
    parser.add_argument(
        "--http-port",
        type=int,
        default=8080,
        help="HTTP API/UI port. Default: %(default)s",
    )
    parser.add_argument(
        "--no-http",
        action="store_true",
        help="Disable the HTTP API and status page.",
    )
    parser.add_argument(
        "--recipe",
        action="append",
        help=(
            "Recipe expression to expose to Home Assistant. "
            "Can be repeated, e.g. --recipe 'Espresso(coffee_ml=45)'."
        ),
    )
    parser.add_argument(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"),
        default="INFO",
        help="Logging verbosity. Default: %(default)s",
    )
    return parser


def _parse_recipes(expressions: list[str] | None) -> list[AvantiRecipe] | None:
    if not expressions:
        return None
    return [parse_recipe_expression(expression) for expression in expressions]


if __name__ == "__main__":
    main()
