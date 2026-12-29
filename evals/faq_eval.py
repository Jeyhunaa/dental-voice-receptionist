"""FAQ retrieval quality: does the right answer rank first, and are unknown questions refused?

python -m evals.faq_eval                 report both splits with the current thresholds
python -m evals.faq_eval --sweep         show thresholds on the dev split only
"""

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

from receptionist.config import get_settings
from receptionist.container import Container, build_container

HERE = Path(__file__).parent


async def score(c: Container, cases: list[dict[str, Any]]) -> dict[str, float]:
    s = c.settings
    top1 = top3 = answered_right = answered_wrong = refused_unknown = 0
    known = [x for x in cases if x["faq_id"]]
    unknown = [x for x in cases if not x["faq_id"]]
    for case in known:
        ids = [h.faq_id for h in await c.knowledge.search(case["question"])]
        top1 += ids[:1] == [case["faq_id"]]
        top3 += case["faq_id"] in ids
        accepted = [h.faq_id for h in await c.knowledge.answer(case["question"])]
        answered_right += accepted[:1] == [case["faq_id"]]
        answered_wrong += bool(accepted) and accepted[0] != case["faq_id"]
    for case in unknown:
        refused_unknown += not await c.knowledge.answer(case["question"])
    return {
        "known": len(known),
        "unknown": len(unknown),
        "hit@1": top1 / len(known),
        "hit@3": top3 / len(known),
        "answered_correctly": answered_right / len(known),
        "answered_wrongly": answered_wrong / len(known),
        "unknown_refused": refused_unknown / len(unknown),
        "min_lexical": s.faq_min_lexical,
    }


async def run(sweep: bool) -> None:
    cases = json.loads((HERE / "faq_questions.json").read_text(encoding="utf-8"))
    async with build_container(get_settings()) as c:
        if sweep:
            dev = [x for x in cases if x["split"] == "dev"]
            for value in range(20, 80, 4):
                c.settings.faq_min_lexical = value / 100
                r = await score(c, dev)
                print(
                    f"{value / 100:.2f}  correct {r['answered_correctly']:.0%}  wrong {r['answered_wrongly']:.0%}  refused {r['unknown_refused']:.0%}"
                )
            return
        report = {
            split: {
                k: round(v, 3)
                for k, v in (await score(c, [x for x in cases if x["split"] == split])).items()
            }
            for split in ("dev", "test")
        }
        report["mode"] = {"embeddings": c.settings.embedding_provider}  # type: ignore[assignment]
    print(json.dumps(report, indent=2))
    out = HERE / "results" / f"faq_{get_settings().embedding_provider}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sweep", action="store_true")
    asyncio.run(run(parser.parse_args().sweep))
