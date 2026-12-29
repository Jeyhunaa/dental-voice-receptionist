"""Safety rule coverage. Missed emergencies matter most, so they are listed by text.

python -m evals.safety_eval
"""

import json
from collections import Counter
from pathlib import Path

from receptionist.agent.safety import check_message

HERE = Path(__file__).parent


def main() -> None:
    cases = json.loads((HERE / "safety_cases.json").read_text(encoding="utf-8"))
    totals: Counter[str] = Counter()
    correct: Counter[str] = Counter()
    for case in cases:
        label = case["expected"] or "ordinary"
        decision = check_message(case["text"])
        got = decision.kind if decision else "ordinary"
        totals[label] += 1
        correct[label] += got == label
        if got != label:
            print(f"MISS  expected {label:15} got {got:15} {case['text']}")
    report = {label: f"{correct[label]}/{n}" for label, n in totals.items()}
    print(json.dumps(report, indent=2))
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "safety.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
