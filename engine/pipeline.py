import zipfile
from pathlib import Path

from engine import placeholders
from engine.detect import ner, rules
from engine.formats import docx, text
from engine.restore import restore

FORMATS = {".txt": text, ".docx": docx}


def redact_edits(value, mapping):
    found = rules.detect(value)
    masked = value
    for e in found:
        masked = masked[: e.start] + " " * (e.end - e.start) + masked[e.end :]
    pairs = placeholders.assign(placeholders.resolve(found + ner.detect(masked)), mapping)
    return [(e.start, e.end, placeholder, "placeholder") for e, placeholder in pairs]


def extract(path):
    return FORMATS[Path(path).suffix.lower()].extract(path)


def redact_file(src, dst, mapping):
    FORMATS[Path(src).suffix.lower()].transform(src, dst, lambda value: redact_edits(value, mapping), redact=True)

    if zipfile.is_zipfile(dst):
        with zipfile.ZipFile(dst) as z:
            raw = "".join(z.read(name).decode("utf-8", "ignore") for name in z.namelist() if name.endswith((".xml", ".rels")))
    else:
        raw = text.read(dst)[0]
    return [x["placeholder"] for x in mapping["entities"] if any(v in raw for v in x["variants"])]


def restore_file(src, dst, mapping):
    unresolved = []

    def make_edits(value):
        edits, missing = restore(value, mapping)
        unresolved.extend(p for p in missing if p not in unresolved)
        return edits

    FORMATS[Path(src).suffix.lower()].transform(src, dst, make_edits)
    return unresolved
