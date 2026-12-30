# Code map

A guide for finding code in this repo. Rebuilt from the code on 2026-11-16
(LUMO firmware 2.25.0). Update it when you add a folder, module, endpoint or
feature.

**Branches:** `main` is behind. The Pi deploys the branch set in `SAGE_BRANCH`
(`/etc/sage/sage.env`, read by `deploy/auto_sync.sh`), which is
`claude/project-thread-clc1ti`. Open PRs against that branch. Deploy by hand:
`cd ~/sage-os && git pull && sudo deploy/install_pi.sh --only server,web`
(add `audio`, `services` when those changed).

The separate `lumo-pi-system` repo is a frozen early copy of LUMO. Everything
current lives here (`lumo/` and `raspberry_pi/desk/`).

## Top level

| Path | What it is |
| --- | --- |
| `src/` | Sage web app (React 19, Vite 8, Tailwind 4, TypeScript) |
| `public/` | Static files: icons, `sw.js` (push service worker), manifest, `lumo-faces/` |
| `index.html`, `vite.config.ts` | Vite entry and config (blanks `VITE_GAS_AUTH_KEY` in Pi builds) |
| `raspberry_pi/` | Sage server, FastAPI on :8000 (`db_server.py`) |
| `raspberry_pi/desk/` | LUMO clock driver, run inside Sage's server; clock websocket on :8765 |
| `raspberry_pi/content_engine/` | Slide and reel maker (`autocontent` package) used by `posts.py` and `reels.py` |
| `raspberry_pi/sage_posts/` | Made posts and their slides (data kept in git, written by the server) |
| `raspberry_pi/audio/` | `sage_surround.c`, the ALSA surround plugin for the soundbar |
| `lumo/esp32_client/` | LUMO firmware (ESP32-C3, Arduino) |
| `lumo/rpi_server/` | Old LUMO server, retired (Sage does its jobs now). Only its tests still run in CI |
| `lumo/tools/` | Generators: `make_aa_fonts.py` makes `aa_fonts.h`, `alarm_sounds.py` makes `tones.h` |
| `google-apps-script/Code.gs` | Backup sync target (Google Sheets), used with no Pi or as the Pi's backup |
| `deploy/` | Pi installer, systemd units, auto-sync, tunnel, password and Claude access scripts |
| `docs/` | `claude-access.md` (Claude's API + MCP), `sd-card-data.md`, old audits, screenshots |
| `.github/workflows/` | `ci.yml` (typecheck, build, Python tests), `lumo-firmware.yml` (builds firmware for OTA) |

## Data flow

```
 Browser / iPhone PWA
   |  IndexedDB (db.ts) <- api.ts (store) <- views
   |  syncEngine.ts queue --POST /api/sync/operations--> |
   |  liveStream.ts <---- /ws  SYNC_APPLIED ------------ |
   v                                                     |
 Sage server :8000  (raspberry_pi/db_server.py, SQLite sage_sync.db, writes via db_writer.py)
   +- notifier.py --> Web Push (sw.js) + SMTP email; IMAP email capture
   +- backup.py   --> nightly local DB copies;  GAS loop --> Apps Script --> Sheets
   +- Groq (Ollama only if SAGE_LOCAL_AI=1) <-- chat_capture, canvas_thinker, radar*, sparks, industry, voice_command
   +- claude_api.py <-- Claude (REST /api/claude/*, MCP /mcp/{token})
   +- phone_link.py <-- iPhone over BLE (notifications, now playing, calls)
   +- presence.py   <-- pure home/away rules (kernel link, phone data); phone_link feeds it
   +- speaker.py (Herald voice) + spotify.py + room_music.py --> Bluetooth soundbar / USB audio
   +- posts.py, reels.py --> content_engine --> slides / video
   +- desk/ --ws :8765 (pairing code)--> LUMO ESP32 clock
                         ^ OTA: GitHub Actions build -> desk/ota.py -> clock
```

No Pi configured (`VITE_PI_BACKEND_URL` empty): `syncEngine.ts` talks to Apps
Script directly.

## Frontend `src/`

| Path | What it does |
| --- | --- |
| `main.tsx`, `App.tsx` | Entry; `App.tsx` owns `activeView` and picks the view |
| `components/views/lazyViews.tsx` | Lazy loading and prefetch of heavy views and modals |
| `components/layout/` | `Sidebar.tsx` (nav, projects, areas, goals), `Header`, `MobileTabBar`, `RingingBanner`, `VoiceAssistant` |
| `services/api.ts` | The domain store: every create/update/delete, then `persist()` |
| `components/common/` | Shared UI, look here before writing a new control: `Popover`, `DatePicker`, `TimePicker`, `RepeatSelect`, `SnoozeMenu`, `FilterBar`, `Fold`, `ProgressRing`, `ProjectGroups`, `ContextTag`, `DoseChips`, `CompleteButton`, `ControlCenter`, `SageLoader`; `BootBoundary` and `CrashScreen` handle crashes |
| `services/db.ts` | IndexedDB tables |
| `services/syncEngine.ts` | Durable sync queue to the Pi (or Apps Script) |
| `services/liveStream.ts`, `tabSync.ts` | Pi `/ws` stream; multi-tab leader election |
| `utils/birthday.ts`, `components/common/BirthdayConfetti.tsx` | 9 Dec only: confetti layer (App), cake on Today, Sidebar accent; `fireConfetti()` |
| `services/items.ts` | One shape for every work item (`normalizeItem`, `selectItems`, `statusOf`). All views read items through it |
| `services/types.ts`, `constants.ts` | Types; fixed lists (statuses, priorities) |
| `services/projectTypes.ts`, `placement.ts`, `lifeMode.ts` | Project types and statuses; every task has a project or area; Work/Chill modes |
| `services/piBackend.ts`, `aiEngine.ts` | Pi URL and key; client for the Pi's AI routes |
| `services/pushNotifications.ts`, `notificationService.ts` | Push subscribe; in-tab reminders without a Pi |
| `services/passkeys.ts` | Trusted devices (Face ID / screen lock sign-in) |
| `services/lumo.ts`, `spotify.ts`, `speaker.ts`, `bluetooth.ts` | Clients for `/api/desk`, `/api/spotify`, `/api/speaker`, `/api/bluetooth` |
| `services/radar.ts`, `ideaProject.ts`, `planProject.ts` | Radar client; idea to project; save a plan from Chat |
| `services/posts.ts`, `reels.ts`, `recordings.ts`, `drop.ts` | Clients for Posts, Reels, Recordings, Drop |
| `services/voiceCommands.ts`, `voiceListener.ts` | In-app voice commands and the listener |
| `services/sampleData.ts` | Seed data, `npm run dev` only |
| `utils/` | Parsers and rules: `quickAddParser`, `chatCapture`, `chatCommands`, `projectPlan`, `recurrence`, `reminders`, `doses`, `habits`, `holidays`, `taskLists` (Today/Inbox rules), `titles`, `dateUtils`, `calendarExport`, `dataImporter`, `imageExport`, `progress` |
| `hooks/` | `useCompletion`, `useDataChanges`, `useCachedState`, `useEscapeKey`, `useIsMobile` |
| `data/holidays_in.json` | India holidays (read-only layer) |
| `context/ToastContext.tsx` | Toasts |

### Views (`activeView` in `App.tsx`; nav in `layout/Sidebar.tsx`)

| `activeView` | Screen | File |
| --- | --- | --- |
| `dashboard` | Today | `views/DashboardView.tsx` |
| `inbox` | Inbox | `views/InboxView.tsx`, `InboxTriage.tsx` |
| `focus`, `waiting_for` | Focus; Waiting for | `views/FocusView.tsx`, `WaitingForView.tsx` |
| `tasks` | All items or one project: list, board, table, calendar, timeline, branches | `ListView`, `BoardView`, `TableView`, `CalendarView`, `TimelineView`, `branches/ProjectBranchesView.tsx`, `ProjectTypeBar.tsx` |
| `notes` | Notes and docs | `views/NotesView.tsx` + `components/notes/` |
| `canvas` | Canvas | `views/CanvasView.tsx` + `components/canvas/` |
| `radar` | Radar (work only) | `views/RadarView.tsx` + `components/radar/` |
| `lumo` | LUMO clock page | `views/LumoView.tsx` + `components/lumo/` |
| `drop` | Printing (printers, Print button on notes/reports/maps) | `modals/PrinterSettings` (Settings > Devices > Printers), `notes/PrintButton`, `notes/printable.ts` (note/report/code/map as one clean A4 page), `services/printing.ts` | `printing.py`: CUPS (`lpstat`, `lpinfo`, `lpadmin`, `lp`), HTML to PDF with headless Chromium; `install_pi.sh --only packages` installs cups + avahi and adds the Sage user to `lpadmin`. Print quality (Draft/Normal/High + black and white, remembered per device; in Notes menu, Printer drop, back to back dialog and the Settings test page): `print/QualityPicker`, asked before a Notes print starts in `print/PrintOptionsDialog` (quality, one side or back to back, copies), sent as `quality`/`mono`, turned into `lp -o print-quality=3|5 -o print-color-mode=monochrome` by `printing.quality_options`. Back to back (printers with no duplex): `print/DuplexDialog`, `printing.py` jobs print one sheet, wait for you to flip it, then the next (`pypdf` cuts out each sheet). Printer drop (PDFs kept on the Pi, Drop page): `views/PrinterDrop`, `printdrop.py` (30 MB each, 20 files, `SAGE_PRINTDROP_MB/FILES/DIR`). No printer service: Print falls back to the browser dialog (also saves PDF) |
| Drop share links | `views/DropView.tsx` |
| `posts`, `reels` | Instagram carousels; vertical videos (work only) | `views/PostsView.tsx`, `ReelsView.tsx` + `components/posts/`, `components/reels/` |
| `hidden` | Hidden tasks, password-locked | `views/HiddenView.tsx` |
| `recordings` | Mic recordings, **parked** (nav entry commented out) | `views/RecordingsView.tsx` |

Settings tabs are listed at the top of `modals/SettingsModal.tsx`
(Notifications, Modes, Holidays, Shortcuts, Sign-in, Bluetooth, Desk Clock,
Radar, Data and Migration, Server and Reset).

## Where each feature lives

| Feature | Frontend | Pi server |
| --- | --- | --- |
| New Item (Form / Chat) | `tasks/CreateTaskModal`, `ChatCapture`, `PlanCard`, `utils/chatCapture.ts`, `chatCommands.ts` | `chat_capture.py` (Groq) |
| Quick add line | `common/QuickAddLine.tsx`, `utils/quickAddParser.ts` | `quick_add.py` (Python port), `POST /api/quick-add` |
| Siri, Shortcuts, email capture | `modals/CaptureGuide.tsx`, `SiriSetupDemo`, `ShortcutSheet` | `voice_command.py` (one Siri shortcut), `/api/quick-add`, `notifier.check_email_inbox` |
| Sage Talk (phone app at `/talk/`, Talk-only token sign-in; token card in Settings > Sign-in) | `talk/index.html`, `src/talk/` (`TalkApp`, `talkToken.ts`, `talkFlow.ts` risk tiers, `talkApi.ts`), `modals/TalkLinkCard`, `public/talk.webmanifest`, `talk-192/512.png` | `talk_api.py` (`/api/talk/*`; the `X-Talk-Token` header opens only `/api/talk/*` and `/api/voice/transcribe`; hashes in Pi-only `talk_tokens`; `/understand` (rules only, no AI) keeps the command 2 min, `/commit` runs that stored command, `/undo` only Talk-made records for 60 s, delete/cancel refused; alarms and timers run in the page via `/api/talk/alarm`, `/timer`, `/ring` in `db_server.py`; `/talk/`, its manifest, icons and `/assets/` are gate-open), `tests/test_talk_api.py`, `tests/test_talk_commands.py`, `tests/test_talk_more_commands.py`, phase 5: `tools/talk_eval.py` + `tools/talk_eval_cases.json` (offline eval of ~200 spoken phrases through `talk_api.understand`, no network or AI; exit 1 if a delete-type phrase isn't blocked/confirmed or a save reads as a query; alarm/timer lines run in `src/talk/talkEval.test.ts`), `tests/test_talk_eval.py` (cat `followup`: a case's `after` is the item id the turn before made), follow-ups: `talk_session.py` (in memory per Talk token hash, `default` without one: `get/note/clear(key)`, last item id/title/intent, 180 s idle, `SAGE_TALK_CHAT=0` turns it off) lets `talk_api.understand(text, key)` aim "make it 7", "push it to tomorrow", "mark it done", "done with it", "snooze it" at the last item when the rules found no target (`_follow_up`; item must still be open); `commit` calls `talk_session.note` after a task is saved or changed; `tests/test_talk_session.py`; Sage asks back (`talk_session.ask/clear_question`: one open `question` {kind, item_id, options, at} per key, same 180 s, off with `SAGE_TALK_CHAT=0`; `talk_api._ask_back` after `commit` of a new `add` with no due/remind time (kind `remind`) or an `event` with date+time (kind `event_remind`, 30 min before), never hidden or low-confidence items, reply gets `ask {kind, say, options}` and the question appended to `say`; `talk_api._answer` at the top of `understand` takes yes/no or, for reminders, a time ("at 6", "tomorrow 9"): no/yes/time return a stored `ack` or `remind_set` entry at tier `read` so the page commits it at once with no card and no Undo (undo would delete the task); yes on a dated task = its date at 09:00, else kind `remind_time` asks "What time?"; anything else clears the question and runs normally; page shows `ask.options` as chips via `talkFlow.chipsFor`, a tap sends the text through understand; hands-free turn (page only, `TalkApp` + `talkFlow.shouldAutoListen/listenDelayMs/listenLimits`): after a reply with `ask` the page starts one more recording by itself (6 s cap, ends 1.2 s after speech via the `Segmenter`, then the normal understand flow), after `listenDelayMs` when Herald spoke it (page can't hear the Pi speaker; about 0.4 s a word, 1.5-9 s) or at once; once per question kind and never from an auto turn; no speech or no mic permission: stops, chips stay; "Listening…" label, tap stops; switch "Keep listening after a question" (localStorage `sageTalkKeepListening`, default on) at the bottom of the page; no stream is held open between turns; bare requests ("can you set a reminder", "add a task", "set an alarm"...; `talk_api._bare_kind`) get "Sure. What should I remind you about, and when?" etc. from `understand` with tier `read`, no card and an `ask` {kind `fill_<intent>`}; the next words get the verb put back (`_fill_reply`, unless they start with a command verb) and run the normal path; `Understood.ask` makes the page auto-listen; `tests/test_talk_ask_back.py`), Talk knows you (`talk_knows.py`, off with `SAGE_TALK_CHAT=0`; templates on the Pi, tasks and memory never go to Groq: `address()` reads the name from `memory.user()` ("Call the user Vineeth.", or sir), used only in these answers; `day_answer` for "how's my day", "what's next", "am I free at 5 / tomorrow afternoon" from open non-hidden items, tier read, spoken by `herald_speak` via the `say` entry kind in `talk_api.commit`; "remember that ...", "remember I ...", "note that I ..." (not "remember to") -> tier change confirm card, `memory.remember` on commit, refusal "I can't keep phone numbers, emails or links."; "what do you know about me" reads back 3 facts; checked in `understand` before the device rules; `tests/test_talk_knows_you.py`, eval cat `knows`), hardening (`talk_api.clip_refusal`: a Talk-token clip over 1 MB, 30 s or 20 a minute is refused before the speech model; `talkApi.OFFLINE` message when the Pi is unreachable; delete words with fillers/wake word/"can you" are blocked in `_DELETE_WORDS`), deploy/test notes in `docs/TALK.md` (question forms in `voice_command._answer_kind`: tasks left, reminders, events, week, spoken times, 5 items then "and N more"; `talk_api.herald_speak`: at home + speaker, verbatim, fire and forget, `spoken` in the commit reply, `SAGE_TALK_SPEAK=0` turns it off; timers and alarms made by Talk (`/api/talk/timer` start/add, `/api/talk/alarm` POST) get a Groq-worded confirmation at home via `talk_api.herald_announce` -> `Speaker.announce_command(what, ai_timeout=2)` (curated `command_line` if Groq isn't ready in 2 s; same home/quiet-hours/flag gates; `what` is numbers only, never a title; class `Announce` in the same test file); "what alarms do I have" is `alarm_list` in `voiceCommands.ts`); general-knowledge questions ("what is an astronaut", "what is 2 plus 2") when the rules found no Sage command and the line names none of your data: `talk_ask.py` sends the question line only (text, 200 chars, never audio or saved records) to Groq with the existing key, 2 spoken sentences, 8 s, 20 an hour, `SAGE_TALK_ASK=0` turns it off, `ask` intent in `talk_api.understand/commit`, `tests/test_talk_ask.py`; AI-first routing (`talk_intent.route(text)`, on when `SAGE_TALK_LLM=1`, the model is `ready` and neither `SAGE_TALK_CHAT=0` nor `SAGE_TALK_AI_FIRST=0`; not ready: `llama_helper.warm()` and rules this turn): `talk_api.understand` asks the local model FIRST (small questions one at a time, each with its own tiny GBNF and a shared cached prompt: `kind` (task|reminder|event|done|move|snooze|device|my_data|general|chat|unclear|unknown), then `title`, then `when` (or `ask` for unclear); `_questions`, 5 s for all, 23 few-shots; `check_route` guard: a command's words must have been said; the model's intent and title win and the rules only read its `when` words (`MODEL_SAVES` in `talk_api`); each call logs a `talk-model` line, no words; `tools/talk_llm_bench.py --route` times it on the Pi) after only the empty line, fill/ask-back answers and the delete-word check (delete lines never reach the model); then `command` = `talk_intent.canonical` rebuild through the rules (device/alarm/timer: original text through the rules), `my_data` = rules query, else `what's on <when>`, else `talk_knows.day_answer` for today, `general` = `talk_ask` Groq answer, only if `talk_intent.safe_for_cloud` (no my/me/I/we/our, phone, email or link; else `PERSONAL_SAY` + rules; the old `_PERSONAL` list is not used for this), `chat` = chat reply (Groq only for a greeting-regex line); unknown/timeout/invalid = rules path as before (the old rules-unsure `read()` is skipped when the model was already asked); clarify (`route` `clarify` + `ask`, <= 80 chars and ending "?", else unknown; 5 `_CLARIFY_SHOTS`; `talk_api.understand` replies say=the question, tier read, `ask` {kind `clarify`}, stores `question` {text, round} in `talk_session` (`ask(..., **extra)`); the next line is combined as "<original> — <answer>" and routed again, `CLARIFY_ROUNDS` = 2, then the rules decide; `tests/test_talk_clarify.py`); Talk page: `talkFlow.hideReplyText` (Herald spoke it: no reply text, only "Herald said it", unless buttons/chips/Undo), `talkFlow.modelWait` (opening Talk or tapping the mic waits for the model, polling `llmStatus` every 500 ms, 20 s max, "Waking up Sage…" ring, no recording until ready; disabled model skips the wait; a note when it can't be used; replaces the old "Model loading" note); `_rules` in `talk_api.py` holds the rules path; `tests/test_talk_ai_first.py`; conversational Talk (`talk_intent.py`, off with `SAGE_TALK_CHAT=0`): `greeting()` local regex (hello, thanks, how are you, who are you, good night; no model) and, only when the rules are unsure (confidence < `LOW_CONFIDENCE`, or a plain `add` with no add/remind word) and `SAGE_TALK_LLM=1`, `read()` asks the on-Pi model for `{intent, what, when}` under a GBNF grammar (2.5 s; `check()` guard: intent on the allow-list, every word of what/when must be said by the user, else unknown); `canonical()` rebuilds a plain sentence that goes back through `vc.understand` (engine `llm`, usual tier and card); chat = `chat` entry kind in `talk_api.understand/commit`, tier read, `reply()` sends only the line (<= 200 chars, plus the name from `talk_knows.address()`) to Groq with `speaker.HONEST_PERSONA` tone, 20 an hour shared with `talk_ask`, never a line `talk_ask._PERSONAL` matches unless it is a greeting, else templates; "I'm not sure" card says "Sorry, I didn't get that. Could you say it another way?"; `tests/test_talk_intent.py`, eval cat `knows`; small-model gate, OFF unless `SAGE_TALK_LLM=1`: `llama_helper.py` (localhost llama-server, lazy, idle stop after `SAGE_TALK_IDLE_S`, default 30 min; the Talk page warms it on each mic tap and `talk_intent.route` waits up to 8 s for a loading model, memory/render refusal, breaker), `talk_gate.py` (yes/no, pick one, am/pm; answer needs 80%), wired in `/understand`, `POST /api/talk/warm`, `GET /api/talk/llm-status`, `install_talk.sh --llm`, `tools/talk_llm_bench.py`, `tools/brain_bench.py` (Pi benchmark of candidate GGUFs, 30 grammar-constrained prompts, plus `--hermes --hermes-venv` import/RSS check; no Sage behaviour; `install_talk.sh --llm --model qwen3-1.7b|hermes3-3b` downloads candidates; tests `tests/test_brain_bench.py`), `tests/data/talk_gate_cases.json`, `tests/test_talk_gate.py`; background brain, OFF unless `SAGE_BRAIN=1` (also turns `llama_helper` on; `SAGE_LLM_CTX` sets llama-server `-c`, default 512): `brain.py` (`Job`, `JOBS`, `submit` queue of 20 + one daemon worker, `run_now`; every answer goes through `brain_guard.py` (JSON, exact keys, strings <= 200, no links, then the job's check), else the job's fallback and a `brain: fallback <job> <reason>` line; table `brain_log` keeps 500 rows; the job's timeout is passed to `llama_helper.ask(body, timeout=)`, which bounds the ask-lock wait and the HTTP call, so Talk never waits behind an abandoned call), `tests/test_brain.py`; first job `brain_notice.py` (`JOBS["notice"]`, grammar `{"line"}`, 3 s, used by `Speaker._notice` via `run_now` off the loop for whatsapp/email/message notices when `SAGE_BRAIN=1`: the prompt gets only kind, sender and callMe; the line must name the sender, have no digits and no 4+ letter word of the notification text (`_body_words`, check only); else the `notice_line` templates), `tests/test_brain_notice.py`; second job `brain_tidy.py` (`JOBS["tidy"]`, grammar `{"title"}`, 20 s, background: `looks_rushed` rule picks 1-5 word shorthand/lowercase titles of new items, `maybe_submit` is called after the save in `item_actions.create_item`, `db_server.apply_operations` (web sync, new workItems) and `/api/quick-add`; never hidden, milestone or `source` claude; guard keeps names, numbers, no invented digits; `apply` changes only `title` if still the original and keeps `titleOriginal`, no activity row (nothing writes `activities` server-side); `POST /api/items/{id}/untidy` restores it; web: "Tidied by Sage · Undo" line in `TaskInspector`; `tests/test_brain_tidy.py`); third job `brain_digest.py` (`JOBS["digest"]`, grammar `{"facts": [1-3 strings of 1-100 chars]}`, 60 s; `gather(day)` = counts only from `entities` (tasks done that day in the Sage time zone, overdue, habits done/missed) plus up to 5 overdue titles and 5 missed habit names, hidden items left out entirely; check: each fact names a given title/habit or is built on a given count, no other numbers, no invented capitalised names; apply = `memory.remember` each; fallback = one plain fact from the counts, nothing if the day had no activity; `run(local_now)` started in `db_server` startup: at 03:00 Sage time (`DIGEST_TIME`) when `SAGE_BRAIN` is on, queues yesterday once, the day kept in `metadata` key `brainDigestDate`; `tests/test_brain_digest.py`); fourth job `brain_worth.py` (`JOBS["worth"]`, grammar `{"say": "yes"|"no"}`, n_predict 8, 2 s, `Job.n_probs=5`: `brain._run` then passes llama's `completion_probabilities` to `check` as `facts["_probs"]`; the answer counts only if the raw probability of the yes/no word is >= 0.8): `Speaker.on_phone_notification`, after every code rule (ignored apps, unknown numbers, bank, regulars-only, digest, per-sender gap, quiet hours) has decided to say a whatsapp/email/message notice and `SAGE_BRAIN` is on, `_announce_if_worth` asks it off the loop (input: kind, sender, sender rank new/occasional/regular, HH:MM, home/away, work/chill mode, memory context; never the notification text); only a confident "no" skips speaking (Herald note `silent`, `brain: low value`); low confidence, timeout, off or any failure says it as before; calls never go through it; `tests/test_brain_worth.py`; `backup.make_backup` also copies `brain-memory/` beside each DB copy as `sage-<stamp>.brain-memory/` (pruned with it); memory for the brain (plan B, a small copy of Hermes Agent's memory pattern; API kept small so Hermes can replace it): `memory.py` keeps `USER.md` (1500 chars, seeded once from Herald `callMe` + chosen time zone) and `MEMORY.md` (60 lines `YYYY-MM-DD fact`, 160 chars each, oldest dropped, phone numbers/emails/links refused) in `data_dir.data_dir()/brain-memory/`; `context(query)` (USER + 3 best-matching facts, 600 chars) is passed by `brain._context` to every job's `prompt(facts, context)`, shown only if non-empty as "What you know about the user:" in `brain_notice` and `brain_tidy`; `GET|POST /api/brain/memory`, `PUT /api/brain/memory/user`, `DELETE /api/brain/memory/{index}` (`enabled` = SAGE_BRAIN); web `modals/BrainCard.tsx` (Settings > Bluetooth, under the Herald card); `tests/test_memory.py`; real Hermes Agent memory: `SAGE_BRAIN_MEMORY=hermes` points the same API at Hermes's own files, `$SAGE_HERMES_HOME` (default `~/.hermes`)`/memories/MEMORY.md` + `USER.md`, entries joined by `\n§\n`, caps 2200/1375 chars, Hermes's flock `.lock` files used; `memory.hermes_dir()` is None (plan B) unless that env is set and the home exists, one log line otherwise; `backup._copy_memory` also copies it as `hermes-memories/`; Hermes stays in its own venv `~/hermes-venv`, never in Sage's; fixture `tests/data/hermes_home/`, class `HermesBackend` in `tests/test_memory.py`) |
| In-app voice | `layout/VoiceAssistant.tsx`, `services/voiceListener.ts` | `voice_assistant.py`, `voice_stt.py` (always local, never a cloud service: `local_stt.py` = faster-whisper in one low-priority worker, install with `deploy/install_pi.sh --only talk`, tests `tests/test_local_stt.py`, timing `tools/talk_stt_bench.py`), `/api/voice/*` |
| Item detail, task row | `tasks/TaskInspector`, `common/TaskRow`, `CompleteButton`, `SwipeRow`, `SpinnerCheck` | `item_actions.py` (done, snooze, tomorrow) |
| Repeats, reminders, doses | `utils/recurrence.ts`, `reminders.ts`, `doses.ts`, `common/RepeatSelect`, `DoseTimesPicker` | `notifier.py` |
| Push and email | `modals/NotificationSettings`, `public/sw.js` | `notifier.py` (VAPID push, SMTP, scheduler) |
| Habits, goals | `habits/HabitViews.tsx`, `utils/habits.ts` | `notifier.py`, `item_shape.py` |
| Projects, types, branches | `projectTypes.ts`, `common/ProjectTypePicker`, `ProjectFront`, `branches/` | `item_shape.py`, `placement.py` |
| Work / Chill modes | `lifeMode.ts`, `common/ModeSwitch`, `ModePrompt`, `modals/ModeSettings` | `life_mode.py` |
| Hidden tasks | `views/HiddenView`, `common/HiddenWorkLine`, `services/items.ts` | `item_shape.py`, `claude_api.py` |
| Holidays | `utils/holidays.ts`, `modals/HolidaySettings`, `common/HolidayTag` | |
| Rituals | `modals/MorningPickThree`, `EveningShutdown`, `WeeklyReview` | |
| Notes, lock, thought maps | `notes/RichNoteEditor`, `NotesLock`, `ThoughtMapView`, `ThoughtTree`, `thoughtMap.ts`, `ReportNoteView`, `reportFrame.ts`, `DrawingPad` | `claude_api.py` (`/maps`, `/notes/push`) |
| Canvas | `canvas/ExcalidrawBoard`, `ThinkPanel`, `boardEdits`, `boardTemplates`, `markdownChart` | `canvas_thinker.py` |
| Radar: Signals, brief | `radar/SignalsTab`, `RadarBriefCard`, `modals/RadarSettings` | `radar.py`, `prices.py` |
| Radar: Markets | `radar/MarketsTab` | `markets.py` |
| Radar: research, Studio, Vault, Ideas | `radar/StudioTab`, `VaultTab`, `IdeasTab`, `IdeaPage` | `radar_research.py` |
| Radar: Lab | `radar/LabTab`, `EdgeEditor` | `sparks.py` |
| Radar: industry search | `radar/IndustrySearch`, `IndustryPage` | `industry.py` |
| LUMO page | `components/lumo/*Tab.tsx`, `DepthFacePanel`, `ScreenFitPanel`, `alarmSounds.ts`, `modals/DeskClockSettings`, face pictures in `public/lumo-faces/`; light scenes on the Lights tab, sunrise on Alarms, focus sessions on Timers (types and Today button labels in `services/lumo.ts`; the 2.25 controls hide when the Pi doesn't send their settings) | `desk/` (below) |
| Where you are (Home/Work/out via iPhone Shortcuts) | `modals/LocationGuide` (inside `CaptureGuide`), `services/location.ts` | `location.py`, `notifier.place_nudge` (tasks labelled `@Place`), `/api/presence/location`, `/api/presence/places/{name}`, `/ws` WHERE |
| Bluetooth, phone link | `modals/BluetoothSettings`, `common/PhoneCorner`, `PresenceCard` | `bluetooth_control.py`, `phone_link.py`, `presence.py` (tests: `test_phone_robust.py`). Every phone notification is saved by `notification_log.py` (table `phone_notification_log`, tests: `test_notification_log.py`); the connector tool `sage_notifications` reads only that table (temporary, for debugging; contains message text). Each watcher pass has a limit (`SAGE_PHONE_TICK_TIMEOUT`, 60 s) and a watchdog outside it (`SAGE_PHONE_WATCHDOG_AFTER`, 150 s): a hung pass counts as "phone not seen" and names the stuck step; the watcher beats `system_health`. `/ws` sends have a limit too (`SAGE_SOCKET_SEND_TIMEOUT`, 5 s; tests: `test_event_hub.py`) |
| Herald (voice on the soundbar) | `modals/SpeakerCard` (state line "Quiet until 1:45" / "Sleeping" / "Normal", buttons Quiet 1h / Sleep / Resume, learned bedtime, switch "Learn my bedtime"), `services/speaker.ts` | `speaker.py`, `herald_quiet.py` (keep quiet, sleep mode, learned bedtime, catch-up; tests `test_herald_quiet.py`), `day_sense.py` (Day Sense: one state out/settling/active/winding/asleep/waking/call from home, time in room, charging, your activity, good night; Settings: speaker card shows Day Sense (state, why, learned window, Hush 20 min / Call's over / That's wrong via `services/daySense.ts`, `POST /api/day-sense/wrong`), Shortcuts tab section "Calls and sleep for Herald" (`CaptureGuide.tsx`); quick goodbye: `life_mode.ArrivalWatch` `leaving` fires after `SAGE_EARLY_GOODBYE_SECONDS` (15) of being gone and calls `speaker.on_leaving` (goodbye + heads-up), the trip itself still counts after the 180 s hold (`on_leave` skips the goodbye if already said), `FLAP_S` 240 s; `day_rhythm.py` (learns your sleep start/wake per night from Day Sense's own changes, last 28 nights in `metadata` `daySenseNights`; from 5 nights a sleep window; tests `test_day_rhythm.py`), `herald_journal.late_returns` = final return of the night 90+ min past YOUR usual and after 23:00, nothing before 14 nights, remark said at most weekly by day in the briefing only, welcome fits quick/long/again trips (`speaker.trip_bucket`), the fixed quiet hours let go once your nights are learned, `speaker._quiet` holds lines while it says asleep (setting `daySense`), every line kind waits during a call (`CALL_EXEMPT_KINDS`), `POST /api/herald/hush` and `POST /api/presence/hint` (call_start/call_end/sleep_on/sleep_off) for calls Sage can't see; `GET /api/day-sense`, `daySense` in sage_health; tests `test_day_sense.py`, `test_day_sense_gate.py`), `herald_extras.py`, `herald_journal.py`, `plan_watch.py` (plans spotted in messages: names, numbers, amounts blanked before the AI, drafts you add or dismiss; tests: `test_plan_watch.py`), `speak_worker.py`, `/api/speaker/*`, `/api/herald/presence`, `/api/plans` |
| Spotify and arrival music | `modals/SpotifyCard` (also: client id/secret + Connect library) | `spotify.py` (Soloist, PipeWire bridge; settings `webClientId/webClientSecret/webRefresh`, secrets never sent out), `room_music.py`, `audio_probe.py`, `/api/spotify/*`; voice "play <name>": `spotify_web.py` (Web API: your playlists first, exact then fuzzy >= 0.8, else search playlist/artist/album/track; PKCE sign-in `POST /api/spotify/web/login`, `GET /api/spotify/web/callback` (gate-open, one-time state), `POST /api/spotify/web/disconnect`; client-credentials search if not connected; not set up: "I need Spotify search set up in Settings > Bluetooth > Spotify.") played via Soloist `play` uri; `voice_assistant._play_named`, music action `play_named` + `query`; voice volume is always the Pi master volume (`_volume`), now_playing answers "title \u2014 artist" (Spotify, else phone); no repeat command (Soloist has no known set_repeat); tests `tests/test_talk_music.py` |
| Drop share links | `views/DropView`, `services/drop.ts`, Notes share menu | `drop.py` |
| Instagram numbers per content page (numbers block of the Content dashboard) | `views/ContentStats.tsx` (`ContentStats` one page: connect flow + header with range buttons; `AllPagesStats` one line per connected page), `views/InstagramBoard.tsx` (the dashboard: KPI strip, trend line, PC-only combined chart, top posts, All posts = every saved post made in Sage or not with all details, side panel; range buttons 7/30/90d plus 100/200/300d once `social_day` holds that many days, from `overview().ranges`), `services/social.ts` | `social.py`: free "Instagram API with Instagram Login" on graph.instagram.com (v25.0, `SAGE_SOCIAL_API_VERSION`). Pi-only tables `social_account`, `social_day` (one row a day, kept forever), `social_media`, `social_media_snap`, `social_media_day` (every post's numbers each day, kept forever) (NOT in SYNC_TABLES, so no phone, no Sheets backup); the long-lived token stays on the Pi and `run()` refreshes it and pulls daily at `SAGE_SOCIAL_HOUR` (6). `_insights` drops any metric Meta refuses instead of losing the pull (`impressions` died 21 Apr 2025, `views` replaced it; media uses `saved`). `window_insights(project, days)` asks Meta live for the last 7/30/90 days (since/until, 10-min cache, 30-day pieces if refused) and `GET /api/social/{p}/overview?days=` uses it for the tiles, falling back to the stored daily snapshots; ranges over 90d come only from the stored days. `overview` also returns `ranges`, `storedDays` and `changes` (% vs the period before). `media_list` follows Instagram's pages up to `SAGE_SOCIAL_MEDIA` (100) posts per pull. `_match_sage` ties an Instagram post to the Sage post/reel it came from. Setup guide: `docs/social-setup.md`. Tools `sage_social_overview/posts/post/refresh` (`sage_social_posts` takes `sort` and also returns each post's title, hashtags, the Sage script it came from as `source`, a `top` winner per number and `hashtagStats`) |\n| One Add (post or reel) | `content/AddContent.tsx` (`openAddContent`, post-or-reel then in-app guide `content/FormatGuide.tsx` from `GET /api/posts|reels/format`), opened by the Add button in `views/ContentHub.tsx` and by the empty-state buttons of Posts/Reels. Then `NewPostScreen`/`NewReelScreen` run Script > Look > When with `content/StepBar.tsx` (editing stays one screen). A content project's own page has NO content controls: it is a plain board (like Baby Kolourz) | |
| Content pipeline (ideas, scripts, posts, reels, schedule) | one sidebar door "Content" = `views/ContentHub.tsx`: a **Personal \| Commercial** switch on top (state `contentSide` in `App.tsx`, remembered in localStorage `sage.contentSide`; `Project.contentKind` 'commercial' else personal; helpers `sideOfProject`/`inSide` in `services/contentPieces.ts`; commercial = posts only, no Reels tab, no "No project", reel pickers skip commercial projects, set in the project form in `layout/Sidebar.tsx`; `api.projects.create` whitelists `contentKind`), then a project dropdown (All / a content project / No project, state `contentScope` in `App.tsx`, helpers `NO_PROJECT`/`scopeProjectId`/`inScope` in `services/contentPieces.ts`) + the one Add button over tabs Dashboard / Posts / Reels. Dashboard = `views/ContentDashboard.tsx`: numbers (`views/ContentStats.tsx`) + `views/ContentCalendar.tsx` in one view, with a Week|Month toggle (Week plans upcoming approved items; Month audits by day, posted history included). Only approved pieces show on the calendars (`isApproved` in `contentPieces.ts`); scheduling a date (or creating with one) auto-approves it in `posts.py`/`reels.py`, so there is no separate approve step. The main `CalendarView`/Today show upcoming approved, not posted. Drag an unscheduled card opens a time picker; Set/Change time button + picker on each card; shared helpers `services/contentPieces.ts`; add/move a post or reel to a project `common/ProjectLink.tsx` -> `posts.relink_project`; Won't post lives on each post/reel page; scheduled posts/reels also show as chips in the main `CalendarView` and the Today "Posting today" strip via `services/contentCalendar.ts` (`useScheduledContent`, `openChip`) | `content_link.py` (task -> piece: dragging a content task to Published marks the post/reel posted, to Incomplete drops it, back to a working stage restores it; called from `db_server.apply_operations`), `posts._task_stage` / `_when_fields` (piece -> task: stage incl. Recording for a reel waiting on a voice, and the slot as the task's dueDate/dueTime), tests `tests/test_zz_content_link.py`; `posts.py` / `reels.py` `scheduledFor` + `POST .../schedule`, `POST .../project`, `POST .../skip` (Won't post, `wontPost`) |
| Posts (carousels) | `views/PostsView`, `components/posts/` (Add pictures in NewPostScreen), `modals/PostPictureKeys` | `posts.py` (uploads: `POST /api/posts/with-pictures`, `PUT /api/posts/{id}/pictures` (replace all), `GET|POST /api/posts/{id}/pictures` (list / add), `DELETE /api/posts/{id}/pictures/{name}` (remove one); a post takes only as many pictures as its script names; `GET /api/posts/format?kind=shop` = SHOP_FORMAT.md; `tests/test_zz_post_pictures.py`), `posts_copies.py`, `lowprio.py`, `content_engine/` |
| Studio style (commercial posts) | `layout/BrandKitForm.tsx` (in the project form, commercial only), `services/brandKit.ts`, `Project.brand` (whitelisted in `api.projects.create`); logo on the Pi in `sage_brand_logos/<projectId>/` via `brand_logo.py` (`PUT/GET/DELETE /api/projects/{id}/logo`, tests `test_zz_brand_logo.py`; deleting a project leaves its logo: known leftover) | `content_engine/styles/studio/` (8 templates + `plain.html` for old types, `base.css`), `content_engine/src/autocontent/spec/studio.py` (parser, `inr`, fallback), `render/studio.py` (brand kit, font pairs, logo read-only), CLI `--brand`, `posts.brand_kit()`/`_default_style`, fonts in `assets/fonts/`, fixtures + `tests/test_zz_studio.py` |
| Reels (videos) | `views/ReelsView`, `components/reels/` | `reels.py`, `content_engine/src/autocontent/reel/`, `deploy/install_reels.sh`; script headers `fps: 24-60` and `quality: standard\|high\|max` (x264 preset/crf, `compose.QUALITY_PRESETS`); no fixed render timeout, a stall watchdog instead: env `SAGE_REELS_STALL_S` (900), `SAGE_REELS_MAX_RENDER_S` (21600), optional `REEL_PRESET`; `script.hook_score` + `HOOK_*`/`CTA_*` warnings in `check_reel`, `hookScore` in `reels.check`, tests `tests/test_reel_hook.py`; header `cold_open: on|off|<text>` -> `reel/cold.py` (card + delayed voice), `script.cold_open_text`, `pipeline.make_reel` shifts every time by `COLD_OPEN_SECONDS`, tests `tests/test_reel_cold_open.py`; `## recap` (dark SAVE THIS list) and cta `choice: A | B` are sugar rewritten by `script.expand_sugar` before the spec is read (issue lines mapped back), `first_comment` -> `firstComment` in `reels.check`, `reel.json`, `sage_reel_get`, tests `tests/test_reel_recap.py`; `captions: on|off|bold|box|minimal` -> `captions.PRESETS`/`_preset_css`, tests `tests/test_reel_captions.py`; `social.posts` adds `watchSeconds`/`reelSeconds`/`holdPct` per reel (`_add_watch`) |
| Recordings (parked) | `views/RecordingsView`, `services/recordings.ts` | `recorder.py` (routes need `SAGE_MIC=1`) |
| Sign-in | `notes/NotesLock`, `modals/SecuritySettings`, `common/TrustDevicePrompt`, `services/passkeys.ts` | `access_gate.py`, `passkeys.py` |
| Claude access | | `claude_api.py`, `docs/claude-access.md`, `deploy/claude_access.sh` |
| Health, logs, outages | `modals/SyncDiagnosticsModal` | `system_health.py`, `logstore.py`, `diagnostics.py`, `uptime.py` |
| Trash, import, export | `modals/TrashModal`, `utils/dataImporter`, `calendarExport`, `imageExport` | |

## Pi server `raspberry_pi/`

| File | What it does |
| --- | --- |
| `db_server.py` | FastAPI app: sync, `/ws`, settings, notifications, phone, Bluetooth, Herald, desk routes; mounts routers and the built web app |
| `db_writer.py`, `sqlite_tuning.py`, `data_dir.py`, `web_files.py` | Single DB writer thread; SQLite pragmas for slow disks; SD card data dir with fallback; fast static serving |
| `access_gate.py`, `passkeys.py` | Password gate and cookie; trusted-device sign-in |
| `notifier.py` | Push, email, email capture, `scheduler()` |
| `backup.py` | Nightly DB copies (`SAGE_BACKUP_*`) |
| `claude_api.py` | `/api/claude/*` REST and `/mcp/{token}` MCP server (tools `sage_*`) |
| `item_shape.py`, `placement.py` | Python copies of `items.ts` and `placement.ts` |
| `item_actions.py`, `quick_add.py` | One-item changes; quick-add parser |
| `chat_capture.py`, `canvas_thinker.py`, `voice_command.py`, `voice_assistant.py`, `voice_stt.py` | AI for Chat, Canvas, Siri and voice |
| `voice_siri.py`, `voice_clock.py` | The Siri shortcut's front door (Talk's blocks first, then tasks); alarm and timer wording, a Python port of `parseVoice` in `voiceCommands.ts` (keep both in step) |
| `radar.py`, `radar_research.py`, `markets.py`, `prices.py`, `sparks.py`, `industry.py` | Radar (most have their own `router`) |
| `content_archive.py` | Every 7 days (rolling window saved in `sage_content_archive.json`, started from `db_server` next to `content_schedule.run()`): zips the OUTPUTS of posted posts/reels into `content_archives/sage-content_<start>_to_<end>.zip` (inner names `<date made>_<title-slug>_<Project-Name>`), verifies with `testzip()`, sets `archivedIn`, deletes the originals (keeps thumbs/poster/scripts), emails "compressed" with no link; `sage_health` `contentArchive`; tests `tests/test_zz_content_archive.py` |
| `posted_cleanup.py` | When a post/reel is marked posted (`posts_posted`, `reels_posted`, `content_link`): keep the finished video/slides, delete working files + unshared stock footage; posts also lose uploaded + shared source pictures (`sage_post_pictures/<id>`, `images/` files listed in `post.pictures`, set from the engine's `PICTURE USED:` line); total freed in `sage_health` `reelMaker.postedCleanup`; tests `tests/test_zz_posted_cleanup.py` |
| `drop.py`, `posts.py`, `posts_copies.py`, `reels.py`, `recorder.py`, `social.py` | Drop, Posts, Reels, Recordings, Instagram numbers routers |
| `content_schedule.py` | Background loop (every minute): a post/reel saved with a date (status `planned`) is drawn 1 hour before its slot, or earlier when the Pi is idle and the slot is within 24 h; Herald says when it is ready (`speaker.on_content_ready`). Also `remind_due`: a Ready item with a date gets push + email + Herald (`speaker.on_post_due`) at the post time and once next morning (09:00) if not posted (`remindStage`); dates over 3 days old stay silent. Env `SAGE_CONTENT_LEAD_MINUTES`, `SAGE_CONTENT_EARLY_HOURS` |
| `life_mode.py`, `phone_link.py`, `bluetooth_control.py`, `public_link.py` | Modes, iPhone BLE, Bluetooth, public URL |
| `speaker.py`, `speak_worker.py`, `herald_extras.py`, `herald_journal.py`, `plan_watch.py`, `call_tasks.py` (missed call -> call-back task), `sender_rank.py` (who messages you, learned by counts), `room_music.py`, `spotify.py`, `audio_probe.py` | Herald, music, audio diagnostics |
| `redact.py` | Blanks API keys and tokens in the log, event registry and diagnostics |
| `event_registry.py` | Structured event stream (`events` SQLite table) behind the `/events` page and the `sage_registry` tool |
| `notification_seen.py` | Fingerprints of phone notifications already seen, so a reconnect or restart does not repeat them |
| `instagram_link.py` | After a post or reel is marked posted, finds it on Instagram and saves its link |
| `system_health.py`, `logstore.py`, `diagnostics.py`, `uptime.py`, `lowprio.py` | Health report, capped log, blackout probe, "back up" emails, nice/ionice for heavy jobs; `uptime.py` says the spoken "back online" line at most once per `ANNOUNCE_GAP_SECONDS` (300; `lastBackOnlineAt` in `sage_uptime.json`, kept across restarts). Herald's arrival greeting (briefing or welcome) and back-online share one `HERALD_GAP_S` guard; the recap has its own |

### Desk clock `raspberry_pi/desk/`

| File | What it does |
| --- | --- |
| `run.py` | Starts the clock from `db_server.py` startup |
| `link.py` | Clock websocket :8765, pairing, `cmd` out and `evt` in |
| `desk.py`, `controller.py` | What the clock shows and what buttons do; `Desk.music_tick` turns LUMO to Now playing while Spotify plays on the Pi (`SPOTIFY_STATE`) and to the clock 10 s after it stops (setting `music.auto`, tests: `test_desk_music.py`) |
| `settings.py`, `alarm_store.py`, `alarms.py`, `tools.py` | Clock settings, alarms, timer and stopwatch |
| `song.py`, `art.py`, `ambient.py`, `today.py` | Now playing, album art, weather and vitals, Tasks screen |
| `depth.py`, `gallery.py` | Depth clock face; away gallery and photo frame |
| `scenes.py`, `complete.py`, `missed.py` | Firmware 2.25: ticking tasks, focus, next event, rain, away, voice, sunrise; finishing a repeating item from the clock; what you missed while out (tests: `test_desk_scenes.py`) |
| `ota.py` | Firmware updates over Wi-Fi |
| `together.py` | LUMO with Sage and Herald: night look when asleep, phone cards held, quiet focus, Today after the briefing, hold OK for quiet (setting `herald`; tests `test_desk_together.py`); voice side `Speaker.on_moment`, `on_briefed`, `on_focus`, `toggle_quiet` (tests `test_herald_together.py`) |

Clock protocol: the clock sends `evt` HELLO, READY, STATUS, BTN, TRIAL, OFFLINE,
DEPTH_NEED. The Pi sends `cmd` such as CLOCK, SCREEN, SHOW_TASKS, ALARMS,
ALARM_RING, NOTIF, SONG_INFO, LIGHTS, HAPTIC, TONE, WEATHER, FIT, OTA, REBOOT,
and on firmware 2.25+ TASK_SEL, TASK_DONE, TIMER focus fields, MISSED, RAIN,
NEXT, VOICE_STATE, AWAY, SUNRISE, NIGHT.

### Content engine `raspberry_pi/content_engine/`

`src/autocontent/`: `spec/` (script parser and checks; `spec/overlays.py` lets a post slide carry the reel's `objects:` and `diagram:` lines and draws them finished, tests `tests/test_post_overlays.py`), `pipeline/` (extract,
compose, verify), `validators/`, `render/` (slides, charts, halftone), `reel/`
(timing, voice, captions, compose), `llm/` (groq, gemini, ollama, fake),
`ingest/`. `POST_FORMAT.md`, `SHOP_FORMAT.md` (commercial: the 8 studio templates and when to use each; `sage_post_format` with `shop: true`) and `REEL_FORMAT.md` are the script formats Claude
reads (`tests/test_reel_format_guide.py` parses every example in the reel guide's AI
prompt, so the guide can't drift from the engine); `config/` holds brand and AI tuning; `styles/` and `assets/` are artwork.

## LUMO firmware `lumo/esp32_client/`

| File | What it does |
| --- | --- |
| `esp32_client.ino` | Setup and main loop |
| `config.h` | Pins, constants, `FW_VERSION` |
| `secrets.example.h` | Copy to `secrets.h` (gitignored): Wi-Fi, Pi address |
| `ws_client.cpp`, `lumo_socket.cpp` | Link to Sage: parses `cmd`, sends `evt` |
| `display.cpp` | Screen switching, classic faces, backlight, screen fit, album art, connecting and update screens |
| `faces.cpp` | Premium faces, the island, the Stopwatch and World screens, cards |
| `faces_horizon.cpp` | Horizon face (the sky at this time of day, also the sunrise before an alarm) |
| `screens.cpp`, `screens.h` | Screens that aren't a clock face: Today, Pi vitals, alarm, timer and focus, missed messages, rain, Sage speaking |
| `screens_music.cpp` | Now playing (the music screen) |
| `draw.cpp`, `draw.h` | Shapes, gradients and the strip painter those screens use |
| `aa_text.cpp`, `aa_fonts.h` | Smooth text, generated fonts |
| `peripherals.cpp`, `tones.h` | Buttons, the row of six lights and its scenes, haptic engine, alarm sounds |
| `clockkeeper.cpp`, `store.cpp` | Free-running clock; settings kept in flash |
| `ota.cpp`, `perf.cpp`, `anim.h`, `partitions.csv` | OTA with trial boot; frame meter; easing; flash layout |

## HTTP API (Pi :8000)

| Area | Routes |
| --- | --- |
| Login | `GET/POST /login`, `POST /api/unlock`, `GET /logout`, `/api/webauthn/*` (status, register, auth, devices, rename, revoke) |
| Live | `WS /ws` (auth frame, then `SYNC_APPLIED` / `SYNC_CLEARED`) |
| Sync | `GET /api/health`, `/api/health/services`, `/api/sync/all`, `/api/sync/changes`, `POST /api/sync/operations`, `POST /api/sync/clear` |
| Backup, storage | `GET /api/backup/status`, `POST /api/backup/run`, `GET /api/storage` |
| Live Pi stats (CPU, GPU, temps, RAM, swap, uptime, both drives) | `GET /api/pi-stats` (`raspberry_pi/pi_stats.py`, card `src/components/modals/PiStats.tsx` in Settings > Advanced > System) |
| Items | `POST /api/quick-add`, `/api/items/{id}/done`, `/snooze`, `/tomorrow`, `POST /api/parse-task` |
| Voice | `GET/POST /api/voice`, `POST /api/voice/transcribe`, `/api/voice/command` |
| AI and keys | `GET/POST /api/canvas/think`, `/api/chat-capture`, `/api/settings/groq-key`, `/api/settings/prices-key`, `/api/settings/logs` |
| Logs | `GET /api/logs`, `/api/logs/slow`, `POST /api/logs/clear` |
| Notifications | `GET /api/notifications`, `POST .../subscribe`, `.../unsubscribe`, `PUT .../prefs`, `POST .../email-password`, `.../test` |
| Email capture | `GET /api/email-capture`, `POST .../password`, `PUT .../prefs`, `POST .../test` |
| Modes | `GET/PUT /api/life-mode`, `POST .../welcomed`, `.../leave` |
| Location | `GET/POST /api/presence/location`, `PUT/DELETE /api/presence/places/{name}` |
| Phone | `GET /api/phone`, `POST /api/phone/notifications`, `DELETE .../{id}`, `POST /api/phone/media` |
| Printers | `GET /api/printers`, `POST .../discover`, `POST /api/printers` (add), `POST .../{name}/default`, `.../{name}/test`, `DELETE .../{name}`, `POST /api/print` (html, printer, title, copies), `POST /api/print/duplex`, `GET /api/print/jobs`, `POST .../jobs/{id}/continue|again|restart {sheet}|reprint {page}|options {quality,mono}`, `DELETE .../jobs/{id}`; Printer drop `GET/POST /api/printdrop`, `DELETE .../{id}`, `POST .../{id}/print` |
| Bluetooth | `GET /api/bluetooth`, `POST .../power`, `.../pairing`, `.../scan`, `.../name`, `.../confirm`, `.../devices/{address}/{action}` |
| Herald, speaker | `GET /api/herald/presence`, `GET /api/plans`, `POST /api/plans/{id}/accept`, `.../dismiss`, `GET /api/speaker`, `GET|POST .../quiet` (`{mode: quiet|sleep|off, minutes?}`), `POST .../quiet/answer` (`{yes}`, from the push buttons in `public/sw.js`), `POST .../settings`, `.../say`, `.../announce`, `.../wifi`, `.../{action}` |
| Spotify | `GET /api/spotify`, `POST .../settings`, `.../volume`, `.../shuffle`, `.../call-over`, `.../arrival-test`, `.../{action}` |
| Desk clock | `GET /api/desk`, `GET/PUT .../settings`, `POST .../settings/reset`, `.../press`, `GET/POST .../alarms`, `PUT/DELETE .../alarms/{id}`, `POST .../ringing`, `.../timer`, `.../stopwatch`, `.../device`, `.../firmware` |
| Depth, gallery | `GET/PUT/DELETE /api/desk/depth`, `POST .../depth/photo`, `.../depth/cutout`; `GET/POST /api/desk/gallery/photos`, `POST .../photos/upload`, `DELETE .../photos/{name}`, `POST .../gallery/preview` |
| Radar | `GET /api/radar/summary`, `/signals`, `/brief`, `/markets`, `GET/PUT /settings`, `POST /refresh`; research `POST/GET /api/radar/research[/{job_id}]`; Lab `/sparks`, `/sparks/make`, `/sparks/{id}/keep|research|dismiss`; industry `/api/radar/industry[/{id}[/ai|/note]]` |
| Social | `GET /api/social`, `POST .../app`, `.../connect`, `GET/DELETE /api/social/{project}`, `GET .../{project}/overview`, `.../{project}/posts`, `POST .../{project}/refresh`, `GET /api/social/media/{id}` |\n| Drop | `GET/POST /api/drops`, `POST .../clip`, `.../{slug}/images`, `/permanent`, `/enabled`, `/extend`, `DELETE .../{slug}` |
| Posts | `/api/posts` (list, create, `status`, `pictures`, `check`, `format`), `/api/posts/{id}` (get, `rerender`, `posted`, `schedule`, `project`, `review`, `restore`, `send`, delete, `slides/{n}`, `preview/{n}`, `zip`, `qr.svg`) |
| Reels | `/api/reels` (list, create, `format`, `status`, `check`), `/api/reels/{id}` (get, `voice`, `remake`, `posted`, `schedule`, `project`, `review`, `restore`, `send`, delete, `qr.svg`) |
| Recordings | `/api/recordings/*`: parked, only live with `SAGE_MIC=1` |
| Claude | `GET /api/claude/overview`, `/health`, `/history`, `/diagnostics`, `/maps`, `/maps/{ref}`, `POST /quick-add`, `/maps/{ref}/thoughts`, `/notes/push`, Drop, Posts and Reels helpers, CRUD `/api/claude/{table}[/{id}]`; MCP `/mcp/{token}` |
| Other | `GET /api/public-url`; `/` serves the built web app |

Sync tables are whitelisted in `SYNC_TABLES` (`db_server.py`). A new table
needs adding there and in `db.ts`.

## Config

| Where | What |
| --- | --- |
| `.env` (from `.env.template`) | `VITE_PI_BACKEND_URL`, `VITE_PI_API_KEY`, `VITE_GAS_URL`, `VITE_GAS_AUTH_KEY` |
| `/etc/sage/sage.env` on the Pi (written by `deploy/install_pi.sh`) | `API_SECRET`, `SAGE_*` (bind, DB path, branch, backups, email, Groq models, desk, OTA, phone, Radar, Herald, Spotify, Drop, Posts, Reels, diagnostics, SQLite), `GROQ_API_KEY`, `ANTHROPIC_API_KEY` |
| `SAGE_BRAIN`, `SAGE_LLM_CTX` | Pi: 1 turns on the background brain (`brain.py`, shares the `llama_helper` server); llama-server context size, default 512 |
| `raspberry_pi/README.md` | Explains the server settings |
| `lumo/esp32_client/secrets.h` | Clock Wi-Fi and Pi address |
| Settings in the app | Groq and prices keys saved on the Pi via `/api/settings/*`. Server key: browser only (`piBackend.ts`, `sage.piApiKey`) |

## Parked options (kept on purpose, not dead code)

| Option | How it is parked |
| --- | --- |
| Mic Recordings | Sidebar entry commented out in `Sidebar.tsx`; routes only work with `SAGE_MIC=1`; code in `recorder.py`, `RecordingsView.tsx` |
| Pi as a phone speaker | Off unless `SAGE_PHONE_SPEAKER=1` (phone pass-through hidden) |
| Local Ollama AI | Off unless `SAGE_LOCAL_AI=1` (`canvas_thinker`, `chat_capture`, `radar_research`, `voice_command`); also a `content_engine` provider |
| Old LUMO server | `lumo/rpi_server/`, retired; its tests still run in CI |

## Tests

| What | Where | Run |
| --- | --- | --- |
| Web unit tests | `src/**/*.test.ts` | `npm test` (vitest) |
| Types | whole `src/` | `npm run typecheck` |
| Pi server | `raspberry_pi/tests/test_*.py`, `raspberry_pi/test_quick_add.py` | `cd raspberry_pi && python -m unittest discover -s tests` |
| Old LUMO server | `lumo/rpi_server/tests/` | `cd lumo/rpi_server && python -m unittest discover -s tests` |
| Firmware build | `.github/workflows/lumo-firmware.yml` | CI on push |

## Deploy

| File | What it does |
| --- | --- |
| `deploy/install_pi.sh` | Installs venv, builds the web app, writes `sage.env`, installs units; `--only server,web,audio,services` limits it |
| `deploy/auto_sync.sh` + `systemd/sage-autosync.service` | Pulls `SAGE_BRANCH` every 30 s, rebuilds, restarts what changed |
| `deploy/systemd/` | `sage.service`, `lumo.service`, `lumo-obex.service`, tunnel and autosync units |
| `deploy/setup_tunnel.sh`, `cloudflared/` | Cloudflare tunnel |
| `deploy/set_access_password.sh`, `claude_access.sh` | Outside-access password; Claude token and MCP address |
| `deploy/install_depth.sh`, `install_reels.sh`, `install_talk.sh` | Depth-face (optional), reel and local speech-to-text packages (`talk` is part of a full run and required for voice; `--only talk` re-runs it) |
| `deploy/tune_pi_storage.sh`, `migrate_data_to_card.sh`, `move_system_to_card.sh` | SD card data and storage tuning; the last moves the checkout, caches and swap off the USB drive |
| `deploy/alsa/`, `update_server.py`, `update-screen.html` | Surround config; update page while the server swaps |

## If you want to change X, look at Y

| Change | Look at |
| --- | --- |
| How an item is read or counted on any page | `src/services/items.ts` and `raspberry_pi/item_shape.py` (keep both in step) |
| Saving data | `src/services/api.ts` -> `db.ts` -> `syncEngine.ts` |
| Sync rules on the server | `db_server.py` `/api/sync/*`, `SYNC_TABLES` |
| Live updates between devices | `db_server.py` `/ws`, `src/services/liveStream.ts` |
| Today or Inbox contents | `src/utils/taskLists.ts`, `views/DashboardView.tsx`, `InboxView.tsx` |
| Quick-add wording | `src/utils/quickAddParser.ts` and `raspberry_pi/quick_add.py` (tests in both) |
| A notification's timing or text | `raspberry_pi/notifier.py` |
| What Herald says (Groq writes welcome, goodbye and briefing lines in an honest Alfred/Jarvis voice; notification lines come only from local templates and never go to Groq; ordinary messages are held and said as one digest line per `DIGEST_S` (300 s), only phone-`important` ones speak at once; leaving counts after `SAGE_LEAVE_HOLD_SECONDS`, default 180) | `raspberry_pi/speaker.py`, `herald_extras.py`, `herald_journal.py` |
| Keep quiet / sleep mode (state in `metadata` key `heraldQuiet`; bedtimes `heraldBedtimes`, last 14 nights) | `raspberry_pi/herald_quiet.py`: `parse` (phrases, used by `voice_assistant.parse_device`, so Talk too: device intents `quiet` {minutes\|until\|state off} and `sleep` {state}), pure state steps, `catchup_line`, `median_bedtime`/`soft_now`. `speaker.py` `_quiet()` is the one gate beside `in_quiet` (every Herald line; commands too; calls pass in soft, or in quiet/sleep on a 2nd call from the same caller within 3 min), `apply_quiet`, `quiet_tick` (60 min then a silent push \"Still keep Herald quiet?\" tag `herald-quiet`, +60 min, 4 h cap; catch-up line `While I was quiet: ...` kind `catchup`, counts kinds and senders only), `on_leave`/`on_arrival`, `on_alarm_ring` (`desk/desk.py` `on_ring`), `on_wake`; Talk: `talk_api.commit` chat `night` turns sleep on, `talk_intent.template(\"night\")`; settings `learnBedtime`, snapshot `quiet` + `settings.learnedBedtime` |
| A new API route | `db_server.py` or a module's `router`, then a client in `src/services/` |
| A Settings tab | `src/components/modals/SettingsModal.tsx` |
| A new view | `App.tsx`, `views/lazyViews.tsx`, `layout/Sidebar.tsx`, `MobileTabBar.tsx` |
| What the clock shows or a button does | `raspberry_pi/desk/controller.py`, `desk.py` |
| A clock setting | `desk/settings.py`, `src/components/lumo/`, firmware `ws_client.cpp` |
| Clock drawing, lights, buzzer | `lumo/esp32_client/display.cpp`, `faces.cpp`, `faces_horizon.cpp`, `screens.cpp`, `screens_music.cpp`, `draw.cpp`, `peripherals.cpp`, `tones.h` |
| Firmware release | bump `FW_VERSION` in `config.h`; CI builds it and `desk/ota.py` delivers it |
| Radar data sources | `raspberry_pi/radar.py` (`SAGE_RADAR_FEEDS`), `prices.py` |
| Slide or reel look | `raspberry_pi/content_engine/src/autocontent/render/`, `reel/`, `styles/` |
| What Claude can do in Sage | `raspberry_pi/claude_api.py` |
| Pi install or deploy | `deploy/install_pi.sh`, `deploy/auto_sync.sh` |
