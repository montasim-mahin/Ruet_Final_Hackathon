# Runbook

Everything runs in one container: the event API (`/events`), the portal (`/`) and the database in the `golden-hour-data` volume. Run exactly one instance.

## The live deployment

It runs on Railway from the `Dockerfile`, as one instance, with a disk at `/data` for the records.

| What | Address |
|---|---|
| Portal | `https://golden-hour-production-b3aa6565.up.railway.app` |
| Event API | `https://golden-hour-production-b3aa6565.up.railway.app/events` |

| Task | How, in the Railway project `golden-hour` |
|---|---|
| Stop | Service, Deployments, the menu of the active one, **Remove** |
| Start again | The same menu of the latest deployment, **Redeploy** |
| Restart | The same menu, **Restart** |
| Switch to the Evaluator | Service, Variables: set `CITY_URL` and `CITY_KEY`, then **Deploy** |
| New code | `railway up` in this folder |

The rest of this page is for a computer or server of your own, with Docker.

## Start

```bash
cp .env.example .env    # once, then fill in the keys and the passwords
docker compose up -d --build
```

Check it: `curl http://localhost:9000/health` answers `{"status":"ok", ...}`, and `docker compose ps` says `healthy`. Another port: `HOST_PORT=80 docker compose up -d`.

## Stop, restart, update

| Task | Command |
|---|---|
| Stop | `docker compose stop` |
| Start again | `docker compose start` |
| Restart | `docker compose restart` |
| New code | `git pull && docker compose up -d --build` |
| Changed `.env` | `docker compose up -d` (a restart alone doesn't read it again) |

A restart during a run is safe. The service finishes the events it had saved, takes the missed ones from the city's inbox, and asks the city about any action whose answer it lost, so nothing is frozen twice. Only a test on the "Test the AI" page ends.

**Never run `docker compose down -v`**: `-v` deletes the database.

## Switch from the Test Runner to the Evaluator

1. In `.env`, set `CITY_URL` to the Evaluator's address and `CITY_KEY` to its key. No spaces, and no `/` at the end.
2. `docker compose up -d`
3. Give the Evaluator the event address `https://<our host>/events`. It must answer directly, without a redirect.
4. Press its connection check. A `401` in our log means that the key is wrong.

Both servers count runs from `R-1`. Records are kept apart by address, so old runs don't mix with new ones.

## When something looks wrong

| Sign | Look at | Do |
|---|---|---|
| `/health` says `"llm": {"ok": false}` | The Gemini key, its credit and its limit | Add a working key to `GEMINI_API_KEYS`, then `docker compose up -d`. Meanwhile, cases are finished by keywords and bank records |
| `/health` says `429` or "quota is used up" | The key's quota. A free key has 500 calls a day for our model, and starts again at midnight Pacific time (14:00 in Dhaka in winter). Our Test Runner runs took 2 to 21 calls each | Use a key with billing. Don't spend the day's calls on tests |
| No events arrive | The event address, the firewall, and `docker compose logs --tail 50` | Correct the address, and repeat the connection check |
| "Too many wrong passwords" | Somebody mistyped five times | Wait ten minutes, or restart |
| A bank's officer can't sign in | Admin portal, Overview | Approve the account |
| An action failed | Admin portal, "What failed" | It shows the bank's reason. The service tries again by itself where that helps |

## Back up the records

```bash
docker compose exec golden-hour python -c "import sqlite3; sqlite3.connect('/data/golden_hour.db').backup(sqlite3.connect('/data/backup.db'))"
docker compose cp golden-hour:/data/backup.db ./backup.db
```

## Without Docker

Start it with the last command of "Run the project" in the [README](../README.md), and stop it with Ctrl-C.
