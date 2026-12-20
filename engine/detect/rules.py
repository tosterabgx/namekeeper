import re

import phonenumbers

from engine.entities import Entity

PHONE_REGIONS = ("RU", "US")


def iban_ok(s):
    s = s.replace(" ", "")
    if not 15 <= len(s) <= 34:
        return False
    s = s[4:] + s[:4]
    return int("".join(str(int(c, 36)) for c in s)) % 97 == 1


def inn_ok(s):
    def check(weights):
        return sum(int(x) * w for x, w in zip(s, weights)) % 11 % 10

    if len(s) == 10:
        return check([2, 4, 10, 3, 5, 9, 4, 6, 8]) == int(s[9])
    if len(s) == 12:
        return check([7, 2, 4, 10, 3, 5, 9, 4, 6, 8]) == int(s[10]) and check(
            [3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8]
        ) == int(s[11])
    return False


def snils_ok(s):
    s = re.sub(r"\D", "", s)
    if len(s) != 11:
        return False
    total = sum(int(s[i]) * (9 - i) for i in range(9))
    if total < 100:
        ctrl = total
    elif total in (100, 101):
        ctrl = 0
    else:
        ctrl = total % 101 % 100
    return ctrl == int(s[9:])


def card_ok(s):
    s = re.sub(r"\D", "", s)
    if not (13 <= len(s) <= 19):
        return False
    total = 0
    for i, ch in enumerate(reversed(s)):
        n = int(ch)
        if i % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
CARD_RE = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")
IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9 ]{11,40}")
INN_RE = re.compile(r"\b(?:\d{12}|\d{10})\b")
SNILS_RE = re.compile(r"\b(?:\d{3}-\d{3}-\d{3}[ -]\d{2}|\d{11})\b")
PASSPORT_RU_RE = re.compile(r"\b\d{2} ?\d{2} \d{6}\b")
SSN_RE = re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")


def _regex(text, pattern, type_, validate=None):
    for m in pattern.finditer(text):
        if validate is None or validate(m.group()):
            yield Entity(m.start(), m.end(), type_, m.group())


def _ibans(text):
    for m in IBAN_RE.finditer(text):
        s = m.group().rstrip()
        cuts = [len(s)] + [i for i in range(len(s) - 1, 0, -1) if s[i] == " "]
        for cut in cuts:
            candidate = s[:cut].rstrip()
            if iban_ok(candidate):
                yield Entity(m.start(), m.start() + len(candidate), "IBAN", candidate)
                break


def _phones(text):
    seen = set()
    for region in PHONE_REGIONS:
        for m in phonenumbers.PhoneNumberMatcher(
            text, region, leniency=phonenumbers.Leniency.VALID
        ):
            if region == "US" and m.raw_string.isdigit():
                continue
            if (m.start, m.end) not in seen:
                seen.add((m.start, m.end))
                yield Entity(m.start, m.end, "PHONE", m.raw_string)


def detect(text):
    found = [
        *_regex(text, EMAIL_RE, "EMAIL"),
        *_regex(text, CARD_RE, "CARD", card_ok),
        *_ibans(text),
        *_regex(text, INN_RE, "INN", inn_ok),
        *_regex(text, SNILS_RE, "SNILS", snils_ok),
        *_regex(text, PASSPORT_RU_RE, "PASSPORT_RU"),
        *_regex(text, SSN_RE, "SSN"),
        *_phones(text),
    ]
    return sorted(found, key=lambda e: (e.start, e.end))
