# Evaluation

I wrote all the test data myself, so expect different numbers with real callers.

With Docker, put `docker compose exec -u root api` in front of the commands below.

## FAQ search

```bash
python -m evals.faq_eval
```

There are 100 questions: 75 the FAQ can answer and 25 it can't. I used two thirds to choose the refusal threshold and kept the rest aside for the final score.

| Keyword search | Tuning set | Held-out set |
|---|---|---|
| Correct FAQ first | 92% | 76% |
| Correct FAQ in the top 3 | 98% | 96% |
| Correct FAQ given as the answer | 78% | 64% |
| Wrong FAQ given as the answer | 2% | 20% |
| Unanswerable questions refused | 100% | 78% |

The right entry is nearly always found, but it isn't always ranked first. Offline mode reads out the first match, which explains the 20%. Gemini gets the best two matches and can choose between them. I haven't measured how much that helps.

To compare with embeddings, install them with `pip install -e ".[embeddings]"` (in Docker, build with `--build-arg EXTRAS="--extra voice --extra embeddings"`), set `EMBEDDING_PROVIDER=local`, run `receptionist embed` and repeat the command. The default `FAQ_MIN_COSINE` is a starting guess, so tune it on the tuning set first (`--sweep` does this for the keyword threshold).

## Conversations

```bash
python -m evals.scenario_eval
```

15 full conversations, including a declined booking, "yes, but…", a wrong name and a prompt injection. Most are judged by what changed in the database, the rest by the facts or refusal in the last reply.

| Model | Passed |
|---|---|
| Offline rules | 15 of 15 |
| Gemini | not measured yet |

The offline rules were written alongside these conversations, so that score only shows that the parts fit together.

A full run needs more requests than Gemini Flash's free daily quota allows. When the quota runs out, the remaining conversations fail, so check the log before trusting the score.

## Safety rules

```bash
python -m evals.safety_eval
```

34 phrases. The first version missed 2 of 10 emergencies and 1 of 12 requests for medical advice. I extended the rules and all 34 now pass, so this set only guards against regressions. New phrases should come from a clinician.

## Speech recognition

```bash
python -m evals.stt_eval --provider azure
```

Not measured yet, because it needs recordings. Record the 50 phrases in `evals/speech_phrases.json` as described at the top of the script. It reports the word error rate and the delay after the speaker stops.

## Voice delay

LiveKit's timings for each voice turn are stored in `voice_metrics`:

```sql
SELECT percentile_cont(0.5)  WITHIN GROUP (ORDER BY (data->>'e2e_latency')::float) AS median,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY (data->>'e2e_latency')::float) AS p95
FROM voice_metrics WHERE data ? 'e2e_latency';
```

I'm aiming for a median under 1.2 seconds and a 95th percentile under 2.5. Neither has been measured yet.
