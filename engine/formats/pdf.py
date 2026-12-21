import base64
import os
import re
from functools import cache
from pathlib import Path

import pymupdf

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
    "serif": ("LiberationSerif", "times", "Regular", "bd", "i", "bi"),
    "sans": ("LiberationSans", "arial", "Regular", "bd", "i", "bi"),
    "mono": ("LiberationMono", "cour", "Regular", "bd", "i", "bi"),
}
BASE14 = {"serif": "tiro", "sans": "helv", "mono": "cour"}
METADATA = ("title", "author", "subject", "keywords", "creator", "producer", "creationDate", "modDate", "trapped")
FREE_TEXT = ("title", "subject", "keywords")
MIN_SCALE = 0.6
MARGIN = 36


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
    liberation, windows, *_ = FAMILIES[family]
    style = ["Regular", "Bold", "Italic", "BoldItalic"][bold + 2 * italic]
    suffix = ["", "bd", "i", "bi"][bold + 2 * italic]
    installed = _installed()
    for stem in (name, f"{name}-{style}", f"{liberation}-{style}", f"{windows}{suffix}"):
        if stem.lower() in installed:
            return pymupdf.Font(fontfile=str(installed[stem.lower()]))
    return pymupdf.Font(BASE14[family])


def _font_for(span, text):
    name = re.sub(r"^[A-Z]{6}\+", "", span["font"])
    lower = name.lower()
    family = "mono" if "mono" in lower or "cour" in lower else "serif" if "serif" in lower.replace("sans", "") or "times" in lower else "sans"
    bold = bool(span["flags"] & 16) or "bold" in lower
    italic = bool(span["flags"] & 2) or "italic" in lower or "oblique" in lower
    font = _font(name, bold, italic, family)
    if all(font.has_glyph(ord(c)) for c in text if not c.isspace()):
        return font
    return pymupdf.Font(BASE14[family])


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


def _rewrite_line(page, chars, edits, start, end):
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
    limit = max(right, page.rect.x1 - MARGIN)
    left = placed[0][0][0]
    reach = max((p[0][0] + p[3].text_length(p[1], fontsize=p[2]["size"]) for p in placed if p[1]), default=left)
    scale = max(MIN_SCALE, (limit - left) / (reach - left)) if reach > limit else 1
    return placed, scale


def _draw(page, lines):
    for placed, scale in lines:
        writers = {}
        for origin, text, span, font in placed:
            if text:
                writers.setdefault(span["color"], pymupdf.TextWriter(page.rect)).append(origin, text, font=font, fontsize=span["size"])
        morph = (pymupdf.Point(placed[0][0]), pymupdf.Matrix(scale, 1)) if scale != 1 else None
        for color, writer in writers.items():
            writer.write_text(page, color=pymupdf.sRGB_to_pdf(color), morph=morph)


def extract(path):
    with _open(path) as doc:
        return "\n".join(page.get_text() for page in doc)


def transform(src, dst, make_edits, redact=False):
    doc = _open(src)
    for page in doc:
        lines = []
        for text, chars in _blocks(page):
            edits = make_edits(text)
            if not edits:
                continue
            breaks = [i for i, x in enumerate(chars) if x is None]
            for start, end in zip([0] + [b + 1 for b in breaks], breaks + [len(chars)]):
                if any(s < end and e > start for s, e, *_ in edits):
                    lines.append(_rewrite_line(page, chars, edits, start, end))
        if lines:
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
            _draw(page, lines)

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

    toc = doc.get_toc(simple=False)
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
