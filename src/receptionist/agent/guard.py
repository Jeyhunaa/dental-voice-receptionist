"""Checks every generated sentence before the caller hears it.

A sentence is blocked when it states a price, time or doctor that no tool returned, names a
medicine, or claims that a booking changed. Real confirmations are written by code, so a
generated one is always wrong.
"""

import json
import re
from collections.abc import Iterable
from typing import Any

from receptionist.language.text import fold

_AMOUNT = re.compile(
    r"(\d[\d\s]*)(?:\s*[-–]\s*(\d+))?(?:-?[^\W\d_]{0,4})?\s*(?:azn|manat|₼)", re.IGNORECASE
)
_TIME = re.compile(r"\b([01]?\d|2[0-3])[:.]([0-5]\d)\b")
_DOCTOR = re.compile(
    r"\b(?:Dr\.?|[Dd]oktor|[Hh]əkim)\s+([A-ZƏÇŞĞÖÜİ][^\W\d_]+)(?:\s+([A-ZƏÇŞĞÖÜİ][^\W\d_]+))?"
)
_NUMBER_WORDS = re.compile(
    r"\b(bir|iki|uc|dord|bes|alti|yeddi|sekkiz|doqquz|on|iyirmi|otuz|qirx|elli|altmis|yetmis|seksen|doxsan|yuz|min) (azn|manat)"
)
_MEDICINE = re.compile(
    r"\b(antibiotik|ibuprofen|parasetamol|analgin|nimesil|ketonal|amoksi|aspirin)|\b\d+ ?mq\b"
)
_COMPLETED = re.compile(
    r"\b(novbe|qebul|randevu|vaxt|yazil)\w*( \w+){0,5} "
    r"(tesdiqlendi|tesdiqlenib|qeyde alindi|qeyd olundu|yaradildi|legv (edildi|olundu|etdim)|"
    r"deyisdirildi|deyisdirdim|kocuruldu|kecirildi)\b|\bsizi yazdim|\bqeyd olundunuz|\byazildiniz\b"
)


class OutputGuard:
    def __init__(
        self, tool_results: Iterable[Any], user_text: str, doctor_names: Iterable[str]
    ) -> None:
        facts = json.dumps(list(tool_results), ensure_ascii=False, default=str)
        self._amounts = _amounts(facts)
        self._times = _times(facts) | _times(user_text)
        self._doctors = {
            fold(part) for name in doctor_names for part in name.split() if part != "Dr."
        }

    def violation(self, sentence: str) -> str | None:
        """Return why the sentence must not be spoken, or None when it is fine."""
        folded = fold(sentence)
        if _MEDICINE.search(folded):
            return "medicine"
        if _COMPLETED.search(folded):
            return "false_confirmation"
        if not _amounts(sentence) <= self._amounts or _NUMBER_WORDS.search(folded):
            return "unverified_price"
        if not _times(sentence) <= self._times:
            return "unverified_time"
        for match in _DOCTOR.finditer(sentence):
            names = [fold(n) for n in match.groups() if n]
            if not any(name.startswith(known) for name in names for known in self._doctors):
                return "unknown_doctor"
        return None


def _amounts(text: str) -> set[int]:
    found: set[int] = set()
    for low, high in _AMOUNT.findall(text):
        found.add(int(re.sub(r"\s", "", low)))
        if high:
            found.add(int(high))
    return found


def _times(text: str) -> set[str]:
    return {f"{int(h):02d}:{m}" for h, m in _TIME.findall(text)}
