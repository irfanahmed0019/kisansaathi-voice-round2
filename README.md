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
Mapped to the product requirements (PRD v1.0 and v2). "Tested" means automated tests against local mock providers, not a live call.

| Requirement | State |
|---|---|
| Voice ledger with confirm-before-save | Built. Typed path tested (199 tests). Real voice never passed a full call yet. |
| Financial queries (spend, sales, balance) | Built and tested on typed input. |
| Government schemes with sources | Built. Small static sample base, source-linked, not a live government API. |
| Reminders | Built. Show only while the page is open; the in-app incoming call is simulated and labelled. No SMS, push or real calls. |
| Dashboard and Excel export | Built, deployed, tested. |
| Hindi, Malayalam, English | Typed demo replies tested. Malayalam voice quality and Telugu-script transcripts unverified. |
| Farmer authenticator onboarding | Built (enroll, confirm, spoken code gate). Tested locally over HTTP with mock providers. Not exercised on the live service, which needs a farmer key. |
| Web voice call through Vapi and n8n | Built. Cold start, one-use call gate and server-signed token are mock-tested. Real audio, mic echo, "Stop talking" and a real Vapi to n8n payload are unverified. Whether Vapi accepts the server-signed token on its web-call endpoint is unverified. |
| Phone-number calling (PSTN) | Not built. Vapi's free tier gives no Indian number; needs a paid plan. |
| Weather or crop guidance | Not in the PRD, not built. |
| Real bank transfers or government databases | Out of scope by design. |

## CI and deployment (honest state)
- CI (`.github/workflows/ci.yml`, GitHub Actions) runs the regression suite and a keyless `docker compose up` check on every push.
- `render.yaml` is a Render Blueprint for a free, keyless demo service (MODE=demo, sample data in /tmp, resets on restart). It deploys only after CI checks pass (`autoDeployTrigger: checksPass`). It has not been connected yet, so no deploy from this repo exists.
- The service currently serving the live prototype is built from the older private repo `kisansaathi-backend-private`, which holds the same code. That deploy auto-deploys on each commit and is not gated by this repo's CI.
