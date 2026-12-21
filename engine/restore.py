import re

from engine.placeholders import PRIORITY

PATTERN = re.compile(
    r"[<\[{]\s*([A-Za-z]+(?:[ _-][A-Za-z]+)*)[\s_-]*(\d+)\s*[>\]}]"
    r"|\b([A-Z]+(?:_[A-Z]+)*)_(\d+)\b"
)


def restore(text, mapping):
    values = {x["placeholder"]: x["value"] for x in mapping["entities"]}
    edits, unresolved = [], []

    for m in PATTERN.finditer(text):
        kind = re.sub(r"[ -]", "_", m.group(1) or m.group(3)).upper()
        placeholder = f"<{kind}_{m.group(2) or m.group(4)}>"
        value = values.get(placeholder)
        if value is not None:
            edits.append((m.start(), m.end(), value, "restored"))
        elif kind in PRIORITY:
            edits.append((m.start(), m.end(), m.group(0), "unresolved"))
            if placeholder not in unresolved:
                unresolved.append(placeholder)

    return edits, unresolved
