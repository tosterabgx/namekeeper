import json
import re
from functools import cache

import numpy as np
import pymupdf

from engine.edits import apply

DPI = 200
ZOOM = DPI / 72
QUALITY = 85
KEY = "NamekeeperLayout"
DARK = 140
ABOVE, BELOW = 0.95, 0.32
TIGHTEST, LOOSEST = 0.8, 1.7
CONDENSED = (1, 0.92, 0.85, 0.78)
SAMPLES = 40
CELL = 4
TINT, HALO = 7, 1.5
DESCENDS = re.compile(r"[рруфцщдДЦЩQgjpqy,;()\[\]{}/|@_\"“”„'*^~=+<>:.\-–—]")
NEW_ITEM = re.compile(r"(?:\d+(?:\.\d+)*[.)]|\d+(?:\.\d+)+|[-•–—*])\S*")
FAMILIES = {"serif": "timesnewroman", "sans": "arial"}


@cache
def _widths(font, text):
    return font.text_length(text, fontsize=1)


def _runs(dark, length, axis):
    dark = np.moveaxis(dark, axis, 0)
    if len(dark) <= length:
        return np.zeros_like(np.moveaxis(dark, 0, axis))
    total = np.concatenate([np.zeros((1, dark.shape[1]), np.int32), np.cumsum(dark, axis=0, dtype=np.int32)])
    full = (total[length:] - total[:-length]) >= length * 0.97
    count = np.concatenate([np.zeros((1, dark.shape[1]), np.int32), np.cumsum(full, axis=0, dtype=np.int32)])
    ends = np.arange(len(dark))
    found = count[np.minimum(ends + 1, len(full))] - count[np.maximum(ends - length + 1, 0)] > 0
    return np.moveaxis(found & dark, 0, axis)


def _near(mask, length, axis):
    mask = np.moveaxis(mask, axis, 0)
    total = np.concatenate([np.zeros((1, mask.shape[1]), np.int32), np.cumsum(mask, axis=0, dtype=np.int32)])
    ends = np.arange(len(mask))
    count = total[np.minimum(ends + length, len(mask))] - total[np.maximum(ends - length, 0)]
    return np.moveaxis(count > 0.8 * length, 0, axis)


def _thicken(mask, axis):
    return mask | np.roll(mask, 1, axis) | np.roll(mask, -1, axis)


def _grow(mask, by=1):
    for _ in range(by):
        wide = mask.copy()
        wide[1:] |= mask[:-1]
        wide[:-1] |= mask[1:]
        wide[:, 1:] |= mask[:, :-1]
        wide[:, :-1] |= mask[:, 1:]
        mask = wide
    return mask


def _tight(ink):
    rows, columns = np.flatnonzero(ink.any(axis=1)), np.flatnonzero(ink.any(axis=0))
    return (columns[0], rows[0], columns[-1] + 1, rows[-1] + 1) if len(rows) else None


def pixels(page):
    pixmap = page.get_pixmap(dpi=DPI, colorspace=pymupdf.csRGB, alpha=False)
    return np.frombuffer(pixmap.samples, np.uint8).reshape(pixmap.height, pixmap.width, 3).copy()


def _paper(image):
    bright = image[::7, ::7].reshape(-1, 3)
    return np.median(bright[bright.min(axis=1) >= np.median(bright.min(axis=1))], axis=0)


def _groups(cells):
    left = set(zip(*(axis.tolist() for axis in np.nonzero(cells))))
    while left:
        group, queue = [], [left.pop()]
        while queue:
            y, x = queue.pop()
            group.append((y, x))
            for near in [(y + dy, x + dx) for dy in range(-3, 4) for dx in range(-3, 4)]:
                if near in left:
                    left.remove(near)
                    queue.append(near)
        yield np.array(group)


def _channels(image):
    red, green, blue = image[..., 0], image[..., 1], image[..., 2]
    return np.minimum(np.minimum(red, green), blue), np.maximum(np.maximum(red, green), blue)


