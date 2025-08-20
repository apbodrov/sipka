import os
import subprocess
from dataclasses import dataclass
from typing import Optional

from fastapi import FastAPI
from pydantic import BaseModel
import uvicorn

PORT = int(os.getenv("ACTIONSD_PORT", "9135"))

app = FastAPI()

class Intent(BaseModel):
    name: str
    slots: dict[str, str] = {}


@app.post("/act")
async def act(intent: Intent):
    # Minimal actions: print, optional shell/MQTT
    if intent.name == "lights.turn_on":
        room = intent.slots.get("room", "")
        print(f"ACTION: lights.on room={room}")
        _maybe_publish_mqtt("home/lights/command", {"action": "on", "room": room})
    elif intent.name == "climate.set_temp":
        value = intent.slots.get("value", "?")
        print(f"ACTION: climate.set_temp value={value}")
        _maybe_publish_mqtt("home/climate/set", {"temp": value})
    else:
        print(f"ACTION: unknown {intent.name}")
    _maybe_shell(intent)
    _maybe_http(intent)
    _maybe_usb(intent)
    return {"status": "ok"}


def _maybe_publish_mqtt(topic: str, payload: dict):
    try:
        import json as _json
        import paho.mqtt.client as mqtt
        url = os.getenv("MQTT_URL", "")
        if not url:
            return
        # very simple mqtt url parse: mqtt://user:pass@host:1883
        from urllib.parse import urlparse
        u = urlparse(url)
        host = u.hostname or "localhost"
        port = u.port or 1883
        client = mqtt.Client()
        if u.username or u.password:
            client.username_pw_set(u.username or "", u.password or "")
        client.connect(host, port, 10)
        client.publish(topic, _json.dumps(payload), qos=0, retain=False)
        client.disconnect()
    except Exception as _e:
        print(f"mqtt error: {_e}")


def _maybe_shell(intent: Intent):
    cmd = os.getenv("ACTION_SHELL", "")
    if not cmd:
        return
    try:
        import json as _json
        env = os.environ.copy()
        env["SIPKA_INTENT_JSON"] = _json.dumps(intent.dict())
        subprocess.run(cmd, shell=True, check=False, env=env)
    except Exception as _e:
        print(f"shell error: {_e}")


def _maybe_http(intent: Intent):
    url = os.getenv("ACTION_HTTP_URL", "")
    if not url:
        return
    try:
        import requests as _requests
        _requests.post(url, json={"name": intent.name, "slots": intent.slots}, timeout=2.0)
    except Exception as _e:
        print(f"http error: {_e}")


def _maybe_usb(intent: Intent):
    dev = os.getenv("ACTION_USB", "")
    if not dev:
        return
    try:
        import json as _json
        import serial as _serial
        with _serial.Serial(dev, baudrate=115200, timeout=0) as s:
            s.write((_json.dumps({"name": intent.name, "slots": intent.slots}) + "\n").encode("utf-8"))
    except Exception as _e:
        print(f"usb error: {_e}")


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=PORT)
