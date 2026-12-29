# Architecture

The project runs as two processes. `receptionist.api.main` serves the web pages, text chat, voice tokens and staff panel. `receptionist.voice.worker` joins LiveKit calls and handles speech. Both build the same services in `container.py` and call the same `ReceptionistBrain.respond()`.

## What happens in a turn

`agent/brain.py` goes through these steps in order:

1. **Safety rules.** Emergencies and requests for medical advice get a fixed reply. The model is never called.
2. **Pending change.** If a change was just read back, a clear yes saves it and a clear no drops it.
3. **Model and tools.** Everything else goes to Gemini, which may call tools, for up to six steps.
4. **Output guard.** Each sentence is checked before the caller sees or hears it.

## Main decisions

**The model can't save anything.** Its tools `prepare_booking`, `prepare_reschedule` and `prepare_cancellation` only validate a request and store it as pending. Code writes both the read-back and the final confirmation, so they always match the database.

**"Yes" only counts right after the read-back.** If the caller asks something else first or talks over the read-back, the next "yes" repeats the read-back instead of saving. "Bəli, amma saat 5-də" is not treated as a yes.

**Double booking is prevented twice.** The slot is checked again inside the transaction, and PostgreSQL exclusion constraints reject overlapping appointments for a doctor or a patient. Repeating the same confirmation returns the original booking.

**The model's facts are checked.** The guard blocks prices, times and doctors that no tool returned, any medicine name, and any claim that a booking was saved. The model gets one chance to correct itself before a safe reply is used. It isn't complete: a wrong statement about clinic policy with no number in it could still get through.

**Prices and free times come from SQL.** FAQ search is only used for policies and practical questions. It weighs rare words more heavily and can return nothing, which is how the assistant knows to say it doesn't know. Embeddings are optional.

**Numbers stay as digits until they are spoken.** `14:30` and `50 manat` can be checked against the database. `language/speech.py` turns them into words just before speech synthesis.

**Voice never answers early.** LiveKit can start generating a reply before the caller finishes. I turned that off, because a turn can change the database.

**Looking up an appointment takes two details:** the phone number, plus the code or the full name. A failed lookup doesn't say which one was wrong, and the number of attempts is limited.

## Failures

| What fails | What the caller gets |
|---|---|
| Gemini | A second try (on the fallback model, if set), then an apology and a task for staff |
| Speech service | The call ends, the page explains why, and staff get a task |
| The slot is taken after the read-back | The nearest free times |
| Embedding model | Keyword search |

## Privacy

- Call audio is never recorded. Transcripts are stored until `receptionist purge --days 30` removes them.
- Phone numbers are masked in the logs.
- What callers say is sent to Gemini and to Azure or Soniox. Gemini's free tier may use that data to improve Google's products, which is one more reason not to enter real patient data.

## Limits

- Turns in one conversation are kept in order inside a single API process. Running several would need a database lock.
- The FAQ index is built on first use, so restart the app after editing `data/faqs.json`.
- One installation serves one clinic.

Phone calls could be added through LiveKit's SIP support without touching the brain. That needs a clinic number, call routing and a way to transfer to staff.
