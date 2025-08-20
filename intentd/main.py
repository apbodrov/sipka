import os
import re
import yaml
from dataclasses import dataclass
from fastapi import FastAPI
import signal
from pydantic import BaseModel
import uvicorn

NLU_PATH = os.getenv("NLU_RULES", os.path.join(os.path.dirname(__file__), "../nlu/ru.yml"))
PORT = int(os.getenv("INTENTD_PORT", "9130"))

app = FastAPI()

@dataclass
class IntentRule:
    name: str
    pattern: re.Pattern

rules: list[IntentRule] = []

class TextIn(BaseModel):
    text: str

class IntentOut(BaseModel):
    intent: str | None
    slots: dict[str, str] = {}


def load_rules():
    global rules
    # Resolve path relative to repo root even under systemd
    path = NLU_PATH
    if not os.path.isabs(path):
        path = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "nlu", "ru.yml"))
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    rules = []
    for item in data.get("intents", []):
        rules.append(IntentRule(name=item["name"], pattern=re.compile(item["pattern"], re.IGNORECASE)))


@app.on_event("startup")
async def start():
    load_rules()

@app.post("/reload")
async def reload_rules():
    load_rules()
    return {"status": "reloaded"}

# Support hot reload via SIGHUP
def _on_sighup(signum, frame):
    try:
        load_rules()
        print("intentd: rules reloaded via SIGHUP")
    except Exception as e:
        print(f"intentd: reload error: {e}")

signal.signal(signal.SIGHUP, _on_sighup)

@app.post("/detect", response_model=IntentOut)
async def detect(text: TextIn):
    for rule in rules:
        m = rule.pattern.search(text.text)
        if m:
            slots = {k: v for k, v in m.groupdict().items() if v is not None}
            return IntentOut(intent=rule.name, slots=slots)
    return IntentOut(intent=None, slots={})


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=PORT)
