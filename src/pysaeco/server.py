import json
import logging
import sqlite3
import threading
import time
from collections.abc import Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

import paho.mqtt.client as mqtt

from .avanti import (
    AvantiNoResponseError,
    AvantiPinError,
    AvantiProtocolError,
    AvantiRecipe,
    BrewState,
    MachineStatus,
    PowerState,
    parse_recipe_expression,
)
from .client import SaecoClient, scan
from .homeassistant import build_discovery_payloads

logger = logging.getLogger(__name__)


class Server:
    def __init__(
        self,
        database_path: str,
        mqtt_host: str | None,
        mqtt_port: int,
        topic_prefix: str,
        discovery_prefix: str,
        autodiscovery_recipes: Sequence[AvantiRecipe] | None,
        http_host: str | None = None,
        http_port: int = 8080,
        idle_timeout: float | None = 1800.0,
    ):
        if idle_timeout is not None and idle_timeout < 0:
            raise ValueError("idle_timeout must be non-negative")
        self._idle_timeout = None if idle_timeout == 0 else idle_timeout
        self._database_path = database_path
        self._init_db()

        self._topic_prefix = topic_prefix.strip("/")
        self._discovery_prefix = discovery_prefix.strip("/")
        self._autodiscovery_recipes = autodiscovery_recipes
        self._mqtt_client = None
        if mqtt_host is not None:
            self._mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
            self._mqtt_client.on_message = self._on_mqtt_message
            self._mqtt_client.on_connect = self._on_mqtt_connect
            self._mqtt_client.connect(mqtt_host, mqtt_port)
            self._mqtt_client.loop_start()

        self._stop_event = threading.Event()
        self._discovery_thread = threading.Thread(
            target=self._discovery_worker,
            daemon=True,
            name="pysaeco-discovery",
        )
        self._devices: dict[str, tuple[threading.Thread, threading.Event, SaecoClient]] = {}
        self._idle_since: dict[str, float] = {}
        self._last_published_status: dict[str, dict[str, object]] = {}
        self._http_server: ThreadingHTTPServer | None = None
        self._http_thread: threading.Thread | None = None
        if http_host is not None:
            self.start_http(http_host, http_port)

    @property
    def devices(self):
        return [entry[-1] for entry in self._devices.values()]

    def start(self) -> None:
        if not self._discovery_thread.is_alive():
            self._discovery_thread.start()

    def serve_forever(self) -> None:
        try:
            self.start()
            while not self._stop_event.wait(timeout=3600):
                pass
        except KeyboardInterrupt:
            logger.info("Stopping pysaeco server")
        finally:
            self.stop()

    def stop(self) -> None:
        self._stop_event.set()
        if self._discovery_thread.is_alive():
            self._discovery_thread.join(timeout=5.0)
        entries = list(self._devices.values())
        for _, event, _ in entries:
            event.set()
        for thread, _, _ in entries:
            thread.join(timeout=5.0)
        self.stop_http()
        if self._mqtt_client is not None:
            self._mqtt_client.disconnect()
            self._mqtt_client = None
    
    def _get_db(self):
        db = sqlite3.connect(self._database_path)
        db.row_factory = sqlite3.Row
        return db
    
    def _init_db(self):
        with self._get_db() as conn:
            conn.execute("""
CREATE TABLE IF NOT EXISTS device_pins (
    device_address TEXT PRIMARY KEY,
    pin TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);""")
            
    def _pin_from_db(self, address):
        with self._get_db() as conn:
            results = conn.execute(
                "SELECT pin FROM device_pins WHERE device_address=?",
                (address,),
            ).fetchall()
            if len(results) != 1:
                return None
            return int(results[0]["pin"])
        
    def _pin_to_db(self, address, pin: int):
        with self._get_db() as conn:
            conn.execute(
                """
INSERT INTO device_pins (device_address, pin)
VALUES (?, ?)
ON CONFLICT(device_address) DO UPDATE SET pin = excluded.pin;
""",
                (address, pin),
            )
            conn.commit()
    
    def _remove_pin_from_db(self, address):
        with self._get_db() as conn:
            conn.execute("DELETE FROM device_pins WHERE device_address=?", (address,))
            conn.commit()

    def _push_discovery(self, d: SaecoClient):
        if self._mqtt_client is None:
            return

        logger.info("Sending discovery payloads for device %s", d.address)
        for payload in build_discovery_payloads(
            device_id=d.address,
            name=d.name or d.address,
            topic_prefix=self._topic_prefix,
            discovery_prefix=self._discovery_prefix,
            recipes=self._autodiscovery_recipes,
        ):
            self._mqtt_client.publish(
                payload.topic,
                json.dumps(payload.payload),
                retain=True,
            ).wait_for_publish()

    def _push_status_update(self, d: SaecoClient):
        if d.last_status is None:
            return

        self._push_status_update_raw(d, d.last_status)

    def _push_status_update_raw(self, d: SaecoClient, last_status: MachineStatus):
        if self._mqtt_client is None:
            return

        status = last_status.model_dump(mode="json")

        if self._last_published_status.get(d.address) == status:
            return

        self._mqtt_client.publish(
            f"{self._topic_prefix}/{_slugify(d.address)}/state",
            json.dumps(status),
            retain=True,
        ).wait_for_publish()
        self._last_published_status[d.address] = status

    def _on_mqtt_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code == 0:
            client.subscribe(f"{self._topic_prefix}/+/command")

    def _on_mqtt_message(self, client, userdata, message):
        del client, userdata
        try:
            self.handle_mqtt_message(message.topic, message.payload)
        except Exception:
            logger.exception("Failed to handle MQTT message from %s", message.topic)

    def handle_mqtt_message(self, topic: str, payload: bytes | str):
        device = self._device_from_command_topic(topic)
        if device is None:
            logger.warning("Ignoring MQTT command for unknown topic %s", topic)
            return

        try:
            data = json.loads(payload.decode() if isinstance(payload, bytes) else payload)
        except json.JSONDecodeError:
            logger.warning("Ignoring invalid MQTT JSON command on %s", topic)
            return

        self._handle_command(device, data)

    def start_http(self, host: str = "127.0.0.1", port: int = 8080):
        if self._http_server is not None:
            return
        handler = _make_http_handler(self)
        self._http_server = ThreadingHTTPServer((host, port), handler)
        self._http_thread = threading.Thread(
            target=self._http_server.serve_forever,
            daemon=True,
        )
        self._http_thread.start()

    def stop_http(self):
        if self._http_server is None:
            return
        self._http_server.shutdown()
        self._http_server.server_close()
        self._http_server = None
        self._http_thread = None

    def handle_http_request(
        self,
        method: str,
        path: str,
        body: bytes = b"",
    ) -> tuple[int, str, bytes]:
        method = method.upper()
        clean_path = path.split("?", 1)[0].rstrip("/") or "/"

        try:
            if method == "GET" and clean_path == "/":
                return 200, "text/html; charset=utf-8", _status_page().encode()
            if method == "GET" and clean_path == "/api/devices":
                return self._json_response(
                    [self._device_document(device) for device in self.devices]
                )

            parts = [unquote(part) for part in clean_path.strip("/").split("/")]
            if len(parts) >= 3 and parts[:2] == ["api", "devices"]:
                device = self._device_from_slug(parts[2])
                if device is None:
                    return self._json_response({"error": "device not found"}, status=404)
                if method == "GET" and len(parts) == 3:
                    return self._json_response(self._device_document(device))
                if method == "GET" and parts[3:] == ["status"]:
                    return self._json_response(self._status_document(device))
                if method == "POST" and parts[3:] == ["command"]:
                    data = json.loads(body.decode() if body else "{}")
                    self._handle_command(device, data)
                    return self._json_response({"ok": True})
        except (KeyError, ValueError, json.JSONDecodeError) as exc:
            return self._json_response({"error": str(exc)}, status=400)

        return self._json_response({"error": "not found"}, status=404)

    def _json_response(self, data: object, status: int = 200) -> tuple[int, str, bytes]:
        return (
            status,
            "application/json",
            json.dumps(data).encode(),
        )

    def _device_from_command_topic(self, topic: str) -> SaecoClient | None:
        prefix = f"{self._topic_prefix}/"
        suffix = "/command"
        if not topic.startswith(prefix) or not topic.endswith(suffix):
            return None
        slug = topic[len(prefix) : -len(suffix)]
        for device in self.devices:
            if _slugify(device.address) == slug:
                return device
        return None

    def _device_from_slug(self, slug: str) -> SaecoClient | None:
        for device in self.devices:
            if _slugify(device.address) == slug:
                return device
        return None

    def _device_document(self, device: SaecoClient) -> dict[str, object]:
        return {
            "address": device.address,
            "name": device.name,
            "slug": _slugify(device.address),
            "status": self._status_document(device),
            "last_status_timestamp": _format_timestamp(
                getattr(device, "last_status_timestamp", None)
            ),
        }

    def _status_document(self, device: SaecoClient) -> dict[str, object] | None:
        status = getattr(device, "last_status", None)
        if status is None:
            return None
        return status.model_dump(mode="json")

    def _handle_command(self, device: SaecoClient, data: dict):
        action = data.get("action")
        logger.info("Running action %s on device %s with %s", action, device.address, data)
        match action:
            case "wakeup":
                self._handle_wakeup_message(device, data)
                self._idle_since.pop(device.address, None)
            case "standby":
                self._handle_standby_message(device, data)
                self._idle_since.pop(device.address, None)
            case "stop_brewing":
                self._handle_stop_brewing_message(device, data)
                self._idle_since.pop(device.address, None)
            case "set_pin":
                self._handle_set_pin_message(device, data)
                self._idle_since.pop(device.address, None)
            case "brew":
                self._handle_brew_message(device, data)
                self._idle_since.pop(device.address, None)
            case _:
                self._handle_unknown_message(device, data)
        
        self._wake_device_thread(device)

    def _wake_device_thread(self, device: SaecoClient) -> None:
        entry = self._devices.get(device.address)
        if entry is not None and len(entry) >= 2 and isinstance(entry[1], threading.Event):
            entry[1].set()

    def _handle_wakeup_message(self, device: SaecoClient, data: dict):
        del data
        device.wakeup()

    def _handle_standby_message(self, device: SaecoClient, data: dict):
        del data
        device.standby()

    def _handle_stop_brewing_message(self, device: SaecoClient, data: dict):
        del data
        device.stop_brewing()

    def _handle_set_pin_message(self, device: SaecoClient, data: dict):
        pin = int(data["pin"])
        device.pair(pin)
        self._pin_to_db(device.address, pin)

    def _handle_brew_message(self, device: SaecoClient, data: dict):
        device.brew(parse_recipe_expression(data["recipe"]))

    def _handle_unknown_message(self, device: SaecoClient, data: dict):
        logger.warning("Ignoring unknown MQTT action %r for %s", data.get("action"), device.address)
    
    def _discovery_worker(self):
        while not self._stop_event.is_set():
            try:
                devices = scan()

                for d in devices:
                    if self._stop_event.is_set():
                        return
                    if d.address in self._devices:
                        continue
                    event = threading.Event()
                    thread = threading.Thread(
                        target=self._device_thread,
                        args=(d, event),
                        daemon=True,
                    )
                    self._devices[d.address] = (thread, event, d)
                    thread.start()
            except Exception:
                logger.exception("Failed to scan for new devices")
            self._stop_event.wait(timeout=300)

    def _device_thread(self, d: SaecoClient, event: threading.Event):
        try:
            self._device_thread_inner(d, event)
        except Exception:
            logger.exception(f"Device thread for {d.address} crashed!")
        finally:
            self._devices.pop(d.address, None)
            self._idle_since.pop(d.address, None)

    def _device_thread_inner(self, d: SaecoClient, event: threading.Event):
        logger.info(f"Starting thread for device {d.address}")
        pin_from_db = self._pin_from_db(d.address)
        pin_shown = False
        d.on_disconnect = event.set
        with d:
            self._push_discovery(d)
            while not self._stop_event.is_set():
                try:
                    if not d.is_connected:
                        break
                    if pin_from_db is not None and d.pin is None:
                        d.pair(pin_from_db)
                    else:
                        d.read_status()

                    self._push_status_update(d)
                    self._check_idle_standby(d)
                except AvantiNoResponseError:
                    self._idle_since.pop(d.address, None)
                    d.record_status(MachineStatus(power=PowerState.OFF))
                    self._push_status_update(d)
                except AvantiPinError:
                    self._idle_since.pop(d.address, None)
                    if pin_from_db is not None:
                        self._remove_pin_from_db(d.address)
                        pin_from_db = None

                    if not pin_shown:
                        try:
                            d.show_pin()
                        except AvantiNoResponseError:
                            d.record_status(MachineStatus(power=PowerState.OFF))
                            self._push_status_update(d)
                        else:
                            pin_shown = True
                            logger.info(f"Device {d.address} not paired; showing pin.")

                self._device_status_sleep(d, event)

    def _check_idle_standby(self, d: SaecoClient) -> None:
        if self._idle_timeout is None or d.pin is None:
            self._idle_since.pop(d.address, None)
            return

        status = d.last_status
        is_idle_on = (
            status is not None
            and status.power == PowerState.ON
            and status.brew == BrewState.IDLE
            and not status.running
        )
        if not is_idle_on:
            self._idle_since.pop(d.address, None)
            return

        now = time.monotonic()
        idle_since = self._idle_since.get(d.address)
        if idle_since is None:
            self._idle_since[d.address] = now
            return

        elapsed = now - idle_since
        if elapsed < self._idle_timeout:
            return

        logger.info("Device %s has been idle for %.0fs; sending standby.", d.address, elapsed)
        self._idle_since.pop(d.address, None)
        try:
            d.standby()
        except (AvantiNoResponseError, AvantiPinError):
            raise
        except AvantiProtocolError as exc:
            logger.warning("Failed to send idle standby to device %s: %s", d.address, exc)

    def _device_status_sleep(self, d: SaecoClient, ev: threading.Event):
        to_sleep = 10
        if d.pin and d.last_status is not None and d.last_status.running:
            to_sleep = 3

        ev.wait(timeout=to_sleep)
        ev.clear()


