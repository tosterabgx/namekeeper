import io
import zipfile
from pathlib import Path

from lxml import etree

from engine import placeholders
from engine.detect import ner, rules
from engine.formats import docx, pdf, text
from engine.restore import restore

FORMATS = {".txt": text, ".docx": docx, ".pdf": pdf}


def detect(value):
    found = rules.detect(value)
    masked = value
    for e in found:
        masked = masked[: e.start] + " " * (e.end - e.start) + masked[e.end :]
    return placeholders.resolve(found + ner.detect(masked))


def redactor(values, mapping):
    for value in values:
        placeholders.assign(detect(value), mapping)
    return placeholders.matcher(mapping)


def redact_edits(value, mapping):
    return redactor([value], mapping)(value)


def extract(path):
    return FORMATS[Path(path).suffix.lower()].extract(path)


def images(path):
    return FORMATS[Path(path).suffix.lower()].images(path)


def segments(fmt, path):
    found = []
    fmt.transform(path, io.BytesIO(), lambda value: found.append(value) or [], redact=True)
    return found


def redact_file(src, dst, mapping):
    fmt = FORMATS[Path(src).suffix.lower()]
    fmt.transform(src, dst, redactor(segments(fmt, src), mapping), redact=True)

    values = segments(fmt, dst)
    if zipfile.is_zipfile(dst):
        with zipfile.ZipFile(dst) as z:
            for name in z.namelist():
                if name.endswith(".xml"):
                    values.extend(etree.fromstring(z.read(name), docx.PARSER).itertext())
    found = placeholders.matcher(mapping)("\n".join(values))
    return list(dict.fromkeys(placeholder for _, _, placeholder, _ in found))


def restore_file(src, dst, mapping):
    unresolved = []

    def make_edits(value):
        edits, missing = restore(value, mapping)
        unresolved.extend(p for p in missing if p not in unresolved)
        return edits

    FORMATS[Path(src).suffix.lower()].transform(src, dst, make_edits)
    return unresolved
