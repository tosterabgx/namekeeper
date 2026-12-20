import re
from bisect import bisect_left

import phonenumbers

from engine.detect.rules import PHONE_REGIONS

PRIORITY = {
    "CARD": 0,
    "IBAN": 0,
    "INN": 0,
    "SNILS": 0,
    "SSN": 1,
    "PASSPORT_RU": 1,
    "EMAIL": 2,
    "PHONE": 3,
}


def resolve(entities):
    ordered = sorted(
        entities, key=lambda e: (PRIORITY[e.type], -(e.end - e.start), e.start)
    )
    starts, kept = [], []

    for e in ordered:
        i = bisect_left(starts, e.start)
        if i > 0 and kept[i - 1].end > e.start:
            continue
        if i < len(kept) and kept[i].start < e.end:
            continue
        starts.insert(i, e.start)
        kept.insert(i, e)

    return kept


def normalize(entity):
    value = entity.value
    if entity.type == "EMAIL":
        return value.lower()
    if entity.type != "PHONE":
        return re.sub(r"[^0-9A-Za-z]", "", value).upper()

    groups = re.findall(r"\d+", value)
    if value.lstrip().startswith("+"):
        regions = (None,)
    elif len(groups) > 1 and len(groups[-1]) == 4:
        regions = filter(lambda r: r != "US", PHONE_REGIONS)
    else:
        regions = PHONE_REGIONS

    for region in regions:
        try:
            number = phonenumbers.parse(value, region)
        except phonenumbers.NumberParseException:
            continue
        if phonenumbers.is_valid_number(number):
            return phonenumbers.format_number(
                number, phonenumbers.PhoneNumberFormat.E164
            )
    return "".join(groups)


def assign(entities, mapping):
    index = {(x["type"], x["normalized"]): x for x in mapping["entities"]}
    counters = {}
    for x in mapping["entities"]:
        n = int(x["placeholder"][1:-1].rsplit("_", 1)[1])
        counters[x["type"]] = max(counters.get(x["type"], 0), n)

    pairs = []
    for e in entities:
        key = (e.type, normalize(e))
        entry = index.get(key)
        if entry is None:
            counters[e.type] = counters.get(e.type, 0) + 1
            entry = {
                "placeholder": f"<{e.type}_{counters[e.type]}>",
                "type": e.type,
                "normalized": key[1],
                "value": e.value,
                "variants": [e.value],
            }
            mapping["entities"].append(entry)
            index[key] = entry
        elif e.value not in entry["variants"]:
            entry["variants"].append(e.value)
        pairs.append((e, entry["placeholder"]))

    return pairs


def apply(text, pairs):
    out, pos = [], 0
    for e, placeholder in sorted(pairs, key=lambda p: p[0].start):
        out.append(text[pos : e.start])
        out.append(placeholder)
        pos = e.end
    out.append(text[pos:])
    return "".join(out)
