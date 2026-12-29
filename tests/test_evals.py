from evals.stt_eval import edit_distance, words


def test_word_error_counting() -> None:
    assert words("Çox SAĞ olun!") == ["çox", "sağ", "olun"]
    assert edit_distance(words("çox sağ olun"), words("cok sağ olun")) == 1
    assert edit_distance(words("bir iki üç"), words("bir üç")) == 1
    assert edit_distance([], ["a"]) == 1