def _slugify(value: str) -> str:
    return "".join(char.lower() if char.isalnum() else "_" for char in value).strip("_")


def _format_timestamp(value) -> str | None:
    if value is None:
        return None
    return value.isoformat()


def _make_http_handler(server: Server):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self._handle()

        def do_POST(self):
            self._handle()

        def log_message(self, format, *args):
            logger.debug("HTTP: " + format, *args)

        def _handle(self):
            content_length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(content_length) if content_length else b""
            status, content_type, response = server.handle_http_request(
                self.command,
                self.path,
                body,
            )
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    return Handler


def _status_page() -> str:
    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>pysaeco</title>
  <style>
    body {
      font-family: system-ui, sans-serif;
      margin: 2rem;
      background: #f7f4ef;
      color: #201b16;
    }
    main { max-width: 960px; margin: 0 auto; }
    h1 { font-size: 1.8rem; }
    .device {
      border: 1px solid #d5cdc2;
      border-radius: 8px;
      padding: 1rem;
      margin: 1rem 0;
      background: white;
    }
    .row { display: flex; justify-content: space-between; gap: 1rem; padding: .25rem 0; }
    .actions { display: flex; flex-wrap: wrap; gap: .5rem; margin-top: .75rem; }
    button {
      padding: .45rem .7rem;
      border: 1px solid #9f9285;
      border-radius: 6px;
      background: #fff;
      cursor: pointer;
    }
    input { padding: .45rem .55rem; border: 1px solid #9f9285; border-radius: 6px; width: 7rem; }
    code { white-space: pre-wrap; }
  </style>
</head>
<body>
<main>
  <h1>pysaeco</h1>
  <section id="devices">Loading...</section>
</main>
<script>
async function command(slug, action, extra = {}) {
  await fetch(`/api/devices/${slug}/command`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({action, ...extra})
  });
  await load();
}
function deviceView(device) {
  const status = device.status || {};
  const pinId = `pin-${device.slug}`;
  return `<article class="device">
    <h2>${device.name || device.address}</h2>
    <div class="row"><span>Address</span><strong>${device.address}</strong></div>
    <div class="row"><span>Power</span><strong>${status.power || "unknown"}</strong></div>
    <div class="row"><span>Brew</span><strong>${status.brew || "unknown"}</strong></div>
    <div class="row"><span>Running</span><strong>${status.running ?? false}</strong></div>
    <div class="row">
      <span>Warnings</span><strong>${(status.warning || []).join(", ") || "none"}</strong>
    </div>
    <div class="row">
      <span>Maintenance</span><strong>${status.maintenance || "none"}</strong>
    </div>
    <div class="actions">
      <button onclick="command('${device.slug}', 'wakeup')">Wake</button>
      <button onclick="command('${device.slug}', 'standby')">Standby</button>
      <button onclick="command('${device.slug}', 'stop_brewing')">Stop</button>
      <input id="${pinId}" placeholder="PIN">
      <button onclick="
        command('${device.slug}', 'set_pin', {
          pin: document.getElementById('${pinId}').value
        })
      ">Set PIN</button>
    </div>
    <details><summary>Raw status</summary><code>${JSON.stringify(status, null, 2)}</code></details>
  </article>`;
}
async function load() {
  const response = await fetch("/api/devices");
  const devices = await response.json();
  document.getElementById("devices").innerHTML = devices.length
    ? devices.map(deviceView).join("")
    : "<p>No devices discovered yet.</p>";
}
load();
setInterval(load, 5000);
</script>
</body>
</html>"""
