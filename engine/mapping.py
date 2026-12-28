import json
import os
from pathlib import Path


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
    with open(temporary, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(temporary, path)
