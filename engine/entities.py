from dataclasses import dataclass


@dataclass(frozen=True)
class Entity:
    start: int
    end: int
    type: str
    value: str
