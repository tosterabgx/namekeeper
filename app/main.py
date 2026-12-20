from pathlib import Path

import webview

from engine import mapping, placeholders
from engine.detect.rules import detect


class Api:
    def redact(self, text):
        m = mapping.new()
        pairs = placeholders.assign(placeholders.resolve(detect(text)), m)
        return {"text": placeholders.apply(text, pairs), "entities": m["entities"]}


if __name__ == "__main__":
    url = (Path(__file__).parent / "index.html").resolve().as_uri()
    webview.create_window("PrivacyInspector", url=url, js_api=Api(), width=1200, height=760, min_size=(800, 500))
    webview.start()
