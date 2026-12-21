def split(text, edits):
    parts, pos = [], 0
    for start, end, replacement, kind in sorted(edits):
        parts.append((text[pos:start], None))
        parts.append((replacement, kind))
        pos = end
    parts.append((text[pos:], None))
    return parts


def apply(text, edits):
    return "".join(part for part, _ in split(text, edits))
