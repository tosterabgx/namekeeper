from pathlib import Path

import webview

from engine import mapping
from engine.edits import apply, split
from engine.formats import text
from engine.pipeline import extract, redact_edits, redact_file, restore_file
from engine.restore import restore

DOCUMENT_TYPES = ("Documents (*.txt;*.docx)",)
MAP_TYPES = ("Maps (*.json)",)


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
        edits, unresolved = restore(value, self._mapping)
        return {"parts": split(value, edits), "unresolved": unresolved, "known": len(self._mapping["entities"])}

    def open_file(self, kind):
        paths = self._window.create_file_dialog(webview.FileDialog.OPEN, file_types=DOCUMENT_TYPES)
        if not paths:
            return None
        self._sources[kind] = paths[0]
        return {"name": Path(paths[0]).name, "text": extract(paths[0])}

    def close_file(self, kind):
        self._sources[kind] = None

    def load_map(self):
        paths = self._window.create_file_dialog(webview.FileDialog.OPEN, file_types=MAP_TYPES)
        if not paths:
            return None
        self._mapping = mapping.load(paths[0])
        return {"name": Path(paths[0]).name, "count": len(self._mapping["entities"])}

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

        map_path = Path(dst).with_name(f"{Path(src or dst).stem}.map.json")
        mapping.save(map_path, self._mapping)
        return {"output": dst, "map": str(map_path), "leaks": leaks, "entities": self._mapping["entities"]}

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

    def _ask_save(self, src, suffix):
        name = f"{Path(src).stem}.{suffix}{Path(src).suffix}" if src else f"{suffix}.txt"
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
    webview.start()
