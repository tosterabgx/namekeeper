import json
import os
from pathlib import Path

DATA_DIR = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
VAULT = Path(DATA_DIR) / "PrivacyInspector" / "vault.json"


def new():
    return {"version": 1, "entities": []}


def load(path):
    if not Path(path).is_file():
        return new()
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(path).with_suffix(".tmp")
    with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(temporary, path)
