import re
from functools import cache

import spacy
from phonenumbers.geodata.locale import LOCALE_DATA

from engine.detect.rules import MORPH, TITLES
from engine.entities import Entity
from engine.placeholders import WORDS, lemma

MODELS = {"en": "en_core_web_sm", "ru": "ru_core_news_sm"}
LABELS = {"PERSON": "PERSON", "PER": "PERSON", "GPE": "LOCATION", "LOC": "LOCATION", "FAC": "LOCATION"}
UNUSED = ["tagger", "parser", "attribute_ruler", "lemmatizer", "morphologizer", "senter"]
SEGMENTS = {"ru": re.compile(r"[А-Яа-яЁё][^A-Za-z\n]*"), "en": re.compile(r"[A-Za-z][^А-Яа-яЁё\n]*")}
COUNTRIES = {
    " ".join(lemma(word) for word in WORDS.findall(names[names[language][1:]] if names[language].startswith("*") else names[language]))
    for names in LOCALE_DATA.values()
    for language in ("aa", "ru")
    if language in names
} | {
    "россия", "российский федерация", "рф", "сша", "соединить штат америка", "ес", "европейский союз", "снг",
    "russia", "russian federation", "us", "usa", "u s", "united states", "america", "uk", "united kingdom", "eu", "european union",
}
NAME_TAGS = {"PERSON": ("Name", "Surn", "Patr"), "LOCATION": ("Geox",)}
NOT_SURNAME = {"ADJF", "ADJS", "PRTF", "PRTS", "VERB", "INFN", "PREP", "CONJ", "PRCL", "NPRO", "ADVB", "NUMR"}
WORD_BEFORE = re.compile(r"([А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?)[ \t]+$")
NEXT_CAPITALIZED = re.compile(r"[ \t]+[A-Z0-9]")
INITIALS_END = re.compile(r"\S+(?:[ \t]+\S+)*?[ \t]+(?:[A-ZА-ЯЁ]\.[ \t-]?)*[A-ZА-ЯЁ]\.(?=\s|$)")
SMALL_WORD_END = re.compile(r"[\s-]+([а-яё]+)$")
WORD_AFTER = re.compile(r"^[ \t]+([А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?)")


@cache
def model(language):
    return spacy.load(MODELS[language], exclude=UNUSED)


def load():
    for language in MODELS:
        model(language)


def detect(text):
    found = []
    for language, pattern in SEGMENTS.items():
        for segment in pattern.finditer(text):
            chunk = segment.group()
            if language == "en" and len(WORDS.findall(chunk)) < 2:
                continue
            for ent in model(language)(chunk).ents:
                type_ = LABELS.get(ent.label_)
                if not type_:
                    continue
                groups = [[]]
                for token in ent:
                    if token.is_space or token.text in (",", ";"):
                        groups.append([])
                    else:
                        groups[-1].append(token)
                for group in groups:
                    words = [token for token in group if any(c.isalpha() for c in token.text)]
                    if not words:
                        continue
                    start, end = words[0].idx, words[-1].idx + len(words[-1].text)
                    while not chunk[start].isalnum():
                        start += 1
                    while not (chunk[end - 1].isalnum() or chunk[end - 1] == "."):
                        end -= 1
                    if type_ == "PERSON" and (initials := INITIALS_END.match(chunk[start:end])):
                        end = start + initials.end()
                    while type_ == "LOCATION" and (tail := SMALL_WORD_END.search(chunk[start:end])) and MORPH.parse(tail.group(1))[0].tag.POS in ("CONJ", "PREP", "PRCL"):
                        end = start + tail.start()
                    value = chunk[start:end]
                    if len(value) < 3 or not any(c.isupper() for c in value) or any(c.isdigit() for c in value):
                        continue
                    if type_ == "LOCATION" and " ".join(lemma(word) for word in WORDS.findall(value)) in COUNTRIES:
                        continue
                    parts = re.findall(r"\w+", value)
                    if type_ == "PERSON" and lemma(parts[0]) in TITLES:
                        continue
                    if language == "en" and not value.endswith(".") and (NEXT_CAPITALIZED.match(chunk[end:]) or type_ == "PERSON" and len(parts) == 1):
                        continue
                    if value.isupper() and (len(parts) == 1 or max(map(len, parts)) <= 3) and not any("Geox" in p.tag for p in MORPH.parse(parts[0])):
                        continue
                    if language == "ru" and (len(parts) == 1 or type_ == "PERSON") and all(MORPH.word_is_known(w) for w in parts):
                        if not any(tag in p.tag for w in parts for p in MORPH.parse(w) for tag in NAME_TAGS[type_]):
                            continue
                    if language == "ru" and type_ == "PERSON" and all(
                        "Name" in MORPH.parse(w)[0].tag or "Patr" in MORPH.parse(w)[0].tag for w in parts
                    ):
                        for match, before in ((WORD_BEFORE.search(chunk[:start]), True), (WORD_AFTER.search(chunk[end:]), False)):
                            if not match:
                                continue
                            parse = MORPH.parse(match.group(1))[0]
                            if parse.normal_form in TITLES or parse.tag.POS in NOT_SURNAME or "Name" in parse.tag or "Patr" in parse.tag:
                                continue
                            if before:
                                start = match.start(1)
                            else:
                                end += match.end(1)
                            value = chunk[start:end]
                            break
                    found.append(Entity(segment.start() + start, segment.start() + end, type_, value))

    merged = []
    for e in sorted(found, key=lambda e: e.start):
        last = merged[-1] if merged else None
        if last and last.type == e.type == "PERSON" and last.end <= e.start and not text[last.end : e.start].strip(" \t"):
            merged[-1] = Entity(last.start, e.end, "PERSON", text[last.start : e.end])
        else:
            merged.append(e)
    return merged
