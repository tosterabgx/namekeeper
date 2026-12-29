import codecs
from pathlib import Path

from engine.edits import apply


def read(path):
    data = path.getvalue() if hasattr(path, "getvalue") else Path(path).read_bytes()
    if data.startswith(codecs.BOM_UTF8):
        return data[len(codecs.BOM_UTF8) :].decode("utf-8"), "utf-8-sig"
    for encoding in ("utf-8", "cp1251"):
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            pass
    return data.decode("latin-1"), "latin-1"


def write(path, text, encoding="utf-8"):
    data = text.encode(encoding)
    if hasattr(path, "write"):
        path.write(data)
    else:
        Path(path).write_bytes(data)


def images(path):
    return 0


def extract(path):
    return read(path)[0]


def transform(src, dst, make_edits, redact=False):
    text, encoding = read(src)
    write(dst, apply(text, make_edits(text)), encoding)
