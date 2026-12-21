import re
import zipfile

from lxml import etree

from engine.edits import apply

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
CORE = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
DC = "http://purl.org/dc/elements/1.1/"
EXTENDED = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"

P = f"{{{W}}}p"
TEXT = {f"{{{W}}}t", f"{{{W}}}delText", f"{{{W}}}instrText"}
BREAKS = {f"{{{W}}}tab": "\t", f"{{{W}}}br": "\n", f"{{{W}}}cr": "\n"}
AUTHORS = {f"{{{W}}}author": "Redacted", f"{{{W}}}initials": "R"}
CLEARED = {f"{{{DC}}}creator", f"{{{CORE}}}lastModifiedBy", f"{{{EXTENDED}}}Company", f"{{{EXTENDED}}}Manager"}
FREE_TEXT = {f"{{{DC}}}title", f"{{{DC}}}subject", f"{{{DC}}}description", f"{{{CORE}}}keywords", f"{{{CORE}}}category"}
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

PARTS = re.compile(r"word/(document|header\d*|footer\d*|footnotes|endnotes|comments)\.xml")
RELS = re.compile(r"word/_rels/[^/]+\.rels")
METADATA = {"docProps/core.xml", "docProps/app.xml"}
PARSER = etree.XMLParser(resolve_entities=False, no_network=True)


def _nodes(element):
    for child in element:
        if child.tag == P:
            continue
        if child.tag in TEXT:
            yield child, child.text or ""
        elif child.tag in BREAKS:
            yield None, BREAKS[child.tag]
        else:
            yield from _nodes(child)


def _rewrite_paragraph(paragraph, make_edits):
    nodes, text = [], ""
    for node, value in _nodes(paragraph):
        nodes.append((node, len(text), len(text) + len(value)))
        text += value
    if not text.strip():
        return

    for start, end, replacement, _ in sorted(make_edits(text), reverse=True):
        hit = [(node, s, e) for node, s, e in nodes if node is not None and s < end and e > start]
        for i, (node, s, _) in enumerate(hit):
            value = node.text or ""
            head = value[: max(start - s, 0)] if i == 0 else ""
            tail = value[end - s :] if i == len(hit) - 1 else ""
            node.text = head + (replacement if i == 0 else "") + tail
            node.set(XML_SPACE, "preserve")


def images(path):
    with zipfile.ZipFile(path) as z:
        return sum(name.startswith("word/media/") for name in z.namelist())


def extract(path):
    with zipfile.ZipFile(path) as z:
        root = etree.fromstring(z.read("word/document.xml"), PARSER)
    return "\n".join("".join(value for _, value in _nodes(p)) for p in root.iter(P))


def transform(src, dst, make_edits, redact=False):
    with zipfile.ZipFile(src) as z:
        entries = [(info, z.read(info)) for info in z.infolist()]

    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        for info, data in entries:
            name = info.filename
            if PARTS.fullmatch(name):
                root = etree.fromstring(data, PARSER)
                for paragraph in root.iter(P):
                    _rewrite_paragraph(paragraph, make_edits)
                if redact:
                    for element in root.iter(etree.Element):
                        for attr, value in AUTHORS.items():
                            if element.get(attr) is not None:
                                element.set(attr, value)
            elif RELS.fullmatch(name):
                root = etree.fromstring(data, PARSER)
                for rel in root:
                    target = rel.get("Target")
                    if target and rel.get("TargetMode") == "External":
                        rel.set("Target", apply(target, make_edits(target)))
            elif redact and name in METADATA:
                root = etree.fromstring(data, PARSER)
                for element in root.iter(etree.Element):
                    if element.tag in CLEARED:
                        element.text = None
                    elif element.tag in FREE_TEXT and element.text:
                        element.text = apply(element.text, make_edits(element.text))
            else:
                z.writestr(info, data)
                continue
            z.writestr(info, etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True))
