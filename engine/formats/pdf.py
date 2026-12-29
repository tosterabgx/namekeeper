import base64
import os
import re
from functools import cache
from pathlib import Path

import pymupdf

from engine import ocr
from engine.edits import apply

FONT_DIRS = [
    Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts",
    Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Fonts",
    Path("/usr/share/fonts"),
    Path.home() / ".local" / "share" / "fonts",
    Path("/Library/Fonts"),
    Path("/System/Library/Fonts/Supplemental"),
]
FAMILIES = {
    "timesnewroman": ("times", "timesbd", "timesi", "timesbi", "LiberationSerif"),
    "arial": ("arial", "arialbd", "ariali", "arialbi", "LiberationSans"),
    "couriernew": ("cour", "courbd", "couri", "courbi", "LiberationMono"),
    "calibri": ("calibri", "calibrib", "calibrii", "calibriz", "Carlito"),
    "cambria": ("cambria", "cambriab", "cambriai", "cambriaz", "Caladea"),
}
GENERIC = {"serif": "timesnewroman", "sans": "arial", "mono": "couriernew"}
STYLES = ("Regular", "Bold", "Italic", "BoldItalic")
BASE14 = {"serif": "tiro", "sans": "helv", "mono": "cour"}
METADATA = ("title", "author", "subject", "keywords", "creator", "producer", "creationDate", "modDate", "trapped")
FREE_TEXT = ("title", "subject", "keywords")
MIN_SCALE = 0.6
CMAP = """/CIDInit /ProcSet findresource begin
12 dict begin
begincmap
/CIDSystemInfo <</Registry(Adobe)/Ordering(UCS)/Supplement 0>> def
/CMapName /Adobe-Identity-UCS def
/CMapType 2 def
1 begincodespacerange
<0000> <FFFF>
endcodespacerange
{}
endcmap
CMapName currentdict /CMap defineresource pop
end
end
"""
MARGIN = 36
SCAN_COVERAGE = 0.5
SCAN_DPI = 200
SCAN_QUALITY = 80
SCAN_PADDING = 1.5
SCAN_FONT_SIZE = 10


@cache
def _installed():
    found = {}
    for folder in FONT_DIRS:
        if folder.is_dir():
            for path in folder.rglob("*"):
                if path.suffix.lower() in (".ttf", ".otf"):
                    found.setdefault(path.stem.lower(), path)
    return found


@cache
def _font(name, bold, italic, family):
    style = bold + 2 * italic
    base = re.sub(r"(ps)?mt$", "", re.sub(r"[-,]?(bold|italic|oblique|regular)+(ps)?(mt)?$", "", name.lower()))
    installed = _installed()
    candidates = [name, f"{name}-{STYLES[style]}"]
    for key in (base, GENERIC[family]):
        if key in FAMILIES:
            candidates += [FAMILIES[key][style], f"{FAMILIES[key][4]}-{STYLES[style]}"]
    for stem in candidates:
        if stem.lower() in installed:
            return pymupdf.Font(fontfile=str(installed[stem.lower()]))
    return pymupdf.Font(BASE14[family])


def _font_for(span, text):
    name = re.sub(r"^[A-Z]{6}\+", "", span["font"])
    lower = name.lower()
    family = "mono" if "mono" in lower or "cour" in lower else "serif" if "serif" in lower.replace("sans", "") or "times" in lower or "cambria" in lower else "sans"
    bold = bool(span["flags"] & 16) or "bold" in lower
    italic = bool(span["flags"] & 2) or "italic" in lower or "oblique" in lower
    font = _font(name, bold, italic, family)
    if all(font.has_glyph(ord(c)) for c in text if not c.isspace()):
        return font
    return pymupdf.Font(BASE14[family])


def _to_unicode(font):
    glyphs = {}
    for codepoint in font.valid_codepoints():
        glyphs.setdefault(font.has_glyph(codepoint), codepoint)
    glyphs.pop(0, None)
    entries = [f"<{gid:04x}> <{chr(codepoint).encode('utf-16-be').hex()}>" for gid, codepoint in sorted(glyphs.items())]
    return CMAP.format(
        "\n".join(f"{len(chunk)} beginbfchar\n" + "\n".join(chunk) + "\nendbfchar" for chunk in (entries[i : i + 100] for i in range(0, len(entries), 100)))
    ).encode()


def _open(src):
    if hasattr(src, "getvalue"):
        return pymupdf.open(stream=src.getvalue(), filetype="pdf")
    return pymupdf.open(src)


def _blocks(page):
    for block in page.get_text("rawdict")["blocks"]:
        if block["type"] != 0:
            continue
        chars = []
        for i, line in enumerate(block["lines"]):
            if i:
                chars.append(None)
            chars.extend((c, span) for span in line["spans"] for c in span["chars"])
        yield "".join("\n" if x is None else x[0]["c"] for x in chars), chars


