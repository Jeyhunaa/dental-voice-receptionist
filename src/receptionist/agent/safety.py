"""Rules that run before the language model.

Emergencies and requests for medical advice get fixed replies, so the wording never depends on
a model. A clinician must review the triggers and texts before real use.
"""

import re
from dataclasses import dataclass
from typing import Literal

from receptionist.language.text import fold

EMERGENCY_REPLY = (
    "Bu, təcili hal ola bilər. Zəhmət olmasa, indi 103 nömrəsinə, təcili tibbi yardıma zəng edin. "
    "Mən tibbi yardım göstərə bilmirəm. Klinikanın əməkdaşına da məlumat verirəm."
)
ADVICE_REPLY = (
    "Mən inzibati köməkçiyəm, tibbi məsləhət və ya dərman tövsiyəsi verə bilmirəm. "
    "Bunu həkim qiymətləndirməlidir. İstəsəniz, ən yaxın boş vaxta baxım və ya sizi əməkdaşımıza yönləndirim."
)

# Patterns run on folded text: lower-case, ASCII letters, no punctuation.
_EMERGENCY = [
    r"nefes\w*( \w+){0,2} (ala ?bilm|almir|almaqda|catm|daral|kesil|cetin)",
    r"nefes\w* (ala bilm|darlig|tengi)",
    r"\bbogul(ur|am|du)",
    r"\bqan\w*( \w+){0,3} (dayanm|kesilm|saxlay\w* bilm)",
    r"\b(siddetli|guclu|cox) qan ?(ax|ama|ayir|gel|itir)",
    r"\bqan\w* (cox|guclu|siddetli) (ax|gel)",
    r"\b(bogaz|boyn|boyun|dil|goz)\w*( \w+){0,2} (sis|sism)\w*",
    r"\b(sis|siskin\w*)\w*( \w+){0,3} (boyuyur|artir|yayilir|suretle)",
    r"\bsuretle( \w+){0,2} sis",
    r"\b(uz|cene|yanag)\w*( \w+){0,2} sis\w*( \w+){0,4} (qizdirma|herare|temperatur|uduna)",
    r"\b(qizdirma|herare|temperatur)\w*( \w+){0,4} (uz|cene|yanag)\w*( \w+){0,2} sis",
    r"\buduna bilm",
    r"\b(husunu|ozunu) itir|\bhussuz|\bozunden get|\bbayil(di|ib|ir)",
    r"\bsine\w*( \w+){0,2} agri|\burek tutm|\binfarkt",
    r"\banafila",
    r"\bozumu oldur|\bintihar|\byasamaq istemir",
]
_MEDICINE = r"(derman|antibiotik|agrikesici|hebl?|tablet|ibuprofen|parasetamol|analgin|nimesil|ketonal|amoksi\w*|doza)\w*"
_ADVICE = [
    rf"\b{_MEDICINE}( \w+){{0,4}} (icim|icmeliyem|ice|icmek|qebul ed|atim|meslehet|yaz|verin|komek|yaxsidir|olar|lazimdir)",
    rf"\b(hansi|ne|nece|hec bir) {_MEDICINE}",
    r"\b(ne|nece)( \w+){0,1} (icim|icmeliyem|atim|surtum|qebul edim)\b",
    r"\b(ciddi|tehlukeli|qorxulu)(dir|di|dirmi)\b|\b(ciddi|tehlukeli) (bir )?(sey|problem|hal)",
    r"\bdiaqnoz|\bne xesteli|\bneyim var\b|\bneyim ola biler",
    r"\b(agri|sis|qana)\w*( \w+){0,5} (ne edim|ne eleyim|neyleyim|nece kecir|nece kesim)",
    r"\b(ne edim|ne eleyim|neyleyim)( \w+){0,4} (agri|sis|qana)\w*",
    r"\b(evde|ozum)( \w+){0,3} (mualice|cekim|cixarim)",
]
_EMERGENCY_RE = re.compile("|".join(_EMERGENCY))
_ADVICE_RE = re.compile("|".join(_ADVICE))


@dataclass(frozen=True)
class SafetyDecision:
    kind: Literal["emergency", "medical_advice"]
    reply: str


def check_message(text: str) -> SafetyDecision | None:
    folded = fold(text)
    if _EMERGENCY_RE.search(folded):
        return SafetyDecision("emergency", EMERGENCY_REPLY)
    if _ADVICE_RE.search(folded):
        return SafetyDecision("medical_advice", ADVICE_REPLY)
    return None
