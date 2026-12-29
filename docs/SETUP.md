# Setup

The commands are for Windows PowerShell. On macOS or Linux only the paths and `Copy-Item` (`cp`) differ.

## 1. Install Docker Desktop

Install [Docker Desktop](https://www.docker.com/products/docker-desktop/), start it and wait for **Engine running**. Python and PostgreSQL run inside Docker, so you don't need to install them. Docker stores its data on `C:` by default; keep at least 10 GB free, or move it under **Settings → Resources → Advanced → Disk image location**.

## 2. Create `.env`

In the project folder:

```powershell
Copy-Item .env.example .env
notepad .env
```

| Setting | Value |
|---|---|
| `STAFF_TOKEN` | Any long password. You'll use it to open the staff panel. |
| `GEMINI_API_KEY` | From [Google AI Studio](https://aistudio.google.com/apikey). Without it, scripted rules answer. |
| `AZURE_SPEECH_KEY` | **KEY 1** of an Azure Speech resource (below). Only needed for voice. |
| `AZURE_SPEECH_REGION` | The region code of that resource, for example `germanywestcentral`. |

Leave everything else as it is. `.env` is ignored by Git; never share or commit it.

**Azure Speech:** in the [Azure portal](https://portal.azure.com) choose **Create a resource → Speech**, pick the **Free F0** tier, then open the resource and go to **Keys and Endpoint**.

**Soniox** is a paid alternative. Set `SONIOX_API_KEY` and leave `AZURE_SPEECH_KEY` empty.

## 3. Start

```powershell
docker compose --profile voice up --build
```

Without an Azure or Soniox key, use `docker compose up --build` for text only.

The first build downloads a lot and takes a while. The database needs no setup: the `setup` container creates the tables, loads the clinic and adds sample appointments, then exits. `setup-1 exited with code 0` is what you want to see.

Keep the window open while you use the app. `Ctrl+C` stops it.

## 4. Check that it works

1. Open <http://localhost:8000>. The header shows the clinic name and the model.
2. Ask "Diş implantı neçəyədir?" The answer should be 700–1200 manat.
3. Book a cleaning and confirm with "Bəli". You get a six-digit code.
4. Open <http://localhost:8000/staff>, enter `STAFF_TOKEN` and find the booking.
5. Press **Zəng et**, allow the microphone, wait for the greeting and speak.

To test the assistant automatically, open a second PowerShell window in the project folder:

```powershell
docker compose exec -u root api python -m evals.scenario_eval
```

## Everyday commands

| Task | Command |
|---|---|
| Start again | `docker compose --profile voice up` |
| Apply changes to `.env` | `Ctrl+C`, then start again |
| Apply changes to the code or `data/` | `docker compose --profile voice up --build` |
| See the last log lines | `docker compose --profile voice logs --tail 50` |
| Remove the containers, keep the data | `docker compose --profile voice down` |
| Start over with an empty database | `docker compose --profile voice down -v` |

## Common errors

| Message | What to do |
|---|---|
| `failed to connect to the docker API` | Docker Desktop isn't running. Start it and wait for **Engine running**. |
| `read-only file system`, `input/output error`, `Bus error` | Docker's disk is full or damaged. Free some space, quit Docker, run `wsl --shutdown` and start it again. If the error stays, **Troubleshoot → Clean / Purge data** resets Docker. That deletes every image and database in it, not only this project's. |
| `port is already allocated` (8000) | Another program uses the port. In `docker-compose.yml` change `127.0.0.1:8000:8000` to `127.0.0.1:8001:8000` and open port 8001. |
| `RequestDisallowedByAzure` | Your subscription doesn't allow that region. In Azure Policy, open the **Allowed resource deployment regions** assignment and choose a listed region. |
| "Səs üçün .env faylında bunlar lazımdır…" | The listed settings are empty. Fill them in and restart. |
| "Səsli köməkçi cavab vermədi" | Start with `--profile voice`, then look for errors with `docker compose logs worker`. |
| "Səs xidməti kəsildi" | Usually a wrong key, a region that doesn't match the key, or a used-up quota. The worker log shows the reason. |
| "texniki problem var" in the chat | Gemini didn't answer. `docker compose logs api --tail 50` shows the status code: 400 usually means a wrong key or model name, 429 a used-up quota. Check that `GEMINI_MODEL` is `gemini-3.8-flash`. |
| `gemini request failed` with `"status": 429` | The free Gemini quota is finished. It is small, and daily limits reset at midnight Pacific time. For longer sessions, turn on billing in Google AI Studio. |
| "Mikrofona icazə verilmədi" | Allow the microphone from the icon in the address bar and reload. |
| "Açar düzgün deyil" in the staff panel | Use the exact `STAFF_TOKEN` from `.env`, and restart after changing it. |

## Running without Docker

You need Python 3.11 or newer and PostgreSQL 16 with pgvector. The simplest way to get the database is to uncomment `ports` under `db` in `docker-compose.yml` and run `docker compose up -d db`.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1          # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev,voice]"
receptionist setup
uvicorn receptionist.api.main:app --reload
```

For voice, also run a LiveKit server (`docker compose --profile voice up -d livekit`) and `python -m receptionist.voice.worker dev` in a second terminal. `receptionist chat` opens the assistant in the terminal.

The tests use their own database:

```powershell
docker compose exec db createdb -U receptionist receptionist_test
pytest
```
