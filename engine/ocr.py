import hashlib
import multiprocessing
import os
import re
from collections import OrderedDict
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pymupdf

MODELS = Path(__file__).parent / "tessdata"
LANGUAGES = "rus+eng"
DPI = 300
WORKERS = max(1, min(4, (os.cpu_count() or 2) // 2))
KEPT_PAGES = 200
COLUMN_GAP = 1.4
PARAGRAPH_GAP = 1.5
SIDEWAYS = 1.3
LEGIBLE_SHARE = 0.5
LEGIBLE = re.compile(r"\W*(?:[А-ЯЁа-яё]{4,}|[A-Za-z]{4,})\W*")

CYRILLIC = re.compile(r"[А-Яа-яЁё]")
LOOKALIKES = str.maketrans("ABCEHKMOPTXYaceopxy", "АВСЕНКМОРТХУасеорху")
INITIALS = re.compile(r"[ABCEHKMOPTXY]\.(?:[ABCEHKMOPTXY]\.?)?\W*")
MISREAD_OOO = re.compile(r"[ОOо0]{2,3}|200")

os.environ.setdefault("OMP_THREAD_LIMIT", "1")

_cache = OrderedDict()


class Scanned(str):
    pass


@dataclass(frozen=True)
class Word:
    text: str
    box: tuple
    row: int


def _words(pixels):
    height, width = pixels.shape
    # PyMuPDF finds no words in a gray picture, so it has to be RGB.
    gray = pymupdf.Pixmap(pymupdf.csGRAY, width, height, pixels.tobytes(), False)
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, gray)
    pixmap.set_dpi(DPI, DPI)
    data = pixmap.pdfocr_tobytes(language=LANGUAGES, tessdata=str(MODELS))
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        return [(w[4], w[:4]) for w in doc[0].get_text("words", sort=False)]


def _legible(words):
    return sum(bool(LEGIBLE.fullmatch(text)) for text, _ in words) / max(1, len(words))


def _sideways(pixels):
    ink = pixels < 128
    rows, columns = (np.abs(np.diff(ink.mean(axis=axis))).mean() for axis in (1, 0))
    return columns > rows * SIDEWAYS


def _recognize(page):
    width, height, samples = page
    pixels = np.frombuffer(samples, np.uint8).reshape(height, width)
    turns = (270, 90, 0, 180) if _sideways(pixels) else (0, 180, 270, 90)
    best = None
    for turn in turns:
        words = _words(np.rot90(pixels, -turn // 90))
        if best is None or _legible(words) > _legible(best[1]):
            best = turn, words
        if _legible(words) >= LEGIBLE_SHARE:
            break
    return best


def _recognize_all(pages):
    if len(pages) > 1 and WORKERS > 1:
        try:
            context = multiprocessing.get_context("spawn")
            with ProcessPoolExecutor(min(WORKERS, len(pages)), mp_context=context) as pool:
                return list(pool.map(_recognize, pages))
        except (BrokenProcessPool, OSError):
            pass
    return [_recognize(page) for page in pages]


def _clean(words):
    cleaned = []
    for i, (text, box) in enumerate(words):
        if "@" not in text:
            before = words[i - 1][0] if i else ""
            after = words[i + 1][0] if i + 1 < len(words) else ""
            if CYRILLIC.search(text) or INITIALS.fullmatch(text) and CYRILLIC.search(before):
                text = text.translate(LOOKALIKES)
            if MISREAD_OOO.fullmatch(text) and after[:1] in tuple("«\"“„"):
                text = "ООО"
        cleaned.append((text, box))
    return cleaned


def _height(box):
    return box[3] - box[1]


def _overlap(a, b, axis):
    return min(a[axis + 2], b[axis + 2]) - max(a[axis], b[axis])


def _segments(words):
    segments, row = [], 0
    for text, box in words:
        previous = segments[-1][-1].box if segments else None
        if previous:
            height = min(_height(previous), _height(box))
            same_row = box[0] > previous[0] and _overlap(previous, box, 1) > height / 2
            if same_row and box[0] - previous[2] <= COLUMN_GAP * height:
                segments[-1].append(Word(text, box, row))
                continue
            row += not same_row
        segments.append([Word(text, box, row)])
    return segments


def _blocks(words):
    blocks, active = [], []
    segments = _segments(words)
    for row in dict.fromkeys(s[0].row for s in segments):
        current = [s for s in segments if s[0].row == row]
        following = []
        for segment in current:
            box = (segment[0].box[0], segment[0].box[1], segment[-1].box[2], segment[0].box[3])
            above = [
                (last, block)
                for last, block in active
                if _overlap(last, box, 0) > 0 and box[1] - last[3] <= PARAGRAPH_GAP * _height(box)
            ]
            shared = len(above) == 1 and not any(block is above[0][1] for _, block in following)
            block = above[0][1] if shared else []
            if not shared:
                blocks.append(block)
            block.append(segment)
            following.append((box, block))
        kept = [(last, b) for last, b in active if all(_overlap(last, box, 0) <= 0 for box, _ in following)]
        active = kept + following
    return blocks


def _layout(words):
    found = []
    for block in _blocks(_clean(words)):
        text, spans = "", []
        for segment in block:
            text += "\n" if text else ""
            for i, word in enumerate(segment):
                text += " " if i else ""
                spans.append((len(text), len(text) + len(word.text), word))
                text += word.text
        found.append((Scanned(text), spans))
    return found


def read(pages):
    images, keys = {}, []
    for page in pages:
        pixmap = page.get_pixmap(dpi=DPI, colorspace=pymupdf.csGRAY, alpha=False)
        key = hashlib.sha256(b"%d " % pixmap.width + pixmap.samples).digest()
        keys.append(key)
        if key not in _cache:
            images[key] = (pixmap.width, pixmap.height, pixmap.samples)
    for key, (turn, words) in zip(images, _recognize_all(list(images.values()))):
        _cache[key] = turn, _layout(words)
    result = []
    for key in keys:
        _cache.move_to_end(key)
        result.append(_cache[key])
    while len(_cache) > KEPT_PAGES:
        _cache.popitem(last=False)
    return result
