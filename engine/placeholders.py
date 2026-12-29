import re
from bisect import bisect_left
from functools import cache

import phonenumbers

from engine.detect.rules import MORPH, PHONE_REGIONS

PRIORITY = {
    "CARD": 0,
    "IBAN": 0,
    "INN": 0,
    "SNILS": 0,
    "KPP": 0,
    "ACCOUNT": 0,
    "BIK": 0,
    "OGRN": 0,
    "SSN": 1,
    "PASSPORT_RU": 1,
    "EMAIL": 2,
    "PHONE": 3,
    "ORG": 3,
    "ADDRESS": 3,
    "PERSON": 4,
    "LOCATION": 4,
}
WORDS = re.compile(r"\w+")


@cache
def lemma(word):
    return MORPH.parse(word.lower())[0].normal_form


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
    if entity.type in ("PERSON", "LOCATION"):
        return " ".join(lemma(word) for word in WORDS.findall(value))
    if entity.type != "PHONE":
        return re.sub(r"[\W_]", "", value).upper()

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


def _misread(name, other):
    (surname, *rest), (known, *names) = name.split(), other.split()
    close = min(len(surname), len(known)) >= 5 and abs(len(surname) - len(known)) <= 2 and sum(a != b for a, b in zip(surname[:-1], known[:-1])) == 1
    return close and bool(rest) and len(rest) == len(names) and all(a[0] == b[0] for a, b in zip(rest, names))


def assign(entities, mapping, scope, scanned=False):
    index = {(x["type"], x["normalized"]): x for x in mapping["entities"]}
    counters = {}
    for x in mapping["entities"]:
        n = int(x["placeholder"][1:-1].rsplit("_", 1)[1])
        counters[x["type"]] = max(counters.get(x["type"], 0), n)

    pairs = []
    for e in entities:
        key = (e.type, normalize(e))
        entry = index.get(key)
        if entry is None and e.type == "PERSON" and key[1]:
            words = key[1].split()
            fuller = [
                x
                for x in scope
                if x["type"] == "PERSON"
                and x["normalized"] != key[1]
                and all(
                    w in x["normalized"].split() or (len(w) == 1 and any(f.startswith(w) for f in x["normalized"].split()))
                    for w in words
                )
            ]
            if not fuller and scanned:
                fuller = [x for x in scope if x["type"] == "PERSON" and x["normalized"] and _misread(key[1], x["normalized"])]
            if len(fuller) == 1:
                entry = fuller[0]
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
        if all(x is not entry for x in scope):
            scope.append(entry)
        pairs.append((e, entry["placeholder"]))

    return pairs


START = r"(?:(?<!\w)|(?<=[a-zа-яё])(?=[A-ZА-ЯЁ]))"
END = r"(?:(?!\w)|(?<=[a-zа-яё])(?=[A-ZА-ЯЁ]))"
STEM = 5
LONG = 9
NUMBERS = {"PHONE", "CARD", "IBAN", "INN", "SNILS", "KPP", "ACCOUNT", "BIK", "OGRN", "SSN", "PASSPORT_RU"}


def matcher(entries):
    exact = {v: x["placeholder"] for x in entries for v in x["variants"]}
    numbers = {v for x in entries if x["type"] in NUMBERS for v in x["variants"]}
    pattern = re.compile(
        "|".join(
            (re.escape(v) if len(v) >= LONG else rf"(?<!\d){re.escape(v)}(?!\d)")
            if v in numbers
            else (START if re.match(r"\w", v) else "") + re.escape(v) + (END if re.search(r"\w$", v) else "")
            for v in sorted(exact, key=len, reverse=True)
        )
    ) if exact else None
    places = {v: x["placeholder"] for x in entries if x["type"] == "LOCATION" for v in x["variants"] if len(v) >= STEM and v[-1].isalpha()}
    derived = re.compile(rf"(?<!\w)({'|'.join(map(re.escape, sorted(places, key=len, reverse=True)))})[^\W\d_]+") if places else None
    forms = {x["normalized"]: x["placeholder"] for x in entries if x["type"] in ("PERSON", "LOCATION")}
    owners = {}
    for x in entries:
        if x["type"] == "PERSON":
            for word in x["normalized"].split():
                if len(word) > 1:
                    owners.setdefault(word, set()).add(x["placeholder"])
    for word, found in owners.items():
        if len(found) == 1:
            forms.setdefault(word, next(iter(found)))
    longest = max((len(key.split()) for key in forms), default=0)

    def make_edits(value):
        spans = [(m.start(), m.end(), exact[m.group()]) for m in pattern.finditer(value)] if pattern else []
        spans += [(m.start(), m.end(), places[m.group(1)]) for m in derived.finditer(value)] if derived else []
        words = list(WORDS.finditer(value)) if forms else []
        lemmas = [lemma(w.group()) for w in words]
        for i, w in enumerate(words):
            if not w.group()[0].isupper():
                continue
            for n in range(1, min(longest, len(words) - i) + 1):
                if n > 1 and value[words[i + n - 2].end() : words[i + n - 1].start()].strip(" \t-"):
                    break
                placeholder = forms.get(" ".join(lemmas[i : i + n]))
                if placeholder:
                    spans.append((w.start(), words[i + n - 1].end(), placeholder))

        kept = []
        for start, end, placeholder in sorted(spans, key=lambda s: (s[0] - s[1], s[0])):
            if all(end <= k[0] or start >= k[1] for k in kept):
                kept.append((start, end, placeholder))
        return [(start, end, placeholder, "placeholder") for start, end, placeholder in kept]

    return make_edits
