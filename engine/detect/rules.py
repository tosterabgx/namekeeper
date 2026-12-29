import re

import phonenumbers
import pymorphy3

from engine.entities import Entity

PHONE_REGIONS = ("RU", "US")
MORPH = pymorphy3.MorphAnalyzer()
TITLES = {"директор", "руководитель", "господин", "госпожа", "гражданин", "гражданка", "уважаемый", "заявитель", "истец", "ответчик", "фамилия"}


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


def ogrn_ok(s):
    return s[0] in ("15" if len(s) == 13 else "3") and int(s[:-1]) % (len(s) - 2) % 10 == int(s[-1])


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
CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9 ]{11,40}")
INN_PAIR_RE = re.compile(r"\b(?P<value>\d{12}|\d{10})/\d{4}[\dA-Z]{2}\d{3}\b")
PHONE_LABEL = re.compile(r"(?:тел|телефон|моб|факс|phone|tel|fax|mobile)\.?[\s:№]*$", re.IGNORECASE)
CODE_BEFORE = re.compile(r"(?:\b(?:арт|артикул|art|код|code|sku)|[№#])\.?[ \t]*$", re.IGNORECASE)
INN_LABEL_RE = re.compile(r"\b(?:ИНН|INN)(?![^\W\d_])[^\d]{0,30}?(?P<value>\d{12}|\d{10})(?!\d)")
CITY_RE = re.compile(r"(?<!\b\d{4})(?<!\b\d{4} )\b(?:[гГ]\.|гор\.|город)[ \t]*(?P<value>[А-ЯЁ][а-яё]+(?:-[А-ЯЁа-яё][а-яё]+)*)")
SNILS_RE = re.compile(r"\b(?:\d{3}-\d{3}-\d{3}[ -]\d{2}|\d{11})\b")
PASSPORT_RU_RE = re.compile(r"\b\d{2} ?\d{2} \d{6}\b")
SSN_RE = re.compile(r"(?<![\d-])(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\d-])")
KPP_PAIR_RE = re.compile(r"\b\d{10}/(?P<value>\d{4}[\dA-Z]{2}\d{3})\b")
KPP_LABEL_RE = re.compile(r"КПП[\s:№]*(?P<value>\d{4}[\dA-Z]{2}\d{3})\b")
ORG_RE = re.compile(
    r"\b(?:ООО|ОАО|ЗАО|ПАО|НАО|АО|НКО|АНО|ФГУП|ГУП|МУП|LLC|Ltd|Inc|GmbH)\.?\s*(?P<value>[«\"“„][^«»\"“”„\n]{1,80}(?:(?<=\s)[«\"“„][^\s«»\"“”„][^«»\"“”„\n]{0,80})?[»\"”“]{1,2})"
)
ORG_BARE_RE = re.compile(r"\b(?:ООО|ОАО|ЗАО|ПАО|НАО|АО|ФГУП|ГУП|МУП)[ \t]+(?P<value>[А-ЯЁA-Z][\w-]{2,}(?:[ \t][А-ЯЁA-Z][\w-]{2,}){0,2})")
BRANCH_RE = re.compile(r"(?<!\w)(?:[Фф]?-[Лл]|[Фф]илиал\w*)\.?\s*(?P<value>[«\"“„][^«»\"“”„\n]{1,80}[»\"”“])")
ORG_FULL_RE = re.compile(
    r"\b(?i:обществ\w*\s+с\s+(?:ограниченной|дополнительной)\s+ответственностью|акционерн\w+\s+обществ\w*|унитарн\w+\s+предприяти\w*"
    r"|некоммерческ\w+\s+(?:организаци\w*|партнерств\w*|партнёрств\w*)|производственн\w+\s+кооператив\w*)\s*"
    r"(?P<value>[«\"“„][^«»\"“”„]{1,80}(?:(?<=\s)[«\"“„][^\s«»\"“”„][^«»\"“”„]{0,80})?[»\"”“]{1,2}|[А-ЯЁA-Z][\w-]+(?:[ \t][А-ЯЁA-Z][\w-]+){0,2})"
)
CURRENCY = r"(?:810|643|840|978|156|826|756|392|398|933|944)"
ACCOUNT_RE = re.compile(rf"(?<!\d)(?:[034]\d{{4}}[ .]?{CURRENCY}[ .]?\d[ .]?\d{{4}}[ .]?\d{{7}}|[34]\d{{3}} \d{CURRENCY} \d{{4}} \d{{4}} \d{{4}})(?!\d)")
ACCOUNT_LABEL_RE = re.compile(r"(?i:\b[ркл]\s?/\s?сч?|\bсч[её]т\w*|\baccount)(?![^\W\d_])[^\d\n]{0,30}(?P<value>\d{20}|\d{4}(?: \d{4}){4})(?!\d)")
BIK_RE = re.compile(r"\b(?:БИК|BIC|BIK)(?![^\W\d_])[^\d]{0,30}?(?P<value>\d{9})(?!\d)")
OGRN_RE = re.compile(r"(?:\b(?:ОГРН(?:ИП)?|OGRN(?:IP)?)|(?i:государственный\s+регистрационный\s+номер))(?![^\W\d_])[^\d]{0,40}?(?P<value>\d{15}|\d{13})(?!\d)")
OGRN_BARE_RE = re.compile(r"(?<![\d.,-])(?:\d{15}|\d{13})(?![\d-])")
BIK_BARE_RE = re.compile(r"(?<![\d.,-])04\d{7}(?![\d-])")
POSTCODE_RE = re.compile(
    r"(?<![\d.,])\b(?P<value>\d{6})(?=,?\s*(?:г\.|гор\.|город|Россия|РФ|Российская|[А-ЯЁ][а-яё-]+\s+(?:обл|край|респ)))"
)
HOUSE = r"(?:,?\s*(?:д\.|дом)?\s*\d+[а-яА-Я]?(?:/\d+)?(?:,?\s*(?:корп\.|к\.|стр\.|кв\.|квартира|оф\.|офис|пом\.|помещение|комн\.|каб\.|кабинет)\s*\d+[а-я]?|,?\s*\d+(?:-?й)?\s+этаж)*)?"
STREET_RU_RE = re.compile(
    r"\b(?:ул\.|улица|пр-т|пр-кт|просп\.|проспект|пр\.|пер\.|переулок|наб\.|набережная|б-р|бульвар|ш\.|шоссе|пл\.|площадь|проезд|мкр\.?|микрорайон)"
    r"\s*(?:[А-ЯЁ]\.\s?)*[А-ЯЁ0-9][\w-]*(?:\s+(?:[А-ЯЁ]\.\s?)*[А-ЯЁ][\w-]*)*" + HOUSE
)
STREET_RU_AFTER_RE = re.compile(
    r"\b[А-ЯЁ][а-яё-]+(?:ий|ый|ой|ая|ое|ья)\s+(?:пр-т|пр\.|просп\.|проспект|пер\.|переулок|б-р|бульвар|ш\.|шоссе|проезд|наб\.|пл\.)" + HOUSE
)
STREET_EN_RE = re.compile(
    r"\b\d{1,5}[A-Za-z]?\s+(?:[A-Z][a-z]+\s+){1,3}(?:Street|St\.|Avenue|Ave\.|Road|Rd\.|Boulevard|Blvd\.|Lane|Ln\.|Drive|Dr\.|Court|Ct\.|Way|Place|Pl\.|Square|Sq\.)"
)
SIGNATURE_RE = re.compile(r"\b(?P<value>[А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?[ \t]+[А-ЯЁ]\.[ \t]?[А-ЯЁ]\.)")
SIGNATURE_AFTER_RE = re.compile(r"(?<!\w)[А-ЯЁ]\.[ \t]?[А-ЯЁ]\.[ \t]?[А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?")