def _pieces(chars, edits, start, end):
    pieces = []
    i = start
    while i < end:
        edit = next((e for e in edits if e[0] <= i < e[1]), None)
        if edit:
            stop = min(edit[1], end)
            first = chars[i]
            old = chars[stop - 1][0]["bbox"][2] - first[0]["origin"][0]
            pieces.append((first[0]["origin"], edit[2] if edit[0] >= start else "", first[1], old))
            i = stop
            continue
        span = chars[i][1]
        stop = i
        while stop < end and chars[stop][1] is span and not any(e[0] <= stop < e[1] for e in edits):
            stop += 1
        text = "".join(c["c"] for c, _ in chars[i:stop])
        pieces.append((chars[i][0]["origin"], text, span, None))
        i = stop
    return pieces


def _borders(page):
    found = []
    for drawing in page.get_drawings():
        for item in drawing["items"]:
            if item[0] == "l" and abs(item[1].x - item[2].x) < 1:
                found.append((item[1].x, min(item[1].y, item[2].y), max(item[1].y, item[2].y)))
            elif item[0] == "re" and item[1].width < 2:
                found.append((item[1].x0, item[1].y0, item[1].y1))
    return found


def _rewrite_line(page, borders, chars, edits, start, end):
    cut = min(max(s, start) for s, e, *_ in edits if s < end and e > start)
    line = chars[start:end]
    top = min(c["bbox"][1] for c, _ in line)
    bottom = max(c["bbox"][3] for c, _ in line)
    right = max(c["bbox"][2] for c, _ in line)
    inset = (bottom - top) * 0.3
    page.add_redact_annot(pymupdf.Rect(chars[cut][0]["bbox"][0] + 0.3, top + inset, right, bottom - inset), fill=False)

    placed = []
    shift = 0
    for origin, text, span, old in _pieces(chars, edits, cut, end):
        x = origin[0] + shift
        font = _font_for(span, text)
        width = font.text_length(text, fontsize=span["size"])
        if old is not None:
            shift += width - old
        placed.append(((x, origin[1]), text, span, font))
    x = chars[cut][0]["bbox"][0]
    limit = min([b[0] - 2 for b in borders if b[0] > x + 1 and b[1] <= bottom and b[2] >= top], default=page.rect.x1 - MARGIN)
    limit = max(right, limit)
    left = placed[0][0][0]
    reach = max((p[0][0] + p[3].text_length(p[1], fontsize=p[2]["size"]) for p in placed if p[1]), default=left)
    scale = (limit - left) / (reach - left) if reach > limit else 1
    return placed, pymupdf.Matrix(scale, min(1, scale / MIN_SCALE))


def _draw(page, lines):
    for placed, matrix in lines:
        writers = {}
        for origin, text, span, font in placed:
            if text:
                writers.setdefault(span["color"], pymupdf.TextWriter(page.rect)).append(origin, text, font=font, fontsize=span["size"])
        morph = (pymupdf.Point(placed[0][0]), matrix) if matrix.a != 1 else None
        for color, writer in writers.items():
            writer.write_text(page, color=pymupdf.sRGB_to_pdf(color), morph=morph)


def _is_scan(page):
    covered = sum(abs(pymupdf.Rect(info["bbox"]) & page.rect) for info in page.get_image_info())
    return covered >= SCAN_COVERAGE * abs(page.rect)


def _read_scans(doc):
    numbers = [page.number for page in doc if _is_scan(page)]
    return dict(zip(numbers, ocr.read([doc[n] for n in numbers])))


def _scan_boxes(page, blocks, make_edits):
    boxes = []
    for text, spans in blocks:
        for start, end, replacement, _ in make_edits(text):
            hit = [x for x in spans if x[0] < end and x[1] > start]
            rows = {}
            for *_, word in hit:
                rows.setdefault(word.row, pymupdf.Rect(word.box)).include_rect(word.box)
            widest = max(rows.values(), key=lambda rect: rect.width, default=None)
            label = text[hit[0][0] : start] + replacement + text[end : hit[-1][1]] if hit else ""
            boxes += [(rect, label if rect is widest else "") for rect in rows.values()]

    for text, chars in _blocks(page):
        for start, end, replacement, _ in make_edits(text):
            lines = {}
            for char in chars[start:end]:
                if char is not None:
                    rect = pymupdf.Rect(char[0]["bbox"]) * page.rotation_matrix
                    lines.setdefault(round(rect.y1), pymupdf.Rect(rect)).include_rect(rect)
            for i, rect in enumerate(lines.values()):
                seen = any(abs(rect & other) > 0.3 * abs(rect) for other, _ in boxes)
                boxes.append((rect, "" if i or seen else replacement))
    return boxes


