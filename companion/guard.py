import filecmp
import io
import os
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from engine import mapping, placeholders
from engine.detect import ner
from engine.edits import apply, split
from engine.pipeline import FORMATS, detect, extract, images, redact_file, scans
from engine.restore import PATTERN, restore

LABELS = {
    "PERSON": "Name",
    "LOCATION": "Place",
    "ORG": "Company",
    "ADDRESS": "Address",
    "EMAIL": "Email",
    "PHONE": "Phone",
    "CARD": "Card",
    "IBAN": "IBAN",
    "INN": "INN",
    "SNILS": "SNILS",
    "KPP": "KPP",
    "ACCOUNT": "Bank account",
    "BIK": "BIK",
    "OGRN": "OGRN",
    "SSN": "SSN",
    "PASSPORT_RU": "Passport",
}


@dataclass(frozen=True)
class Finding:
    type: str
    key: str
    value: str

    @property
    def label(self):
        return LABELS.get(self.type, self.type.title())

    @property
    def id(self):
        return self.type, self.key


@dataclass(frozen=True)
class Copy:
    path: Path
    count: int
    left: int
    images: int
    scans: int


def readable(path):
    return Path(path).suffix.lower() in FORMATS


def locate(name, start=None, limit=5):
    wanted, found = unicodedata.normalize("NFC", name), []
    end = time.monotonic() + limit
    for folder, folders, files in os.walk(start or Path.home()):
        if time.monotonic() > end:
            return []
        folders[:] = [f for f in folders if not f.startswith(".") and f not in ("node_modules", "__pycache__")]
        found += [Path(folder, f) for f in files if unicodedata.normalize("NFC", f) == wanted]
    different = []
    for path in found:
        try:
            if not any(filecmp.cmp(path, other, shallow=False) for other in different):
                different.append(path)
        except OSError:
            continue
    return [str(path) for path in different]


def new_file(folder, suffix):
    folder.mkdir(parents=True, exist_ok=True)
    number = 1
    while True:
        try:
            return open(folder / f"document{f'-{number}' if number > 1 else ''}.redacted{suffix}", "xb")
        except FileExistsError:
            number += 1


class Guard:
    def __init__(self, vault=mapping.VAULT):
        self.vault = vault
        self.ignored = set()

    def load(self):
        ner.load()

    def check(self, text):
        found = {}
        for e in sorted(detect(text), key=lambda e: e.start):
            finding = Finding(e.type, placeholders.normalize(e), e.value)
            if finding.id not in self.ignored:
                found.setdefault(finding.id, finding)
        return list(found.values())

    def anonymize(self, text, findings):
        wanted = {f.id for f in findings}
        entities = detect(text)
        chosen = [e for e in entities if (e.type, placeholders.normalize(e)) in wanted]
        kept = [(e.start, e.end) for e in entities if (e.type, placeholders.normalize(e)) not in wanted]
        vault, scope = mapping.load(self.vault), []
        edits = [(e.start, e.end, p, "placeholder") for e, p in placeholders.assign(chosen, vault, scope)]
        edits += [x for x in placeholders.matcher(scope)(text) if not any(x[0] < end and x[1] > start for start, end in kept)]
        mapping.save(self.vault, vault)
        taken = []
        for edit in sorted(edits, key=lambda x: (x[0] - x[1], x[0])):
            if all(edit[1] <= x[0] or edit[0] >= x[1] for x in taken):
                taken.append(edit)
        return apply(text, taken)

    def anonymize_file(self, path):
        path = Path(path)
        if not extract(path).strip():
            raise ValueError("no text")
        vault, buffer = mapping.load(self.vault), io.BytesIO()
        scope, left = redact_file(path, buffer, vault)
        mapping.save(self.vault, vault)
        try:
            out = new_file(path.parent, path.suffix.lower())
        except OSError:
            out = new_file(self.vault.parent / "files", path.suffix.lower())
        with out:
            out.write(buffer.getvalue())
        return Copy(Path(out.name), len(scope), len(left), images(path), scans(path))

    def restore(self, text):
        return split(text, restore(text, mapping.load(self.vault))[0])

    def has_known(self, blocks):
        if not any(PATTERN.search(b) for b in blocks):
            return False
        vault = mapping.load(self.vault)
        return any(kind == "restored" for b in blocks for *_, kind in restore(b, vault)[0])
