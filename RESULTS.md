# KisanSaathi — Round 2 completion check

Prototype: voice-first ledger assistant for small and marginal Indian farmers.
Stack: mobile web app (Render, Python stdlib) + Vapi web voice call + n8n relay + Neon Postgres.
Live app: https://kisansaathi-backend-private.onrender.com

## Language and conversation

| Requirement | State | Evidence |
| --- | --- | --- |
| Greeting "Namaskaram! Welcome to KisanSaathi. How can I help you today?" after explicit tap | CONFIGURED | Vapi assistant c36937f5 first message, verified 2026-11-26 |
| Assistant tool guidance for every attached tool (record, confirm, balance, schemes, reminder, delete, end-call, TOTP) | CONFIGURED, API-verified 2026-11-26 | Live system prompt (2233 chars, read via Vapi API) covers all 8 tools with never-guess rules; the dashboard visual editor shows only a truncated view of the same prompt |
| Tool server routing | Vapi -> n8n relay -> adapter /vapi for all 7 function tools (API-verified); end-call is a native Vapi tool | Draft-state and one-attempt wiring hold as long as the relay forwards the webhook envelope (call.id) unchanged; that passthrough is exercised end-to-end only by the real-device call |
| Malayalam + Malayalam-English mixed speech priority | CONFIGURED, UNPROVEN on real audio | System prompt; transcriber Soniox v6 automatic; voice Vapi "Elliot" v2 multilingual auto (Malayalam not explicitly enumerated by vendor docs; Azure ml-IN voices available as free fallback) |
| States: ready, listening, processing, speaking, awaiting confirmation, error | IMPLEMENTED, wiring corrected 2026-11-26 | SDK source review: speech-start/speech-end track REMOTE (assistant) audio in @vapi-ai/web; first wiring was inverted. Now: remote audio → speaking/listening, user transcript final → processing, structured draft-state endpoint → awaiting confirmation |
| Awaiting-confirmation detection | IMPLEMENTED, language-neutral | GET /call/draft-state reads the server-side dialog row (exists only for a yes/no draft, never for clarifying questions); no English keyword matching, so Malayalam/Hindi replies work |
| Large repeat / end-call controls | IMPLEMENTED | Repeat (SDK say()), End (SDK stop()); needs device pass |
| Stop-speaking (interrupt assistant) control | GAP, recorded honestly | @vapi-ai/web exposes no documented within-call interrupt (checked vapi.ts public methods: start/stop/send/say/setMuted/setVolume/getAudioPlayer). Mute silences the USER mic only and does not interrupt assistant audio; not faked |
| Mic denial / silence / noise / network failure / unsupported recognition handled without crash | IMPLEMENTED (preflight before link claim, 20 s silence auto-end server-side, error surfaces) | Mic preflight and browser-denial path need a real device pass |
| Prevent mic transcribing app's own speech | PLATFORM (Daily/WebRTC echo cancellation) | Not separately measurable in our tests |
| Real mic vs labeled scripted demo distinguished | IMPLEMENTED (call page note + dashboard "Simulated incoming reminder call" label) | Manual review |

## Core features

| Requirement | State | Evidence |
| --- | --- | --- |
| Voice ledger: extract type/item/qty/unit/amount/date, draft, read back, explicit confirm, corrections, per-kg vs total, never guess | IMPLEMENTED, unit-tested | ledger_core + rules_intent, 86-test claim/flow suite passing |
| Save only after confirmation; duplicate-save prevention; success announced only after persistence | IMPLEMENTED, unit-tested | Same suite |
| Review / correct / delete confirmed records with confirmation | IMPLEMENTED | Dashboard + API |
| Financial queries from saved transactions, deterministic, labeled ledger balance, drafts excluded | IMPLEMENTED, unit-tested | Deterministic SQL, not generated estimates |
| Government schemes knowledge base with source title, URL, verification date; never invent | PARTIAL | Small sample KB shipped; each entry needs a recorded verification pass against the official source |
| Smart reminders via speech, confirm before save, persist | IMPLEMENTED | set_reminder tool + draft/confirm, same suite |
| Labeled simulated incoming reminder call with answer/dismiss + demo shortcut | IMPLEMENTED 2026-11-26 | Dashboard: "Simulated incoming reminder call" card (DEMO ONLY label, Answer reads details aloud, Dismiss hides for the visit) + "Demo: sample reminder now" button |
| Persist confirmed data across refresh | IMPLEMENTED | Neon Postgres |

## Interface

| Requirement | State | Evidence |
| --- | --- | --- |
| Large touch targets, high contrast, mobile-friendly | IMPLEMENTED | dashboard.html, call_page.html |
| Transaction history, financial summary, reminder list | IMPLEMENTED | Dashboard |
| Seeded labeled sample farmer data + reset-demo control | IMPLEMENTED | 3 demo seed rows; reset control in dashboard |
| API keys server-side only | IMPLEMENTED | Vapi private key, adapter token in Render env; page holds no secrets |

## Tests actually run (machine)

- 95/95 claim/flow suite (token race safety, one-attempt link lifecycle, retry-flag absence, durable attempt log, draft-state endpoint end-to-end via the real tool path: record_entry → awaiting, yes → saved + cleared, unclear amount → clarification ≠ awaiting) — 2026-11-26.
- Attempt reconciliation (Neon, 2026-11-26): exactly one call_attempts row, 2026-11-26T09:21:56 UTC (14:51 IST), outcome rejected (provider HTTP 400, no call created), same instant as claim c3dd97…; the 17:28 IST mint produced no claim row and no attempt row and expired unused. Vapi credits unchanged at $4.91.
- Relay auth: unauthenticated → 403; authed sample balance → 200 with correct demo data; unenrolled identity refused before any provider create — 2026-11-26.
- Provider contract: transport validation passes with {provider:"daily"} (validation-stage probe, fake assistant, no call created) — 2026-11-26.

## Tests still requiring a real device or speaker

- Full voice conversation: sale → read-back → correction → confirmation → one saved record → spoken monthly total.
- Malayalam and mixed Malayalam-English speech recognition and Malayalam spoken replies.
- Microphone denial, background noise, silence, network interruption on a real phone browser.

## Honest limitations

- Web call in a mobile browser only; no real phone network calls (Vapi phone numbers are paid).
- Malayalam voice output quality unverified; fallback: Azure ml-IN neural voices via Vapi's default Azure integration.
- Reminders fire only while the app is open; no background delivery. The simulated incoming reminder call is a labeled demo, not a real call.
- No within-call interrupt (stop-speaking) control: the installed voice SDK documents none; mute covers the user's mic, end-call ends the call.
- Scheme answers come from a small sample knowledge base, not live government databases.
- Raw audio is processed by the voice provider for transcription and is not retained by us.