LABEL = r"(?<!\w)(?!БИК|[A-ZА-ЯЁ]{0,2}РН)[A-ZА-ЯЁ|]{2,4}[\s:;.,№]{1,5}"
DIGIT = r"[\dОOоoЗзБбl|]"
FIRST = r"[А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?"
MISREAD = [
    ("INN", re.compile(rf"(?<!\w)[А-ЯЁA-Z|]?[НH]{{2}}[\s:;.,№]{{0,5}}(?P<value>\d(?: ?{DIGIT}){{8,12}})(?!\d)")),
    ("INN", re.compile(LABEL + r"(?P<value>\d{12}|\d{10})(?!\d)")),
    ("KPP", re.compile(rf"(?<!\w)[КK]?[ПP]{{2}}[\s:;.,№]{{0,5}}(?P<value>\d(?: ?{DIGIT}){{7,9}})(?!\d)")),
    ("KPP", re.compile(LABEL + r"(?P<value>(?!04)\d{9})(?!\d)")),
    ("BIK", re.compile(rf"(?<!\w)[A-ZА-ЯЁ|]{{2,4}}[\s:;.,№]{{1,5}}(?P<value>[0ОOо]4(?: ?{DIGIT}){{7}})(?!\d)")),
    ("OGRN", re.compile(r"(?<!\d)(?:\d{13}|\d{15})(?!\d)")),
    ("OGRN", re.compile(rf"(?<!\w)[A-ZА-ЯЁ|]{{0,2}}[РP][НH](?:ИП)?[\s:;.,№]{{0,5}}(?P<value>\d(?: ?{DIGIT}){{11,15}})(?!\d)")),
    ("ACCOUNT", re.compile(r"(?<!\d)(?:\d{18,22}|[34]\d{4}(?: ?\d){13,17})(?!\d)")),
    ("SNILS", re.compile(r"СНИЛС[\s:;.,№]{0,5}(?P<value>\d[\d -]{8,14}\d)")),
    ("PASSPORT_RU", re.compile(r"(?i:паспорт\w*)[^\d\n]{0,30}(?P<value>\d[\d ]{7,12}\d)")),
    ("PHONE", re.compile(r"(?i:тел|телефон|моб|факс)\.?[\s:;.,№/]{0,8}(?P<value>[+(]?\d[\d ()-]{5,17}\d)")),
    ("PHONE", re.compile(r"(?<!\d)(?:\+ ?7|8)[ -]?\(? ?\d{3} ?\)?[ -]?\d{3}[ -]?\d{2}[ -]?\d{2}(?!\d)")),
    ("EMAIL", re.compile(r"(?:[a-z][\w+-]*\. ?)*[\w.+|-]+ ?@ ?[\w-]+(?: ?\. ?[\w/-]+)*")),
    ("PERSON", re.compile(rf"(?<!\w)(?P<value>{FIRST}[ \t]+[А-ЯЁ][.,][ \t]?[А-ЯЁ])(?!\w)")),
    ("PERSON", re.compile(rf"(?<!\w)(?P<value>{FIRST}\s+[А-ЯЁ][а-яё]+\s+[А-ЯЁ][а-яё]+(?:вич|вн|ьич)[а-яё]{{0,3}})(?!\w)")),
]


