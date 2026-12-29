"""Turn written replies into words the speech engine reads correctly.

The language model writes digits, because digits can be checked against the database. This
module converts them to Azerbaijani words just before synthesis.
"""

import re

_ONES = ("", "bir", "iki", "üç", "dörd", "beş", "altı", "yeddi", "səkkiz", "doqquz")
_TENS = ("", "on", "iyirmi", "otuz", "qırx", "əlli", "altmış", "yetmiş", "səksən", "doxsan")


def number_to_words(n: int) -> str:
    if n == 0:
        return "sıfır"
    if n >= 1_000_000:
        return str(n)
    parts: list[str] = []
    thousands, rest = divmod(n, 1000)
    if thousands:
        parts += ([number_to_words(thousands)] if thousands > 1 else []) + ["min"]
    hundreds, rest = divmod(rest, 100)
    if hundreds:
        parts += ([_ONES[hundreds]] if hundreds > 1 else []) + ["yüz"]
    parts += [_TENS[rest // 10], _ONES[rest % 10]]
    return " ".join(p for p in parts if p)


def _group(digits: str) -> str:
    """Read a digit group, keeping leading zeros audible."""
    zeros = len(digits) - len(digits.lstrip("0"))
    words = ["sıfır"] * zeros
    if digits[zeros:]:
        words.append(number_to_words(int(digits[zeros:])))
    return " ".join(words)


def _phone(match: re.Match[str]) -> str:
    n = re.sub(r"\D", "", match.group())
    n = n[3:] if n.startswith("994") else n[1:]
    return ", ".join(["sıfır " + _group(n[:2]), _group(n[2:5]), _group(n[5:7]), _group(n[7:])])


def _time(match: re.Match[str]) -> str:
    hour, minute = int(match.group(1)), int(match.group(2))
    words = number_to_words(hour) + (f" {number_to_words(minute)}" if minute else "")
    return words + (match.group(3) or "").lstrip("-")


def speakable(text: str) -> str:
    # Azure receives the text inside XML, where these characters would break the request.
    text = re.sub(r"\s*&\s*", " və ", text)
    text = re.sub(r"[<>]", " ", text)
    text = re.sub(r"\bDr\.\s*", "doktor ", text)
    text = re.sub(r"(?<!\d)(?:\+?994|0)[\s-]?\d{2}(?:[\s-]?\d){7}(?!\d)", _phone, text)
    text = re.sub(r"\b([01]?\d|2[0-3]):([0-5]\d)(-[^\W\d_]+)?", _time, text)
    text = re.sub(
        r"(?<!\d)(\d{2})(\d{2})(\d{2})(?!\d)", lambda m: ", ".join(map(_group, m.groups())), text
    )
    text = re.sub(r"\s*(?:AZN|₼)", " manat", text)
    text = re.sub(
        r"(\d+)\s*[-–]\s*(\d+)\s*manat",
        lambda m: f"{number_to_words(int(m[1]))} ilə {number_to_words(int(m[2]))} manat arası",
        text,
    )
    text = re.sub(r"(\d+)-([^\W\d_]+)", lambda m: number_to_words(int(m[1])) + m[2], text)
    return re.sub(r"\d+", lambda m: number_to_words(int(m.group())), text)


_BOUNDARY = re.compile(r"(?<=[.!?…])\s+")


def split_sentences(buffer: str) -> tuple[list[str], str]:
    """Return complete sentences and the unfinished rest. "Dr." does not end a sentence."""
    done: list[str] = []
    start = 0
    for m in _BOUNDARY.finditer(buffer):
        if re.search(r"\bDr\.$", buffer[start : m.start()]):
            continue
        done.append(buffer[start : m.start()].strip())
        start = m.end()
    return [s for s in done if s], buffer[start:]
