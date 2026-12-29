import multiprocessing

multiprocessing.freeze_support()  # must run before the other imports

import base64
import copy
import io
import json
from pathlib import Path
from urllib.parse import unquote

import webview
from webview.dom import DOMEventHandler, _dnd_state

from engine import mapping
from engine.detect import ner
from engine.edits import apply, split
from engine.formats import pdf, text
from engine.mapping import VAULT
from engine.pipeline import FORMATS, extract, images, redact_edits, redact_file, restore_file, scans
from engine.restore import restore

DOCUMENT_TYPES = ("Documents (*.txt;*.docx;*.pdf)",)
PLACEHOLDER_MARK = (0.91, 0.92, 0.99)
RESTORED_MARK = (0.89, 0.96, 0.91)
UNRESOLVED_MARK = (0.99, 0.93, 0.85)


class Api:
    def __init__(self):
        self._window = None
        self._vault = mapping.load(VAULT)
        self._sources = {"redact": None, "restore": None}

    def redact(self, value):
        edits, scope = redact_edits(value, copy.deepcopy(self._vault))
        return {"text": apply(value, edits), "entities": scope}

    def restore(self, value):
        self._vault = mapping.load(VAULT)
        edits, unresolved = restore(value, self._vault)
        return {"parts": split(value, edits), "unresolved": unresolved}

    def open_file(self, kind, path=None):
        if path is None:
            paths = self._window.create_file_dialog(webview.FileDialog.OPEN, file_types=DOCUMENT_TYPES)
            if not paths:
                return None
            path = paths[0]
        if Path(path).suffix.lower() not in FORMATS:
            return {"error": f"{Path(path).name} is not a .txt, .docx or .pdf file"}
        self._window.evaluate_js("void fileReading()")
        value = extract(path) if kind == "redact" or Path(path).suffix.lower() != ".pdf" else ""
        if kind == "redact" and Path(path).suffix.lower() == ".pdf" and not value.strip():
            return {"error": f"No text was found in {Path(path).name}, so it can't be anonymized"}
        self._sources[kind] = path
        return {"text": value, "docx": Path(path).suffix.lower() != ".txt"}

    def render(self, kind):
        src = self._sources[kind]
        buffer = io.BytesIO()
        if kind == "redact":
            scope, leaks = redact_file(src, buffer, copy.deepcopy(self._vault))
            result = {"leaks": leaks, "images": images(src), "scans": scans(src), "entities": scope}
        else:
            self._vault = mapping.load(VAULT)
            restored, unresolved = restore_file(src, buffer, self._vault)
            result = {"unresolved": unresolved, "values": list(restored.values())}
        original = Path(src).read_bytes()
        if Path(src).suffix.lower() != ".pdf":
            result["original"] = base64.b64encode(original).decode()
            result["result"] = base64.b64encode(buffer.getvalue()).decode()
            return result
        if kind == "redact":
            result["original"] = pdf.preview(original, [])
            result["result"] = pdf.preview(buffer.getvalue(), [([x["placeholder"] for x in scope], PLACEHOLDER_MARK)])
        else:
            result["original"] = pdf.preview(original, [(list(restored), PLACEHOLDER_MARK)])
            result["result"] = pdf.preview(buffer.getvalue(), [(result["values"], RESTORED_MARK), (unresolved, UNRESOLVED_MARK)])
        return result

    def close_file(self, kind):
        self._sources[kind] = None

    def save_redacted(self, value):
        src = self._sources["redact"]
        dst = self._ask_save(src, "redacted")
        if not dst:
            return None

        self._vault = mapping.load(VAULT)
        if src:
            scope, leaks = redact_file(src, dst, self._vault)
        else:
            edits, scope = redact_edits(value, self._vault)
            text.write(dst, apply(value, edits))
            leaks = []
        mapping.save(VAULT, self._vault)
        return {"output": dst, "leaks": leaks, "images": images(src) if src else 0, "scans": scans(src) if src else 0, "entities": scope}

    def save_restored(self, value):
        src = self._sources["restore"]
        dst = self._ask_save(src, "restored")
        if not dst:
            return None

        if src:
            unresolved = restore_file(src, dst, self._vault)[1]
        else:
            edits, unresolved = restore(value, self._vault)
            text.write(dst, apply(value, edits))
        return {"output": dst, "unresolved": unresolved}

    def _listen_for_drops(self):
        self._window.dom.document.events.drop += DOMEventHandler(self._dropped, prevent_default=True)
        gui = webview.guilib
        if gui and gui.__name__ == "webview.platforms.gtk":
            view = gui.BrowserView.instances[self._window.uid].webview
            gui.glib.idle_add(lambda: view.connect("drag-data-received", self._dragged) and False)

    def _dragged(self, widget, context, x, y, data, info, time):
        paths = [webview.guilib.Gio.File.new_for_uri(uri).get_path() for uri in data.get_uris() or []]
        _dnd_state["paths"] += [(Path(path).name, path) for path in paths if path]
        return False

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
    api._window = webview.create_window("namekeeper", url=url, js_api=api, width=1200, height=760, min_size=(800, 500))
    api._window.events.loaded += api._listen_for_drops
    webview.start(ner.load)