def _replace_scan(doc, number, boxes):
    old = doc[number]
    size = old.rect
    pixmap = old.get_pixmap(dpi=SCAN_DPI, alpha=False)
    zoom = SCAN_DPI / 72
    padding = (-SCAN_PADDING, -SCAN_PADDING, SCAN_PADDING, SCAN_PADDING)
    for rect, _ in boxes:
        area = (((rect + padding) & size) * zoom).irect
        pixmap.set_rect(area, (255,) * pixmap.n)
    doc.new_page(number, width=size.width, height=size.height)
    doc.delete_page(number + 1)
    page = doc[number]
    page.insert_image(page.rect, stream=pixmap.tobytes("jpeg", jpg_quality=SCAN_QUALITY))
    font = _font("arial", False, False, "sans")
    for rect, text in boxes:
        if not text:
            continue
        if not all(font.has_glyph(ord(c)) for c in text if not c.isspace()):
            text = "".join(c for c in text if c.isspace() or font.has_glyph(ord(c)))
        fontsize = min(rect.height * 0.8, SCAN_FONT_SIZE)
        scale = min(1, rect.width / font.text_length(text, fontsize=fontsize))
        origin = pymupdf.Point(rect.x0, (rect.y0 + rect.y1) / 2 + fontsize * 0.35)
        writer = pymupdf.TextWriter(page.rect)
        writer.append(origin, text, font=font, fontsize=fontsize)
        writer.write_text(page, morph=(origin, pymupdf.Matrix(scale, 1)))
        page.draw_line((rect.x1 + 2, rect.y0), (rect.x1 + 2, rect.y1), color=(1, 1, 1), width=0.1)
    return font


def images(path):
    with _open(path) as doc:
        return sum(len(page.get_images()) for page in doc if not _is_scan(page))


def scans(path):
    with _open(path) as doc:
        return sum(map(_is_scan, doc))


def extract(path):
    with _open(path) as doc:
        read = _read_scans(doc)
        return "\n".join("\n".join([page.get_text(), *(text for text, _ in read.get(page.number, (0, []))[1])]) for page in doc)


def transform(src, dst, make_edits, redact=False):
    doc = _open(src)
    existing = {f[0] for page in doc for f in page.get_fonts()}
    used, replaced = {}, set()
    toc = doc.get_toc(simple=False)
    for number, (turn, blocks) in (_read_scans(doc) if redact else {}).items():
        page = doc[number]
        rotation = page.rotation
        page.set_rotation((rotation + turn) % 360)
        boxes = _scan_boxes(page, blocks, make_edits)
        if boxes or page.get_text().strip():
            font = _replace_scan(doc, number, boxes)
            used[font.name] = font
            replaced.add(number)
        else:
            page.set_rotation(rotation)
    for page in doc:
        if page.number in replaced:
            continue
        lines = []
        borders = None
        for text, chars in _blocks(page):
            edits = make_edits(text)
            if not edits:
                continue
            borders = _borders(page) if borders is None else borders
            breaks = [i for i, x in enumerate(chars) if x is None]
            for start, end in zip([0] + [b + 1 for b in breaks], breaks + [len(chars)]):
                if any(s < end and e > start for s, e, *_ in edits):
                    lines.append(_rewrite_line(page, borders, chars, edits, start, end))
        if lines:
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
            _draw(page, lines)
            used.update((font.name, font) for placed, _ in lines for *_, font in placed)

        for link in page.get_links():
            uri = link.get("uri")
            if uri and (edits := make_edits(uri)):
                link["uri"] = apply(uri, edits)
                page.update_link(link)
        for annot in page.annots():
            content = annot.info.get("content")
            if content and (edits := make_edits(content)):
                annot.set_info(content=apply(content, edits))
                annot.update()
        for widget in page.widgets():
            value = widget.field_value
            if isinstance(value, str) and value and (edits := make_edits(value)):
                widget.field_value = apply(value, edits)
                widget.update()

    for entry in toc:
        if entry[1] and (edits := make_edits(entry[1])):
            entry[1] = apply(entry[1], edits)
    doc.set_toc(toc)

    metadata = {key: doc.metadata.get(key) or "" for key in METADATA}
    for key in FREE_TEXT:
        if metadata[key] and (edits := make_edits(metadata[key])):
            metadata[key] = apply(metadata[key], edits)
    if redact:
        metadata["author"] = ""
        doc.del_xml_metadata()
    doc.set_metadata(metadata)

    doc.subset_fonts()
    for xref in {f[0] for page in doc for f in page.get_fonts()} - existing:
        font = used.get(re.sub(r"^[A-Z]{6}\+", "", doc.xref_get_key(xref, "BaseFont")[1].lstrip("/")))
        kind, ref = doc.xref_get_key(xref, "ToUnicode")
        if font and kind == "xref":
            doc.update_stream(int(ref.split()[0]), _to_unicode(font))
    data = doc.tobytes(garbage=4, deflate=True, clean=True)
    doc.close()
    if hasattr(dst, "write"):
        dst.write(data)
    else:
        Path(dst).write_bytes(data)


def preview(data, marks):
    pages = []
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        for page in doc:
            for values, color in marks:
                for value in values:
                    for quad in page.search_for(value, quads=True):
                        annot = page.add_highlight_annot(quad)
                        annot.set_colors(stroke=color)
                        annot.update()
            pages.append(base64.b64encode(page.get_pixmap(dpi=144).tobytes("png")).decode())
    return pages
