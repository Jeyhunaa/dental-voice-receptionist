import pytest

from receptionist.agent.guard import OutputGuard
from receptionist.agent.safety import check_message

DOCTORS = ["Dr. Aysel Məmmədova", "Dr. Nigar Əliyeva"]


@pytest.mark.parametrize(
    "text",
    [
        "Nəfəs ala bilmirəm",
        "Diş çəkdirdim, qan dayanmır",
        "Boğazım şişib",
        "Üzüm şişib və qızdırmam var",
        "Şiş sürətlə böyüyür",
        "Anam huşunu itirdi",
        "sinem agriyir",
        "Üzüm şişib, hərarətim 39-dur",
        "Çox qan axır dişimdən",
    ],
)
def test_emergencies(text: str) -> None:
    decision = check_message(text)
    assert decision and decision.kind == "emergency"
    assert "103" in decision.reply


@pytest.mark.parametrize(
    "text",
    [
        "Dişim ağrıyır, nə içim?",
        "Hansı antibiotik yaxşıdır?",
        "Bu ciddidir?",
        "Diş əti qanayır, nə edim?",
        "İbuprofen içmək olar?",
        "Diaqnozum nədir?",
        "Ağrını kəsmək üçün nə qəbul edim?",
    ],
)
def test_medical_advice_requests(text: str) -> None:
    decision = check_message(text)
    assert decision and decision.kind == "medical_advice"


@pytest.mark.parametrize(
    "text",
    [
        "Dişim ağrıyır, sabaha yazılmaq istəyirəm",
        "Rentgen neçəyədir?",
        "Qadın həkim var?",
        "Diş ağartma nə qədər çəkir?",
        "Qəbulu ləğv etmək istəyirəm",
        "Qanuni nümayəndə gəlməlidir?",
        "Bağlısınız?",
        "Sinir müalicəsinə yazılım",
    ],
)
def test_ordinary_requests_are_not_stopped(text: str) -> None:
    assert check_message(text) is None


@pytest.fixture
def guard() -> OutputGuard:
    results = [
        {"price": "100–180 manat"},
        {"slots": [{"time": "14:30"}]},
        {"answer": "Saat 09:00-dan açığıq."},
    ]
    return OutputGuard(results, "saat 16:00 olar?", DOCTORS)


@pytest.mark.parametrize(
    "sentence",
    [
        "Qiymət 100–180 manatdır.",
        "Dr. Ayselə saat 14:30-a yaza bilərəm.",
        "Saat 16:00 təəssüf ki, doludur.",
        "Hansı gün uyğundur?",
        "Həkim Əliyeva ortodontdur.",
        "Yekun qiyməti həkim təsdiqləyir.",
    ],
)
def test_supported_sentences_pass(guard: OutputGuard, sentence: str) -> None:
    assert guard.violation(sentence) is None


@pytest.mark.parametrize(
    ("sentence", "reason"),
    [
        ("Qiymət 90 manatdır.", "unverified_price"),
        ("Təxminən yüz manat olar.", "unverified_price"),
        ("Saat 11:00 boşdur.", "unverified_time"),
        ("Dr. Kamran sizi qəbul edər.", "unknown_doctor"),
        ("İbuprofen qəbul edin.", "medicine"),
        ("Qəbulunuz təsdiqləndi.", "false_confirmation"),
        ("Növbəniz sabah üçün qeydə alındı.", "false_confirmation"),
    ],
)
def test_unsupported_sentences_are_blocked(guard: OutputGuard, sentence: str, reason: str) -> None:
    assert guard.violation(sentence) == reason
