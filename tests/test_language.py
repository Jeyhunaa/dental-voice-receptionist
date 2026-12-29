from datetime import date

import pytest

from receptionist.language.speech import number_to_words, speakable, split_sentences
from receptionist.language.text import (
    fold,
    is_clear_no,
    is_clear_yes,
    names_match,
    normalize_phone,
    stems,
)
from receptionist.logging_setup import mask_phones


def test_fold_handles_azerbaijani_letters_and_turkish_spellings() -> None:
    assert fold("ƏLİ İşıq, çox DƏYİL?") == "eli isiq cox deyil"
    assert fold("çok değil") == "cox deyil"
    assert stems("Müştəri nömrəsi") == "muste nomre"


@pytest.mark.parametrize(
    "text", ["Bəli", "hə, düzdür", "Bəli, təsdiq edirəm", "beli", "olar", "tamam"]
)
def test_clear_yes(text: str) -> None:
    assert is_clear_yes(text)


@pytest.mark.parametrize(
    "text",
    [
        "Bəli, amma saat 5-ə",
        "yox",
        "olar?",
        "bəli ləğv edin",
        "deyil",
        "hə yaxşı başqa gün olsun",
        "",
        "bəli 16:00",
    ],
)
def test_ambiguous_replies_are_not_a_yes(text: str) -> None:
    assert not is_clear_yes(text)


def test_cancel_words_confirm_only_a_cancellation() -> None:
    assert is_clear_yes("bəli, ləğv edin", cancelling=True)


def test_clear_no() -> None:
    assert is_clear_no("yox, lazım deyil")
    assert not is_clear_no("yox, sabah saat 4 olsun")


@pytest.mark.parametrize(
    "raw", ["050 123 45 67", "+994501234567", "00994 50 123-45-67", "501234567"]
)
def test_phone_formats(raw: str) -> None:
    assert normalize_phone(raw) == "+994501234567"


@pytest.mark.parametrize("raw", ["12345", "050 123 45 6", "050 123 45 678", ""])
def test_invalid_phones(raw: str) -> None:
    assert normalize_phone(raw) is None


def test_names_tolerate_small_recognition_errors_only() -> None:
    assert names_match("Leyla Həsənova", "leyla hesenova")
    assert names_match("Leyla Həsənova", "Həsənova Leyla")
    assert not names_match("Leyla Həsənova", "Leyla Məmmədova")
    assert not names_match("Leyla Həsənova", "Leyla")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("14:30-da", "on dörd otuzda"),
        ("09:05", "doqquz beş"),
        ("100–180 manat", "yüz ilə yüz səksən manat arası"),
        ("1200 AZN", "min iki yüz manat"),
        ("kod 482903", "kod qırx səkkiz, iyirmi doqquz, sıfır üç"),
        ("050 123 45 07", "sıfır əlli, yüz iyirmi üç, qırx beş, sıfır yeddi"),
        ("103 nömrəsi", "yüz üç nömrəsi"),
        ("Dr. Aysel", "doktor Aysel"),
    ],
)
def test_speakable(text: str, expected: str) -> None:
    assert speakable(text) == expected


def test_large_numbers() -> None:
    assert number_to_words(2026) == "iki min iyirmi altı"


def test_sentence_split_keeps_doctor_title_together() -> None:
    done, rest = split_sentences("Dr. Aysel qəbul edir. Hansı gün? Sab")
    assert done == ["Dr. Aysel qəbul edir.", "Hansı gün?"]
    assert rest == "Sab"


def test_logs_mask_phone_numbers() -> None:
    assert mask_phones("zəng: +994 50 123 45 67") == "zəng: ***67"
    assert date.today().isoformat() in mask_phones(date.today().isoformat())