def detect_misread(text):
    for type_, pattern in MISREAD:
        for e in _regex(text, pattern, type_):
            if type_ != "PERSON" or MORPH.parse(e.value.split()[0])[0].normal_form not in TITLES:
                yield e


def _regex(text, pattern, type_, validate=None):
    group = "value" if "value" in pattern.groupindex else 0
    for m in pattern.finditer(text):
        if validate is None or validate(m.group(group)):
            yield Entity(m.start(group), m.end(group), type_, m.group(group))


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
            raw, before = m.raw_string, text[max(0, m.start - 20) : m.start]
            if CODE_BEFORE.search(before) or raw.isdigit() and not (len(raw) == 11 and raw[0] in "78") and not PHONE_LABEL.search(before):
                continue
            if (m.start, m.end) not in seen:
                seen.add((m.start, m.end))
                yield Entity(m.start, m.end, "PHONE", m.raw_string)


def detect(text):
    found = [
        *_regex(text, EMAIL_RE, "EMAIL"),
        *_regex(text, CARD_RE, "CARD", card_ok),
        *_ibans(text),
        *_regex(text, INN_PAIR_RE, "INN", inn_ok),
        *_regex(text, INN_LABEL_RE, "INN", inn_ok),
        *_regex(text, SNILS_RE, "SNILS", snils_ok),
        *_regex(text, PASSPORT_RU_RE, "PASSPORT_RU"),
        *_regex(text, SSN_RE, "SSN"),
        *_phones(text),
        *_regex(text, KPP_PAIR_RE, "KPP"),
        *_regex(text, KPP_LABEL_RE, "KPP"),
        *_regex(text, ACCOUNT_RE, "ACCOUNT"),
        *_regex(text, ACCOUNT_LABEL_RE, "ACCOUNT"),
        *_regex(text, BIK_RE, "BIK"),
        *_regex(text, OGRN_RE, "OGRN"),
        *_regex(text, OGRN_BARE_RE, "OGRN", ogrn_ok),
        *_regex(text, BIK_BARE_RE, "BIK"),
        *_regex(text, ORG_RE, "ORG"),
        *_regex(text, ORG_BARE_RE, "ORG", lambda s: MORPH.parse(s.split()[0])[0].normal_form not in TITLES),
        *_regex(text, BRANCH_RE, "ORG"),
        *_regex(text, ORG_FULL_RE, "ORG"),
        *_regex(text, POSTCODE_RE, "ADDRESS"),
        *_regex(text, STREET_RU_RE, "ADDRESS"),
        *_regex(text, STREET_RU_AFTER_RE, "ADDRESS"),
        *_regex(text, STREET_EN_RE, "ADDRESS"),
        *_regex(text, CITY_RE, "LOCATION", lambda s: not MORPH.word_is_known(s) or any("Geox" in p.tag for p in MORPH.parse(s))),
        *_regex(text, SIGNATURE_RE, "PERSON", lambda s: MORPH.parse(s.split()[0])[0].normal_form not in TITLES),
        *_regex(
            text,
            SIGNATURE_AFTER_RE,
            "PERSON",
            lambda s: not (
                MORPH.word_is_known(word := re.findall(r"[А-ЯЁа-яё]+", s)[-1])
                and not any(tag in p.tag for p in MORPH.parse(word) for tag in ("Surn", "Name"))
                and (
                    {"NOUN", "inan"} in MORPH.parse(word)[0].tag
                    or MORPH.parse(word)[0].tag.POS in ("ADJF", "ADJS") and MORPH.parse(word)[0].tag.number == "plur"
                )
            ),
        ),
    ]
    return sorted(found, key=lambda e: (e.start, e.end))
