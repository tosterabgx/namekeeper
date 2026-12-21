import re
from functools import cache

import spacy

from engine.entities import Entity

MODELS = {"en": "en_core_web_sm", "ru": "ru_core_news_sm"}
LABELS = {"PERSON": "PERSON", "PER": "PERSON", "GPE": "LOCATION", "LOC": "LOCATION", "FAC": "LOCATION"}
UNUSED = ["tagger", "parser", "attribute_ruler", "lemmatizer", "morphologizer", "senter"]
SEGMENTS = {"ru": re.compile(r"[А-Яа-яЁё][^A-Za-z\n]*"), "en": re.compile(r"[A-Za-z][^А-Яа-яЁё\n]*")}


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
            for ent in model(language)(chunk).ents:
                type_ = LABELS.get(ent.label_)
                if not type_:
                    continue
                groups = [[]]
                for token in ent:
                    if token.is_space:
                        groups.append([])
                    else:
                        groups[-1].append(token)
                for group in groups:
                    words = [token for token in group if any(c.isalpha() for c in token.text)]
                    if not words:
                        continue
                    start, end = words[0].idx, words[-1].idx + len(words[-1].text)
                    value = chunk[start:end]
                    if len(value) > 1 and any(c.isupper() for c in value):
                        found.append(Entity(segment.start() + start, segment.start() + end, type_, value))
    return found
