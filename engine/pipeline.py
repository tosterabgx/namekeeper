import io
import zipfile
from pathlib import Path

from lxml import etree

from engine import placeholders
from engine.detect import ner, rules
from engine.formats import docx, pdf, text
from engine.ocr import Scanned
from engine.restore import restore

FORMATS = {".txt": text, ".docx": docx, ".pdf": pdf}


def detect(value):
    found = rules.detect(value)
    if isinstance(value, Scanned):
        found += rules.detect_misread(value)
    masked = value
    for e in found:
        masked = masked[: e.start] + " " * (e.end - e.start) + masked[e.end :]
    return placeholders.resolve(found + ner.detect(masked))


def redactor(values, mapping):
    scope = []
    for value in values:
        placeholders.assign(detect(value), mapping, scope, isinstance(value, Scanned))
    return placeholders.matcher(scope), scope


def redact_edits(value, mapping):
    make_edits, scope = redactor([value], mapping)
    return make_edits(value), scope


def extract(path):
    return FORMATS[Path(path).suffix.lower()].extract(path)


def images(path):
    return FORMATS[Path(path).suffix.lower()].images(path)


def scans(path):
    return pdf.scans(path) if Path(path).suffix.lower() == ".pdf" else 0


def segments(fmt, path):
    found = []
    fmt.transform(path, None if fmt is pdf else io.BytesIO(), lambda value: found.append(value) or [], redact=True)
    return found


def redact_file(src, dst, mapping):
    fmt = FORMATS[Path(src).suffix.lower()]
    make_edits, scope = redactor(segments(fmt, src), mapping)
    fmt.transform(src, dst, make_edits, redact=True)

    values = segments(fmt, dst)
    if zipfile.is_zipfile(dst):
        with zipfile.ZipFile(dst) as z:
            for name in z.namelist():
                if name.endswith(".xml"):
                    values.extend(etree.fromstring(z.read(name), docx.PARSER).itertext())
    result = "\n".join(values)
    found = [placeholder for _, _, placeholder, _ in placeholders.matcher(scope)(result)]
    found += [x["placeholder"] for x in scope if any(len(v) >= placeholders.STEM and v in result for v in x["variants"])]
    return scope, list(dict.fromkeys(found))


def restore_file(src, dst, mapping):
    restored, unresolved = {}, []

    def make_edits(value):
        edits, missing = restore(value, mapping)
        restored.update((value[start:end], result) for start, end, result, kind in edits if kind == "restored")
        unresolved.extend(p for p in missing if p not in unresolved)
        return edits

    FORMATS[Path(src).suffix.lower()].transform(src, dst, make_edits)
    return restored, unresolved
