import base64
import io
import json
import os
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

import webview
from webview.dom import DOMEventHandler, _dnd_state

from engine import mapping
from engine.detect import ner
from engine.edits import apply, split
from engine.formats import pdf, text
from engine.pipeline import FORMATS, extract, images, redact_edits, redact_file, restore_file
from engine.restore import restore

DOCUMENT_TYPES = ("Documents (*.txt;*.docx;*.pdf)",)
MAP_TYPES = ("Maps (*.json)",)
PLACEHOLDER_MARK = (0.91, 0.92, 0.99)
RESTORED_MARK = (0.89, 0.96, 0.91)
UNRESOLVED_MARK = (0.99, 0.93, 0.85)
DATA_DIR = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
MAPS_DIR = Path(DATA_DIR) / "PrivacyInspector" / "maps"


class Api:
    def __init__(self):
        self._window = None
        self._mapping = mapping.new()
        self._sources = {"redact": None, "restore": None}

    def redact(self, value):
        self._mapping = mapping.new()
        edits = redact_edits(value, self._mapping)
        return {"text": apply(value, edits), "entities": self._mapping["entities"]}

    def restore(self, value):
        src = self._sources["restore"]
        self._pick_map(value, Path(src).name if src else None)
        edits, unresolved = restore(value, self._mapping)
        return {"parts": split(value, edits), "unresolved": unresolved, **self._map_info()}

    def open_file(self, kind, path=None):
        if path is None:
            paths = self._window.create_file_dialog(webview.FileDialog.OPEN, file_types=DOCUMENT_TYPES)
            if not paths:
                return None
            path = paths[0]
        if Path(path).suffix.lower() not in FORMATS:
            return {"error": f"{Path(path).name} is not a .txt, .docx or .pdf file"}
        self._sources[kind] = path
        return {"text": extract(path), "docx": Path(path).suffix.lower() != ".txt"}

    def render(self, kind):
        src = self._sources[kind]
        buffer = io.BytesIO()
        if kind == "redact":
            self._mapping = mapping.new()
            result = {"leaks": redact_file(src, buffer, self._mapping), "images": images(src), "entities": self._mapping["entities"]}
        else:
            self._pick_map(extract(src), Path(src).name)
            result = {
                "unresolved": restore_file(src, buffer, self._mapping),
                "values": [x["value"] for x in self._mapping["entities"]],
                **self._map_info(),
            }
        original = Path(src).read_bytes()
        if Path(src).suffix.lower() != ".pdf":
            result["original"] = base64.b64encode(original).decode()
            result["result"] = base64.b64encode(buffer.getvalue()).decode()
            return result
        tokens = [x["placeholder"] for x in self._mapping["entities"]]
        if kind == "redact":
            result["original"] = pdf.preview(original, [])
            result["result"] = pdf.preview(buffer.getvalue(), [(tokens, PLACEHOLDER_MARK)])
        else:
            result["original"] = pdf.preview(original, [(tokens, PLACEHOLDER_MARK)])
            result["result"] = pdf.preview(buffer.getvalue(), [(result["values"], RESTORED_MARK), (result["unresolved"], UNRESOLVED_MARK)])
        return result

    def close_file(self, kind):
        self._sources[kind] = None

    def load_map(self, path=None):
        if path is None:
            paths = self._window.create_file_dialog(
                webview.FileDialog.OPEN,
                directory=str(MAPS_DIR) if MAPS_DIR.is_dir() else "",
                file_types=MAP_TYPES,
            )
            if not paths:
                return None
            path = paths[0]
        try:
            loaded = mapping.load(path)
            count = len(loaded["entities"])
        except (ValueError, KeyError, TypeError):
            return {"error": f"{Path(path).name} is not a PrivacyInspector map"}
        loaded.setdefault("document", Path(path).name)
        self._mapping = loaded
        return {"count": count}

    def save_redacted(self, value):
        src = self._sources["redact"]
        dst = self._ask_save(src, "redacted")
        if not dst:
            return None

        self._mapping = mapping.new()
        if src:
            leaks = redact_file(src, dst, self._mapping)
        else:
            text.write(dst, apply(value, redact_edits(value, self._mapping)))
            leaks = []

        self._mapping["document"] = Path(dst).name
        MAPS_DIR.mkdir(parents=True, exist_ok=True)
        mapping.save(MAPS_DIR / f"{Path(dst).stem}-{datetime.now():%Y%m%d-%H%M%S}.map.json", self._mapping)
        return {"output": dst, "leaks": leaks, "images": images(src) if src else 0, "entities": self._mapping["entities"]}

    def save_restored(self, value):
        src = self._sources["restore"]
        dst = self._ask_save(src, "restored")
        if not dst:
            return None

        if src:
            unresolved = restore_file(src, dst, self._mapping)
        else:
            edits, unresolved = restore(value, self._mapping)
            text.write(dst, apply(value, edits))
        return {"output": dst, "unresolved": unresolved}

    def _map_info(self):
        return {"known": len(self._mapping["entities"]), "map": self._mapping.get("document")}

    def _pick_map(self, value, name=None):
        def score(candidate):
            edits, _ = restore(value, candidate)
            return (name is not None and candidate.get("document") == name, sum(kind == "restored" for *_, kind in edits))

        best = score(self._mapping)
        if best[0] or not MAPS_DIR.is_dir() or (name is None and not restore(value, self._mapping)[1]):
            return
        for path in sorted(MAPS_DIR.glob("*.map.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                candidate = mapping.load(path)
                result = score(candidate)
            except (ValueError, KeyError, TypeError):
                continue
            if result > best:
                best, self._mapping = result, candidate

    def _listen_for_drops(self):
        self._window.dom.document.events.drop += DOMEventHandler(self._dropped, prevent_default=True)

    def _dropped(self, event):
        paths = [f["pywebviewFullPath"] for f in event["dataTransfer"].get("files", []) if "pywebviewFullPath" in f]
        if not paths and _dnd_state["paths"]:
            path = _dnd_state["paths"][-1][1]
            paths = [path if Path(path).exists() else unquote(path)]
        _dnd_state["paths"].clear()
        if paths:
            self._window.evaluate_js(f"fileDropped({json.dumps(paths[0])})")

    def _ask_save(self, src, suffix):
        stem = Path(src).stem.removesuffix(".redacted") if src and suffix == "restored" else "document"
        name = f"{stem}.{suffix}{Path(src).suffix if src else '.txt'}"
        result = self._window.create_file_dialog(
            webview.FileDialog.SAVE,
            directory=str(Path(src).parent) if src else "",
            save_filename=name,
        )
        if isinstance(result, (list, tuple)):
            result = result[0] if result else None
        return result


if __name__ == "__main__":
    api = Api()
    url = (Path(__file__).parent / "index.html").resolve().as_uri()
    api._window = webview.create_window("PrivacyInspector", url=url, js_api=api, width=1200, height=760, min_size=(800, 500))
    api._window.events.loaded += api._listen_for_drops
    webview.start(ner.load)