def _cells(values, how=np.mean):
    height, width = (n // CELL for n in values.shape[:2])
    blocks = values[: height * CELL, : width * CELL].reshape(height, CELL, width, CELL, *values.shape[2:])
    return how(blocks, axis=(1, 3))


def _remove_ink(image, paper, boxes, lines):
    low, high = _channels(image)
    even = _cells(image.astype(np.float32)) * (255 / np.maximum(paper, 1))
    tint = even.max(axis=2) - even.min(axis=2)
    typed = np.zeros(low.shape, bool)
    for x0, y0, x1, y1 in boxes:
        typed[max(0, int(y0)) : int(y1) + 1, max(0, int(x0)) : int(x1) + 1] = True
    typed_ink = typed & (low < DARK)
    printed = _cells(typed_ink, np.sum) > 0
    noise = float(np.percentile(tint[printed], 75)) if printed.any() else 0
    warm = tint > noise + TINT
    if warm.sum() < 20:
        return []
    tinted = np.zeros(low.shape, bool)
    tinted[: warm.shape[0] * CELL, : warm.shape[1] * CELL] = np.kron(warm, np.ones((CELL, CELL), bool))
    words = np.zeros(low.shape, bool)
    for x0, y0, x1, y1 in boxes:
        view = np.s_[max(0, int(y0)) : int(y1) + 1, max(0, int(x0)) : int(x1) + 1]
        ink = typed_ink[view]
        if ink.sum() and (ink & tinted[view]).sum() < 0.55 * ink.sum():
            words[view] |= ink
        else:
            words[view] |= ink & (high[view].astype(np.int16) - low[view] < noise + 6)
    words = _grow(words) & typed
    found = []
    for group in _groups(warm):
        (y0, x0), (y1, x1) = group.min(axis=0) * CELL, (group.max(axis=0) + 1) * CELL
        sides = sorted((y1 - y0, x1 - x0))
        if len(group) < 12 or sides[0] < 8 * ZOOM or sides[1] < 20 * ZOOM:
            continue
        shape = np.zeros_like(warm)
        shape[group[:, 0], group[:, 1]] = True
        if len(group) * CELL**2 > 0.8 * (y1 - y0) * (x1 - x0) or (shape & printed).sum() > 0.85 * len(group):
            continue
        top, left = max(0, y0 // CELL - 2), max(0, x0 // CELL - 2)
        part = np.s_[top : y1 // CELL + 2, left : x1 // CELL + 2]
        near = _grow(tint[part] > noise + HALO) | _grow(shape)[part]
        gone = np.kron(near, np.ones((CELL, CELL), bool))
        view = np.s_[top * CELL : top * CELL + gone.shape[0], left * CELL : left * CELL + gone.shape[1]]
        gone &= ~words[view] & ~lines[view]
        image[view][gone] = paper
        crossed = lines[view] & np.kron(near, np.ones((CELL, CELL), bool))
        image[view][crossed] = low[view][crossed][:, None]
        found.append((x0, y0, x1, y1))
    return found


class _Row:
    def __init__(self, words):
        self.words = words
        self.tokens = []
        self.solid = True
        self.x0, self.x1 = words[0].x0, words[-1].x1


class _Word:
    def __init__(self, text, box, row):
        self.text, self.row = text, row
        self.x0, self.y0, self.x1, self.y1 = box
        self.ink = None


class _Label:
    def __init__(self, text, words):
        self.text, self.words = text, words


class _Page:
    def __init__(self, image, blocks, font):
        self.image, self.font = image, font
        self.paper = _paper(image)
        self.fill = self.paper.round().astype(np.uint8)
        self.blocks = []
        for text, spans in blocks:
            rows = {}
            words = []
            for start, end, word in spans:
                item = _Word(word.text, [v * ZOOM for v in word.box], word.row)
                rows.setdefault(word.row, []).append(item)
                words.append((start, end, item))
            self.blocks.append((text, words, [_Row(row) for row in rows.values()]))
        self.rows = [row for *_, rows in self.blocks for row in rows]
        self.words = [word for row in self.rows for word in row.words]
        rough = float(np.median([w.y1 - w.y0 for w in self.words])) if self.words else 10 * ZOOM
        self.dark = self._dark()
        low, high = _channels(image)
        plain = self.dark & (high - low < 25)
        self.lines = np.zeros_like(plain)
        for length, axis in ((int(rough * 2), 0), (int(rough * 3), 1)):
            solid, printed = (_thicken(x, 1 - axis) for x in (self.dark, plain))
            self.lines |= _runs(solid, length, axis) & _near(printed, length, axis) & self.dark
        typed = [(w.x0, w.y0, w.x1, w.y1) for w in self.words if re.search(r"[^\W\d_]{4,}|\d{2,}|^[а-яё]\.$", w.text)]
        before = self.dark & ~self.lines
        self.removed = _remove_ink(image, self.paper, typed, self.lines)
        self.dark = self._dark()
        self._fit()
        for word in self.words:
            y, x = max(0, int(word.y0) - 1), max(0, int(word.x0) - 1)
            box = _tight((self.dark & ~self.lines)[y : int(word.y1) + 2, x : int(word.x1) + 2])
            word.ink = box and (box[0] + x, box[1] + y, box[2] + x, box[3] + y)
        self.before = before
        self._measure(rough)

    def _fit(self):
        ink = self.dark & ~self.lines
        for row in self.rows:
            edges = [row.words[0].x0 - 12, *((a.x1 + b.x0) / 2 for a, b in zip(row.words, row.words[1:])), row.words[-1].x1 + 12]
            for word, low, high in zip(row.words, edges, edges[1:]):
                low, high = max(0, int(low)), int(high) + 1
                filled = ink[max(0, int(word.y0)) : int(word.y1) + 1, low:high].any(axis=0)
                left, right = int(word.x0) - low, int(word.x1) - low
                if not filled[max(0, left) : right + 1].any():
                    continue
                while 0 < left < len(filled) and filled[left - 1 : left + 1].any():
                    left -= 1
                while 0 <= right < len(filled) - 1 and filled[right : right + 2].any():
                    right += 1
                word.x0, word.x1 = float(left + low), float(right + low)
            row.x0, row.x1 = row.words[0].x0, row.words[-1].x1

    def _dark(self):
        return _channels(self.image)[0] < DARK * self.paper.min() / 255

    def _measure(self, rough):
        words = [w for w in self.words if w.ink and len(w.text) > 3 and re.fullmatch(r"[^\W\d_]+[.,;:]?", w.text)]
        words = sorted(words, key=lambda w: -len(w.text))[:: max(1, len(words) // SAMPLES)][:SAMPLES]
        scores = {name: self._likeness(words, name) for name in FAMILIES}
        self.family = max(scores, key=scores.get) if words else "sans"
        face = self.face(False)
        for row in self.rows:
            sizes = [
                (w.ink[2] - w.ink[0]) / _widths(face, w.text)
                for w in row.words
                if w.ink and len(w.text) > 2 and all(face.has_glyph(ord(c)) for c in w.text)
            ]
            row.size = float(np.median(sizes)) if sizes else None
        known = [row.size for row in self.rows if row.size for _ in row.words]
        self.size = float(np.median(known)) if known else rough * 0.85
        slopes = []
        for row in self.rows:
            tall = float(np.median([w.y1 - w.y0 for w in row.words]))
            if not row.size or not 0.6 < row.size / self.size < 1.6 and not 0.5 < tall / row.size < 1.6:
                row.size = self.size
            if abs(row.size / self.size - 1) < 0.2:
                row.size = self.size
            row.points = [((w.ink[0] + w.ink[2]) / 2, w.ink[3]) for w in row.words if w.ink and not DESCENDS.search(w.text)]
            if len(row.points) > 3 and row.points[-1][0] - row.points[0][0] > 12 * row.size:
                slope = float(np.polyfit(*zip(*row.points), 1)[0])
                if abs(slope) < 0.05:
                    slopes.append(slope)
        self.slope = float(np.median(slopes)) if slopes else 0
        ink = self.dark & ~self.lines
        for row in self.rows:
            points = row.points or [self._step(ink, row)]
            row.base = float(np.median([y - self.slope * x for x, y in points]))
            boxes = [w.ink for w in row.words if w.ink and len(w.text) > 2]
            row.weight = float(np.mean([ink[b[1] : b[3], b[0] : b[2]].mean() for b in boxes])) if boxes else 0
        weights = [row.weight for row in self.rows if row.weight for _ in row.words]
        self.weight = float(np.median(weights)) if weights else 1
        strong = self.image[ink].reshape(-1, 3)
        self.color = float(np.percentile(strong, 25)) / 255 if len(strong) else 0

    def _step(self, ink, row):
        x0, x1 = int(row.x0), int(row.x1) + 1
        top, bottom = int(min(w.y0 for w in row.words)), int(max(w.y1 for w in row.words)) + 2
        profile = np.zeros(bottom - top + 12)
        for w in row.words:
            part = ink[top : bottom + 6, max(0, int(w.x0)) : int(w.x1) + 1].sum(axis=1)
            profile[6 : 6 + len(part)] += part
        middle = (x0 + x1) / 2
        if not profile.any():
            return (middle, bottom - 0.25 * row.size) if ink is self.before else self._step(self.before, row)
        drops = [profile[y - 5 : y].sum() - profile[y : y + 5].sum() for y in range(6, len(profile) - 5)]
        return middle, top + int(np.argmax(drops))

    def _likeness(self, words, name):
        font = self.font(FAMILIES[name], False, False, name)
        words = [w for w in words if all(font.has_glyph(ord(c)) for c in w.text)]
        if not words:
            return 0
        with pymupdf.open() as doc:
            sheet = doc.new_page(width=900, height=40 * len(words) + 40)
            writer = pymupdf.TextWriter(sheet.rect)
            for i, word in enumerate(words):
                writer.append((20, 40 * i + 30), word.text, font=font, fontsize=24)
            writer.write_text(sheet)
            pixmap = sheet.get_pixmap(dpi=144, colorspace=pymupdf.csGRAY)
        drawn = np.frombuffer(pixmap.samples, np.uint8).reshape(pixmap.height, pixmap.width) < 128
        scores = []
        for i, word in enumerate(words):
            strip = drawn[80 * i + 4 : 80 * i + 84]
            box = _tight(strip)
            if not box:
                continue
            x0, y0, x1, y1 = word.ink
            pair = []
            for ink in (self.dark[y0:y1, x0:x1], strip[box[1] : box[3], box[0] : box[2]]):
                ys = np.linspace(0, ink.shape[0] - 1, 32).round().astype(int)
                xs = np.linspace(0, ink.shape[1] - 1, 16 * len(word.text)).round().astype(int)
                pair.append(ink[ys][:, xs])
            scores.append((pair[0] & pair[1]).sum() / max(1, (pair[0] | pair[1]).sum()))
        return float(np.mean(scores)) if scores else 0

    def face(self, bold):
        return self.font(FAMILIES[self.family], bold, False, self.family)

    def bold(self, row):
        return row.weight > self.weight * 1.3

    def baseline(self, row, x):
        return row.base + self.slope * x

    def band(self, row, x):
        base = self.baseline(row, x)
        return max(0, int(round(base - ABOVE * row.size))), int(round(base + BELOW * row.size)) + 1

    def limit(self, row):
        right = max(w.x1 for w in self.words)
        for other in self.rows:
            if other is not row and other.x0 > row.x1 and abs(self.baseline(other, row.x1) - self.baseline(row, row.x1)) < 0.6 * row.size:
                right = min(right, other.x0 - row.size)
        top, bottom = self.band(row, row.x1)
        start = int(row.x1)
        border = np.flatnonzero(self.lines[top:bottom, start : int(right) + 60].mean(axis=0) > 0.6)
        if len(border):
            right = min(right, start + border[0] - 0.4 * row.size)
        return max(right, row.x1)

    def erase(self, box, every=False):
        x0, y0, x1, y1 = (max(0, int(round(v))) for v in box)
        area = self.image[y0:y1, x0:x1]
        keep = _grow(self.lines[y0:y1, x0:x1]) if not every else np.zeros(area.shape[:2], bool)
        area[~keep] = self.fill


def _tokens(page, text, words, make_edits):
    edits = [(s, e, r, k) for s, e, r, k in make_edits(text)]
    hits = []
    for edit in edits:
        touched = [i for i, (start, end, _) in enumerate(words) if start < edit[1] and end > edit[0]]
        if touched:
            hits.append([touched[0], touched[-1], [edit]])
    merged = []
    for hit in sorted(hits, key=lambda h: h[:2]):
        if merged and hit[0] <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], hit[1])
            merged[-1][2] += hit[2]
        else:
            merged.append(hit)
    i, tokens = 0, []
    for first, last, inside in merged:
        tokens += [w for *_, w in words[i:first]]
        start, end = words[first][0], words[last][1]
        shifted = [(max(s, start) - start, min(e, end) - start, r, k) for s, e, r, k in inside]
        tokens.append(_Label(" ".join(apply(str(text[start:end]), sorted(shifted)).split()), [w for *_, w in words[first : last + 1]]))
        i = last + 1
    return tokens + [w for *_, w in words[i:]]


def _solid(page, row):
    for a, b in zip(row.words, row.words[1:]):
        x0, x1 = int(a.x1) + 2, int(b.x0) - 2
        if x1 > x0:
            top, bottom = page.band(row, x0)
            stray = (page.dark & ~page.lines)[top:bottom, x0:x1].sum()
            if stray > 0.06 * row.size**2:
                return False
    return all(b.x0 > a.x0 for a, b in zip(row.words, row.words[1:]))


def _width(page, token, row, condensed):
    if isinstance(token, _Label):
        return _widths(page.face(page.bold(row)), token.text) * row.size * condensed
    return token.x1 - token.x0


def _gap(page, before, token, row):
    natural = 0.27 * row.size
    if isinstance(before, _Word) and isinstance(token, _Word) and before.row == token.row:
        gap = token.x0 - before.x1
        return max(gap, 0.02 * row.size) if gap < 0.1 * row.size else min(max(gap, natural), 1.6 * natural)
    return natural


def _justified(rows):
    edge = max(row.x1 for row in rows)
    return sum(edge - row.x1 < 0.8 * rows[0].size for row in rows) > 1


def _paragraph(page, rows, k):
    group = [rows[k]]
    ragged = not _justified(rows)
    while k + 1 < len(rows):
        row, following = rows[k], rows[k + 1]
        first = following.words[0]
        full = row.x1 + 0.2 * row.size + first.x1 - first.x0 > page.limit(row) - 0.3 * row.size
        indented = k + 2 < len(rows) and following.x0 - rows[k + 2].x0 > row.size
        separate = ragged and not first.text.strip("«\"(")[:1].islower()
        if not full or separate or indented or not following.solid or NEW_ITEM.fullmatch(first.text) or abs(following.size / row.size - 1) > 0.2:
            break
        group.append(following)
        k += 1
    return group


def _fill(page, group, condensed):
    edge, justified = max(row.x1 for row in group), _justified(group)
    tokens = [t for row in group for t in row.tokens]
    starts = [0]
    for row in group:
        starts.append(starts[-1] + len(row.tokens))
    lines, at = [], 0
    for k, row in enumerate(group):
        last = k == len(group) - 1
        aligned = at == starts[k]
        if aligned and not any(isinstance(t, _Label) for t in row.tokens):
            at = starts[k + 1]
            continue
        room = (edge if justified and not last else page.limit(row)) - row.x0

        def measure(chosen):
            sizes = [_width(page, t, row, condensed) for t in chosen]
            gaps = [_gap(page, a, b, row) for a, b in zip(chosen, chosen[1:])]
            return sizes, gaps, (room - sum(sizes)) / sum(gaps) if gaps else 1

        taken = tokens[at : starts[k + 1]] if aligned and (justified or last) else []
        sizes, gaps, stretch = measure(taken)
        if not taken or sum(sizes) > room + 1 or stretch < TIGHTEST or not last and stretch > LOOSEST:
            taken = []
            for token in tokens[at:]:
                sizes, gaps, _ = measure([*taken, token])
                if taken and sum(sizes) + TIGHTEST * sum(gaps) > room:
                    break
                taken.append(token)
            sizes, gaps, stretch = measure(taken)
        if sum(sizes) + TIGHTEST * sum(gaps) > room + 1:
            return None
        at += len(taken)
        stretch = min(stretch, 1 if at == len(tokens) or not justified else 3)
        x, placed = row.x0, []
        for token, size, gap in zip(taken, sizes, [*gaps, 0]):
            placed.append((token, x, size))
            x += size + gap * stretch
        lines.append((row, placed))
    return lines if at == len(tokens) else None


def _hole(page, row, words):
    index = {id(w): i for i, w in enumerate(row.words)}
    first, last = index[id(words[0])], index[id(words[-1])]
    x0 = row.words[first - 1].x1 + 1 if first else row.x0 - 1.2 * row.size
    x1 = row.words[last + 1].x0 - 1 if last + 1 < len(row.words) else row.x1 + 0.5 * row.size
    if not first:
        before = [o.x1 for o in page.rows if o is not row and o.x1 <= row.x0 and abs(o.base - row.base) < 0.8 * row.size]
        x0 = max([x0, *(b + 1 for b in before)])
    return max(0, x0), x1


def _wipe(page, row, words):
    x0, x1 = _hole(page, row, words)
    top, bottom = page.band(row, (x0 + x1) / 2)
    page.erase((x0, top, x1, bottom))
    pad = 1.5 * ZOOM
    for w in words:
        page.erase((w.x0 - pad, w.y0 - pad, w.x1 + pad, w.y1 + pad), every=w.y1 - w.y0 > 1.8 * page.size)


def _in_place(page, label, rows):
    parts = {}
    for word in label.words:
        parts.setdefault(word.row, []).append(word)
    row, words = max(((rows[r], ws) for r, ws in parts.items()), key=lambda p: p[1][-1].x1 - p[1][0].x0)
    end = _hole(page, row, words)[1]
    if words[-1] is row.words[-1]:
        end = page.limit(row)
    natural = _width(page, label, row, 1)
    return row, words[0].x0, min(natural, max(end - 0.2 * row.size - words[0].x0, 0.3 * natural))


def redraw(source, blocks, make_edits, extra, font):
    image = pixels(source)
    page = _Page(image, blocks, font)
    labels, moves, jobs = [], [], []

    for text, words, rows in page.blocks:
        by_number = {row.words[0].row: row for row in rows}
        tokens = _tokens(page, text, words, make_edits)
        if not any(isinstance(t, _Label) for t in tokens):
            continue
        for row in rows:
            row.tokens = []
            row.solid = _solid(page, row)
        for token in tokens:
            by_number[(token.words[0] if isinstance(token, _Label) else token).row].tokens.append(token)
        done = set()
        for k, row in enumerate(rows):
            if k in done or not any(isinstance(t, _Label) for t in row.tokens):
                continue
            group = _paragraph(page, rows, k) if row.solid else [row]
            while any(isinstance(t, _Label) and any(by_number[w.row] not in group for w in t.words) for r in group for t in r.tokens):
                if k + len(group) >= len(rows) or not rows[k + len(group)].solid:
                    break
                group.append(rows[k + len(group)])
            lines = None
            if all(r.solid for r in group):
                for condensed in CONDENSED:
                    lines = _fill(page, group, condensed)
                    if lines is not None:
                        break
            if lines is None:
                lines = []
                for r in group:
                    for t in r.tokens:
                        if isinstance(t, _Label):
                            where, x, width = _in_place(page, t, by_number)
                            lines.append((where, [(t, x, width)]))
            jobs.append((lines, by_number))
            done.update(range(k, k + len(group)))

    original = image.copy()
    slices = []
    for lines, by_number in jobs:
        for row, placed in lines:
            for token, x, width in placed:
                if isinstance(token, _Label):
                    parts = {}
                    for word in token.words:
                        parts.setdefault(word.row, []).append(word)
                    holes = []
                    for number, words in parts.items():
                        _wipe(page, by_number[number], words)
                        home = by_number[number]
                        after = [w.x0 - 0.25 * home.size for w in home.words if w.x0 > words[-1].x0]
                        holes.append([words[0].x0, page.baseline(home, words[0].x0), max(words[-1].x1, min(after, default=page.limit(home)))])
                    labels.append({
                        "text": token.text, "x": x, "y": page.baseline(row, x), "width": width, "size": row.size,
                        "bold": page.bold(row), "holes": holes,
                    })
                    continue
                home = by_number[token.row]
                dx = int(round(x - token.x0))
                dy = int(round(page.baseline(row, x) - page.baseline(home, token.x0)))
                if not dx and not dy:
                    continue
                top, bottom = page.band(home, token.x0)
                x0, x1 = max(0, int(token.x0) - 2), int(token.x1) + 3
                piece = original[top:bottom, x0:x1].copy()
                piece[_grow(page.lines[top:bottom, x0:x1])] = page.fill
                slices.append((piece, (x0, top, x1, bottom), dx, dy))
    for _, box, *_ in slices:
        page.erase(box)
    for piece, (x0, top, x1, bottom), dx, dy in slices:
        _paste(image, piece, x0 + dx, top + dy)
        moves.append([x0, top, x1, bottom, dx, dy])

    labels += _marks(page, labels)

    for text, box in extra:
        page.erase([v * ZOOM for v in box] if box else (0, 0, 0, 0), every=True)
        if text:
            x0, y0, x1, y1 = (v * ZOOM for v in box)
            size = min((y1 - y0) * 0.8, page.size)
            width = min(x1 - x0, _widths(page.face(False), text) * size)
            labels.append({"text": text, "x": x0, "y": y1 - 0.2 * (y1 - y0), "width": width, "size": size, "bold": False, "holes": [[x0, y1 - 0.2 * (y1 - y0), x1]]})

    if not labels and not extra and not page.removed:
        return None
    layout = {"family": page.family, "color": round(min(page.color, 0.25), 2), "labels": labels, "moves": moves, "fill": page.fill.tolist()}
    return image, layout


def _marks(page, labels):
    dark = page._dark()
    for label in labels:
        x, y, size = int(label["x"]), int(label["y"]), int(label["size"])
        dark[max(0, y - size) : y + size // 3, x : x + int(label["width"]) + 1] = True
    russian = sum(bool(re.search("[а-яё]", w.text)) for w in page.words) * 2 > len(page.words)
    signature, stamp = ("[подпись]", "[печать/подпись]") if russian else ("[signature]", "[stamp/signature]")
    marks = []
    for x0, y0, x1, y1 in page.removed:
        text, size = stamp if min(y1 - y0, x1 - x0) > 60 * ZOOM else signature, page.size
        width = _widths(page.face(False), text) * size
        x, middle = max(0, (x0 + x1 - width) / 2), (y0 + y1) / 2 + 0.3 * size
        for shift in sorted(range(-int((y1 - y0) / 2), int((y1 - y0) / 2), 4), key=abs):
            y = middle + shift
            if not dark[max(0, int(y - 1.1 * size)) : int(y + 0.6 * size), int(x) : int(x + width)].any():
                marks.append({"text": text, "x": float(x), "y": float(y), "width": width, "size": size, "bold": False, "holes": [[float(x), float(y), float(x + width)]]})
                break
    return marks


def copy(page):
    return pixels(page), {"family": "sans", "color": 0, "labels": [], "moves": [], "fill": [255] * 3}


def _paste(image, piece, x, y):
    x, y, skip_x, skip_y = max(x, 0), max(y, 0), max(-x, 0), max(-y, 0)
    piece = piece[skip_y:, skip_x:]
    area = image[y : y + piece.shape[0], x : x + piece.shape[1]]
    np.minimum(area, piece[: area.shape[0], : area.shape[1]], out=area)


def _write(page, face, text, x, y, width, size, color):
    text = "".join(c for c in text if c.isspace() or face.has_glyph(ord(c)))
    if not text.strip():
        return
    origin, size = pymupdf.Point(x, y) / ZOOM, size / ZOOM
    scale = width / ZOOM / face.text_length(text, fontsize=size)
    writer = pymupdf.TextWriter(page.rect)
    writer.append(origin, text, font=face, fontsize=size)
    writer.write_text(page, color=(color,) * 3, morph=(origin, pymupdf.Matrix(scale, 1)) if abs(scale - 1) > 0.005 else None)


def _new_page(doc, number, image):
    size = doc[number].rect
    doc.new_page(number, width=size.width, height=size.height)
    doc.delete_page(number + 1)
    page = doc[number]
    height, width = image.shape[:2]
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, width, height, image.tobytes(), False)
    page.insert_image(page.rect, stream=pixmap.tobytes("jpeg", jpg_quality=QUALITY), keep_proportion=False)
    return page


def replace(doc, number, image, layout, font):
    page = _new_page(doc, number, image)
    used = []
    for label in layout["labels"]:
        face = font(FAMILIES[layout["family"]], label["bold"], False, layout["family"])
        used.append(face)
        _write(page, face, label["text"], label["x"], label["y"], label["width"], label["size"], layout["color"])
    doc.xref_set_key(page.xref, KEY, pymupdf.get_pdf_str(json.dumps(layout, default=float)))
    return used


def layout(page):
    kind, value = page.parent.xref_get_key(page.xref, KEY)
    if kind != "string":
        return None
    try:
        found = json.loads(value)
    except ValueError:
        return None
    shown = sorted("".join(page.get_text().split()))
    return found if shown == sorted("".join("".join(x["text"].split()) for x in found["labels"])) else None


def _spread(face, text, holes, size):
    words, lines = text.split(), []
    for i, (x0, _, x1) in enumerate(holes):
        line = []
        while words and (i == len(holes) - 1 or not line and len(words) >= len(holes) - i or face.text_length(" ".join([*line, words[0]]), fontsize=size) <= (x1 - x0) * 1.08):
            line.append(words.pop(0))
        lines.append(" ".join(line))
    return lines


def undo(doc, number, layout, make_edits, font):
    page = doc[number]
    texts = [apply(label["text"], make_edits(label["text"])) for label in layout["labels"]]
    if texts == [label["text"] for label in layout["labels"]]:
        return []
    with pymupdf.open() as single:
        single.insert_pdf(doc, from_page=number, to_page=number)
        only = single[0]
        for block in only.get_text("dict")["blocks"]:
            if block["type"] == 0:
                only.add_redact_annot(block["bbox"], fill=False)
        only.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
        image = pixels(only)
    pieces = []
    for x0, y0, x1, y1, dx, dy in layout["moves"]:
        x, y = max(0, x0 + dx), max(0, y0 + dy)
        pieces.append((image[y : y1 + dy, x : x1 + dx].copy(), x0, y0))
    for x0, y0, x1, y1, dx, dy in layout["moves"]:
        image[max(0, y0 + dy) : y1 + dy, max(0, x0 + dx) : x1 + dx] = layout["fill"]
    for piece, x, y in pieces:
        _paste(image, piece, x, y)
    page = _new_page(doc, number, image)
    used = []
    for label, text in zip(layout["labels"], texts):
        face = font(FAMILIES[layout["family"]], label["bold"], False, layout["family"])
        used.append(face)
        for line, (x0, y, x1) in zip(_spread(face, text, label["holes"], label["size"]), label["holes"]):
            natural = face.text_length(line, fontsize=label["size"]) if line else 0
            _write(page, face, line, x0, y, min(natural, x1 - x0) if natural else 0, label["size"], layout["color"])
    return used
