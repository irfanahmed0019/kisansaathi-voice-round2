# KisanSaathi

Voice-first assistant for small Indian farmers. A farmer says a sale or expense in Hindi, Malayalam or English, the assistant reads it back, the farmer confirms or corrects it, and a ledger keeps deterministic totals. Round 2 prototype for the "India Runs on Voice" hackathon.

## Run it (no keys)

```
docker compose up --build
```

Open http://localhost:8090. You see the dashboard with labelled SAMPLE data. Type or speak a line such as `I sold 50 kg onion for 900 rupees`, then `yes`, `no`, or a corrected amount.

Without Docker: `MODE=demo python adapter.py` (Python 3.10+, standard library only).

Nothing needs an API key. The voice call (Vapi), the speech-to-text relay and the Postgres store are optional and stay off unless their environment variables are set. The page shows a plain message when a voice feature is not configured.

## What is in the code
- `ledger_core.py`: drafts, spoken confirmation (yes / no / correction in English, Hindi, Malayalam), spoken-number grounding, totals, reminders.
- `adapter.py`: HTTP server, Vapi tool route, one-use call links, dashboard API.
- `rules_intent.py`: rule-based intent for the keyless demo path.
- `dashboard.html`, `call_page.html`: mobile-first screens.
- `test_call_claim.py`: regression suite (`python test_call_claim.py`), also run in CI.

## Safety rules in the design
Models only extract fields. The amount must have been said by the farmer (digits or number words). Nothing is saved without an explicit yes. Real farmer ledgers need a per-farmer key plus an authenticator code; the keyless demo only touches the sample farmer.

## Provenance (honest)
This repository is a snapshot of code written between 19 and 27 Nov 2026 in the private repo `kisansaathi-backend-private`, whose full commit history is kept there. This repo was created on 27 Nov 2026 for Round 2. The Round 2 additions are the Docker setup, CI, the keyless demo start with seeded sample data, spoken-number grounding, the confirmation fixes, bundled React, a fix for a dashboard refresh race, and Hindi/Malayalam replies for the keyless demo parser. Commit history in this repo starts on 27 Nov 2026 and does not show the earlier work.

## Known limits
- A live end-to-end voice call has not yet passed a full test. The "Stop talking" button is implemented against the Vapi SDK but not yet verified on a live call.
- Scheme answers and reminders are simple. Reminders show while the page is open; no calls, SMS or push are sent.

## CI and deployment (honest state)
- CI (`.github/workflows/ci.yml`, GitHub Actions) runs the regression suite and a keyless `docker compose up` check on every push.
- `render.yaml` is a Render Blueprint for a free, keyless demo service (MODE=demo, sample data in /tmp, resets on restart). It deploys only after CI checks pass (`autoDeployTrigger: checksPass`). It has not been connected yet, so no deploy from this repo exists.
- The service currently serving the live prototype is built from the older private repo `kisansaathi-backend-private`, which holds the same code. That deploy auto-deploys on each commit and is not gated by this repo's CI.
