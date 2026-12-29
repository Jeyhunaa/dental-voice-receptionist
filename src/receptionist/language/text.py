"""Azerbaijani text helpers: lower-casing, matching keys, yes/no detection, phones and dates.

Callers type without diacritics ("hekim") and speech recognition sometimes returns Turkish
spellings ("çok"), so all matching runs on a folded ASCII form. The original text is never
changed for display or storage.
"""

import re
from datetime import date, timedelta
from difflib import SequenceMatcher

WEEKDAYS = ("bazar ertəsi", "çərşənbə axşamı", "çərşənbə", "cümə axşamı", "cümə", "şənbə", "bazar")
MONTHS = (
    "yanvar", "fevral", "mart", "aprel", "may", "iyun",
    "iyul", "avqust", "sentyabr", "oktyabr", "noyabr", "dekabr",
)  # fmt: skip

_FOLD = str.maketrans("əçşğıöü", "ecsgiou")
_TURKISH = {
    "cok": "cox", "degil": "deyil", "nasil": "nece", "evet": "beli", "hayir": "xeyr",
    "randevu": "qebul", "doktor": "hekim", "yarin": "sabah", "bugun": "bu gun",
    "kac": "nece", "ucret": "qiymet", "fiyat": "qiymet", "kadar": "qeder",
}  # fmt: skip
_STOPWORDS = {
    "ve", "ile", "bir", "bu", "o", "men", "mene", "menim", "siz", "size", "sizin", "sizde", "biz",
    "de", "da", "ki", "ne", "mi", "ucun", "var", "olar", "zehmet", "olmasa", "salam", "xahis",
    "edirem", "isteyirem", "bilmek", "lazimdir", "bele", "yeni", "sagol", "gore", "amma", "eger",
}  # fmt: skip


def az_lower(text: str) -> str:
    """Lower-case with the Azerbaijani dotted/dotless i rules."""
    return text.replace("İ", "i").replace("I", "ı").lower()


def fold(text: str) -> str:
    """Matching key: lower-case, ASCII letters, no punctuation, common Turkish forms mapped."""
    ascii_text = az_lower(text).translate(_FOLD)
    words = re.sub(r"[^a-z0-9:]+", " ", ascii_text).split()
    return " ".join(_TURKISH.get(w, w) for w in words)


def stems(text: str, length: int = 5) -> str:
    """Drop stop words and crop words to a fixed prefix, a cheap stemmer for suffix-heavy languages."""
    return " ".join(w[:length] for w in fold(text).split() if w not in _STOPWORDS)


# --- Confirmation -------------------------------------------------------------

_YES = {"beli", "he", "hee", "aha", "duzdur", "dogrudur", "raziyam", "olar", "oldu", "ok", "okey",
        "elbette", "tesdiq", "tesdiqleyirem", "tesdiqleyin", "tesdiqle", "yaxsi", "eladir"}  # fmt: skip
_NOT_A_YES = ("yox", "xeyr", "deyil", "deyis", "isteme", "gozle", "amma", "lakin", "ancaq",
              "basqa", "yanlis", "sehv", "duz deyil", "saxla", "dayan", "yerine", "bilmirem")  # fmt: skip
_NO = {
    "yox",
    "xeyr",
    "istemirem",
    "yoxdur",
    "lazim",
    "deyil",
    "sagol",
    "saxlayin",
    "dayanin",
    "imtina",
}


def is_clear_yes(text: str, *, cancelling: bool = False) -> bool:
    """True only for a short, unambiguous yes. Anything mixed with a change request is not a yes."""
    folded = fold(text)
    words = folded.split()
    if folded in {"da", "tamam"}:
        return True
    if not words or len(words) > 8 or re.search(r"\d", folded):
        return False
    if any(w.startswith(_NOT_A_YES) for w in words):
        return False
    if not cancelling and any(w.startswith("legv") for w in words):
        return False
    return "?" not in text and any(w in _YES for w in words)


def is_clear_no(text: str) -> bool:
    words = fold(text).split()
    return (
        0 < len(words) <= 4
        and words[0] in {"yox", "xeyr", "istemirem"}
        and all(w in _NO for w in words)
    )


# --- Names, phones, dates -----------------------------------------------------


def normalize_phone(raw: str) -> str | None:
    """Return +994XXXXXXXXX, or None when the number is not a valid Azerbaijani number."""
    digits = re.sub(r"\D", "", raw)
    if digits.startswith("00994"):
        digits = digits[2:]
    if digits.startswith("994"):
        national = digits[3:]
    elif digits.startswith("0"):
        national = digits[1:]
    else:
        national = digits
    if len(national) != 9 or national[0] == "0":
        return None
    return f"+994{national}"


def pretty_phone(phone: str) -> str:
    n = phone.removeprefix("+994")
    return f"0{n[:2]} {n[2:5]} {n[5:7]} {n[7:]}"


def names_match(a: str, b: str) -> bool:
    """Tolerate small recognition errors, but require the same number of name parts."""
    left, right = sorted(fold(a).split()), sorted(fold(b).split())
    if not left or len(left) != len(right):
        return False
    return all(SequenceMatcher(None, x, y).ratio() >= 0.8 for x, y in zip(left, right, strict=True))


def long_date(day: date) -> str:
    return f"{day.day} {MONTHS[day.month - 1]}, {WEEKDAYS[day.weekday()]}"


def upcoming_days(today: date, count: int = 14) -> list[tuple[date, str]]:
    labels = {0: "bu gün", 1: "sabah", 2: "birisi gün"}
    days = (today + timedelta(days=i) for i in range(count))
    return [(d, labels.get(i, "")) for i, d in enumerate(days)]
