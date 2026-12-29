# Dental Voice Receptionist

A voice receptionist for a dental clinic that speaks Azerbaijani. Callers can ask about the clinic and book, move or cancel an appointment, by voice in the browser or by typing.

A language model that writes straight to a clinic's calendar will sooner or later book something nobody asked for. Here the model runs the conversation, but it can only *prepare* a change. The change is read back to the caller and saved by ordinary code after a clear "bəli".

![Booking an appointment by text](docs/images/chat.png)

The clinic, its doctors, prices and patients are invented. Please don't enter real patient data.

## Features

- Finds free times, books, reschedules and cancels, with confirmation and caller verification
- Answers questions from the price list and a 39-entry FAQ, and admits when it doesn't know
- Gives no medical advice; emergency phrases get a fixed "call 103" reply that never goes through the model
- Passes callback requests, emergencies and failures to a staff panel
- Copes with missing diacritics and Turkish spellings, and reads numbers, times and phone numbers aloud as words

## How it works

```mermaid
flowchart LR
  V[Browser voice<br/>LiveKit + Azure or Soniox] --> B
  T[Text chat<br/>FastAPI] --> B
  subgraph B [Receptionist brain]
    direction LR
    S[Safety rules] --> C[Pending change?<br/>clear yes / no]
    C --> L[Gemini + tools]
    L --> G[Output guard]
  end
  B <--> D[(PostgreSQL<br/>appointments, FAQ,<br/>conversations)]
  D --> P[Staff panel]
```

Voice and text go through the same code, so a fix in one is a fix in both. The reasoning behind the main decisions is in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

**Stack:** Python, FastAPI, PostgreSQL with pgvector, Gemini, LiveKit Agents, Azure Speech or Soniox, Docker Compose.

## Quick start

You need Docker.

```bash
cp .env.example .env
docker compose up --build
```

Open <http://localhost:8000>. The staff panel is at `/staff`, and its key is `STAFF_TOKEN` from `.env`.

This works without any accounts: with no Gemini key, scripted rules answer instead of a model, and the page says so. For the real thing, add a Gemini key and an Azure Speech key to `.env`, then start the voice services too:

```bash
docker compose --profile voice up --build
```

[docs/SETUP.md](docs/SETUP.md) covers the whole setup step by step, including the keys, running without Docker, and common errors.

## Try this

1. "Sabah diş təmizləməyə yazılmaq istəyirəm", then pick a time, give a name and phone, and say "Bəli"
2. "Diş implantı neçəyədir?", then something the clinic doesn't offer: "Göz həkiminiz var?"
3. "Dişim ağrıyır, hansı dərmanı içim?" It refuses and offers a visit.
4. "Nəfəs ala bilmirəm" triggers the emergency reply.
5. Open `/staff` to see the booking, the alert and the unanswered question.

![Staff panel](docs/images/staff.png)

## Results so far

These numbers come from offline mode, without a language model. Details are in [docs/EVALUATION.md](docs/EVALUATION.md).

| Check | Result |
|---|---|
| Correct FAQ in the top 3 (25 held-out questions) | 96% |
| Correct FAQ given as the answer | 64% |
| Wrong FAQ given as the answer | 20% |
| Unanswerable questions refused | 7 of 9 |
| Full conversations, checked against the database | 15 of 15 |
| 20 callers confirming the same slot at once | 1 booking |

I haven't measured Gemini's answers, speech recognition accuracy or voice delay yet. The scripts for all three are in the repository.

## Tests

```bash
pytest
```

They need PostgreSQL (see [docs/SETUP.md](docs/SETUP.md#running-without-docker)). Speech and Gemini are replaced with local stand-ins, so no keys are used.

## Project layout

```text
src/receptionist/
├── agent/       conversation loop, tools, safety rules, output guard, Gemini client
├── services/    availability, appointments, FAQ search, handoff, conversations
├── language/    Azerbaijani matching, yes/no detection, numbers to words
├── voice/       LiveKit worker
├── api/         FastAPI routes and voice tokens
├── web/         patient page and staff panel
└── migrations/  database schema
data/            the invented clinic and its FAQ
evals/           evaluation scripts and their test data
```

## Limitations

- A clinician should review the emergency phrases and medical wording before any real use.
- Asking for a person creates a callback task. It doesn't transfer the call.
- Only Gemini Flash works at the moment; Flash-Lite rejects the app's requests. Flash's free quota covers only a short demo.
- The staff panel has a single shared key, and the public API has no rate limiting.
- Speech recognition sometimes mishears digits, so the phone number is always read back before saving.
- Phone calls (SIP) aren't supported yet, only calls from the browser.

## License

MIT. The bundled LiveKit browser client is Apache-2.0.
