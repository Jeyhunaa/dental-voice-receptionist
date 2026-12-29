"""Azerbaijani speech recognition: word error rate and delay on your own recordings.

1. Record each phrase of speech_phrases.json as evals/recordings/<speaker>/<id>.wav
   (16-bit mono WAV). Ask every speaker for permission; recordings are ignored by Git.
2. python -m evals.stt_eval --provider soniox
   python -m evals.stt_eval --provider azure
"""

import argparse
import asyncio
import json
import statistics
import time
import wave
from pathlib import Path
from typing import Any

from receptionist.config import get_settings, secret
from receptionist.language.text import az_lower

HERE = Path(__file__).parent


def words(text: str) -> list[str]:
    """Strict comparison: letters like ə and ş count, punctuation and case do not."""
    return "".join(ch if ch.isalnum() else " " for ch in az_lower(text)).split()


def edit_distance(reference: list[str], heard: list[str]) -> int:
    row = list(range(len(heard) + 1))
    for i, r in enumerate(reference, 1):
        previous, row[0] = row[0], i
        for j, h in enumerate(heard, 1):
            previous, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, previous + (r != h))
    return row[-1]


def create_stt(provider: str, session: Any) -> Any:
    if provider == "azure":
        from livekit.plugins import azure

        settings = get_settings()
        return azure.STT(
            speech_key=secret(settings.azure_speech_key),
            speech_region=settings.azure_speech_region,
            language="az-AZ",
        )
    from livekit.plugins import soniox

    settings = get_settings()
    return soniox.STT(
        api_key=secret(settings.soniox_api_key),
        http_session=session,
        params=soniox.STTOptions(
            model=settings.soniox_stt_model, language_hints=["az", "ru", "en"]
        ),
    )


async def transcribe(engine: Any, path: Path) -> tuple[str, float]:
    """Stream a file at real speed. Returns the transcript and the delay after speech ended."""
    from livekit import rtc
    from livekit.agents import stt

    with wave.open(str(path)) as f:
        rate, channels = f.getframerate(), f.getnchannels()
        audio = f.readframes(f.getnframes())
    if channels != 1:
        raise SystemExit(f"{path}: expected a mono file")
    stream = engine.stream()
    chunk = rate // 50 * 2  # 20 ms
    ended_at = 0.0

    async def feed() -> None:
        nonlocal ended_at
        for start in range(0, len(audio) - chunk + 1, chunk):
            stream.push_frame(rtc.AudioFrame(audio[start : start + chunk], rate, 1, chunk // 2))
            await asyncio.sleep(0.02)
        ended_at = time.perf_counter()
        stream.end_input()

    feeder = asyncio.create_task(feed())
    parts, last_final = [], 0.0
    async for event in stream:
        if event.type == stt.SpeechEventType.FINAL_TRANSCRIPT and event.alternatives:
            parts.append(event.alternatives[0].text)
            last_final = time.perf_counter()
    await feeder
    await stream.aclose()
    return " ".join(parts), max(0.0, (last_final - ended_at) * 1000)


async def main(provider: str) -> None:
    import aiohttp

    phrases = {
        p["id"]: p["text"]
        for p in json.loads((HERE / "speech_phrases.json").read_text(encoding="utf-8"))
    }
    files = [p for p in sorted((HERE / "recordings").glob("*/*.wav")) if p.stem in phrases]
    if not files:
        raise SystemExit(
            "No recordings found. See the instructions at the top of evals/stt_eval.py."
        )
    errors = total = 0
    delays = []
    async with aiohttp.ClientSession() as session:
        engine = create_stt(provider, session)
        for path in files:
            heard, delay = await transcribe(engine, path)
            reference = words(phrases[path.stem])
            wrong = edit_distance(reference, words(heard))
            errors, total = errors + wrong, total + len(reference)
            delays.append(delay)
            if wrong:
                print(f"{path.parent.name}/{path.stem}  {phrases[path.stem]}\n{'':10}{heard}")
    report = {
        "provider": provider,
        "files": len(files),
        "word_error_rate": round(errors / total, 4),
        "delay_ms_median": round(statistics.median(delays)),
    }
    print(json.dumps(report, indent=2))
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / f"stt_{provider}.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--provider", choices=["soniox", "azure"], default="soniox")
    asyncio.run(main(parser.parse_args().provider))
