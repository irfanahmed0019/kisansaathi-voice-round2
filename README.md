# KisanSaathi

Voice-first assistant for small Indian farmers. A farmer says a sale or expense in Hindi, Malayalam or English, the assistant reads it back, the farmer confirms or corrects it, and a ledger keeps deterministic totals. It also answers four checked farming questions (English and Hindi) with named sources. Round 2 prototype for the "India Runs on Voice" hackathon.

Demo video (unlisted, 1:38, stills of the live site with synthetic narration): https://youtu.be/1yzUr9NJA5o

## Run it (no keys)

```
docker compose up --build
```

Open http://localhost:8090. You see the dashboard with labelled SAMPLE data. Type or speak a line such as `I sold 50 kg onion for 900 rupees`, then `yes`, `no`, or a corrected amount. A sale with no price (for example `I sold 900 kilo of tomato`) makes the app ask for the total amount.

Without Docker: `MODE=demo python adapter.py` (Python 3.10+, standard library only).

Nothing needs an API key. The voice call (Vapi), the speech-to-text relay and the Postgres store are optional and stay off unless their environment variables are set. The page shows a plain message when a voice feature is not configured. `.env.example` lists every variable with placeholder values.

## What is in the code
- `ledger_core.py`: drafts, spoken confirmation (yes / no / correction in English, Hindi, Malayalam), spoken-number grounding, totals, reminders.
- `adapter.py`: HTTP server, Vapi tool route, one-use call links, dashboard API.
- `rules_intent.py`: rule-based intent for the keyless demo path, including loose sale and expense wording.
- `dashboard.html`, `call_page.html`: mobile-first screens.
- `test_call_claim.py`: regression suite (`python test_call_claim.py`), also run in CI.

## Safety rules in the design
Models only extract fields. The amount must have been said by the farmer (digits or number words). Nothing is saved without an explicit yes. Real farmer ledgers need a per-farmer key plus an authenticator code; the keyless demo only touches the sample farmer.

## Provenance (honest)
This repository is a snapshot of code written between 19 and 30 Nov 2026 in the private repo `kisansaathi-backend-private`, whose full commit history is kept there. This repo was created on 27 Nov 2026 for Round 2. The Round 2 additions are the Docker setup, CI, the keyless demo start with seeded sample data, spoken-number grounding, the confirmation fixes, bundled React, a fix for a dashboard refresh race, Hindi/Malayalam replies for the keyless demo parser, and (30 Nov) looser ledger wording with a price question and a voice-retry fix. Commit history in this repo does not show the earlier work.

## Test state (30 Nov 2026), by evidence type
- Automated: `python test_call_claim.py` passes locally (327 checks, mock providers). CI runs it and a keyless `docker compose up` check on every push.
- Live-site browser test with synthetic voice clips (not a person, not a phone): English and Hindi questions were transcribed and answered with source links. A spoken sale, then the amount, then "yes" saved a ledger row. Each turn took about 1 to 2 s once the free voice host was awake, and 35 to 47 s on the first turn after it slept.
- Not verified: a real phone mic and speaker, human voices and noise, call mode (Vapi), spoken replies on a phone.

## Known limits
Mapped to the product requirements (PRD v1.0 and v2). "Tested" means automated tests against local mock providers or a browser test, not a live call.

| Requirement | State |
|---|---|
| Voice ledger with confirm-before-save | Built. Typed path tested (local suite, 327 checks). Browser voice test with synthetic clips saved a row after a spoken yes. Real-phone voice not verified. |
| Financial queries (spend, sales, balance) | Built and tested on typed input. |
| Government schemes with sources | Built. Small static sample base, source-linked, not a live government API. |
| Reminders | Built. Show only while the page is open; the in-app incoming call is simulated and labelled. No SMS, push or real calls. |
| Dashboard and Excel export | Built, deployed, tested. |
| Hindi, Malayalam, English | English and Hindi voice tested in a browser with synthetic clips. Malayalam voice quality and Telugu-script transcripts unverified. |
| Farmer authenticator onboarding | Built (enroll, confirm, spoken code gate). Tested locally over HTTP with mock providers. Not exercised on the live service, which needs a farmer key. |
| Web voice call through Vapi and n8n | Built. Cold start, one-use call gate and server-signed token are mock-tested. Real audio, mic echo, "Stop talking" and a real Vapi to n8n payload are unverified. Whether Vapi accepts the server-signed token on its web-call endpoint is unverified. |
| Phone-number calling (PSTN) | Not built. Vapi's free tier gives no Indian number; needs a paid plan. |
| Weather or crop guidance | Not in the PRD, not built. |
| Real bank transfers or government databases | Out of scope by design. |

## CI and deployment (honest state)
- CI (`.github/workflows/ci.yml`, GitHub Actions) runs the regression suite and a keyless `docker compose up` check on every push.
- `render.yaml` is a Render Blueprint for a free, keyless demo service (MODE=demo, sample data in /tmp, resets on restart). It deploys only after CI checks pass (`autoDeployTrigger: checksPass`). It has not been connected yet, so no deploy from this repo exists.
- The service currently serving the live prototype is built from the older private repo `kisansaathi-backend-private`, which holds the same code. That deploy auto-deploys on each commit and is not gated by this repo's CI. Live link: https://kisansaathi-backend-private.onrender.com/ (the voice host sleeps when idle, so the first voice turn can take about 35 to 47 s).
