# Sage Talk

Sage Talk is a voice app for your phone, opened at `https://<your-sage-address>/talk/`. You tap, speak, and
Sage saves a task, reminder or event, answers what is on your list, runs alarms and timers, controls the
music, volume and lights, or answers a general question. It has its own sign-in link, so it never asks for
the password, and that link opens only Talk (and speech to text), never your tasks.

How a spoken line is handled: your voice is turned into text on the Pi, the rules read the text
(`POST /api/talk/understand`, nothing changes yet), the phone shows what it understood, and a tap on
`/api/talk/commit` runs it. Saves can be undone for 60 seconds. Changes (done, snooze, move) ask for a Yes
first. Deleting or cancelling is refused by voice. A line waits 2 minutes for its commit.

## Deploy

```
cd ~/sage-os && git pull && sudo deploy/install_pi.sh --only server,web,talk,audio
```

`talk` installs the local speech model (faster-whisper); `audio` is the speaker setup Herald uses; `server`
and `web` ship the API and the page. Add the on-Pi helper model only if you want it:
`sudo TALK_LLM=1 deploy/install_pi.sh --only talk` (see `SAGE_TALK_LLM` below).

## Link your iPhone

1. In Sage on the web, open Settings > Sign-in > Talk app and press Create Talk link.
2. Open that link on the iPhone in Safari. It signs the page in.
3. Share > Add to Home Screen. Allow the microphone when asked (Talk needs https).
4. Lost phone or leaked link: remove the token in the same card. It stops working at once.

Treat the link like a password. The Pi stores only a hash of it.

## Switches

Set in `/etc/sage/sage.env`, then `sudo systemctl restart sage`.

| Variable | Default | What it does |
| --- | --- | --- |
| `SAGE_TALK_LLM` | off | `1` turns on the small on-Pi model that settles ties, yes/no and am/pm on unsure phrases. Never changes a time by itself. Needs `TALK_LLM=1` at install (`sudo TALK_LLM=1 deploy/install_pi.sh --only talk`). |
| `SAGE_TALK_ASK` | on | `0` stops general-knowledge questions going to Groq. They are then saved like any other phrase. 20 questions an hour at most. |
| `SAGE_TALK_SPEAK` | on | `0` stops Herald speaking answers and confirmations. It speaks only at home with a speaker set up and not in quiet hours. |
| `SAGE_BRAIN` | off | `1` turns on background brain jobs (notice wording, title tidying) and also the model helper. Not needed for Talk to work. |
| `SAGE_BRAIN_MEMORY` | plan B | `hermes` makes the brain's memory read and write Hermes Agent's own files (`$SAGE_HERMES_HOME/memories/MEMORY.md` and `USER.md`, entries split by `§`), so Hermes Agent and Sage share one memory. If that folder is missing, Sage logs once and uses its own `brain-memory/` files. Nothing leaves the Pi. |
| `SAGE_HERMES_HOME` | `~/.hermes` | Hermes Agent's home (its `HERMES_HOME`) for the `hermes` memory above. Must already exist; `mkdir -p ~/.hermes/memories` or run Hermes Agent once. |

## Privacy

- Speech to text runs on the Pi only. Audio is never sent to Groq or any cloud service.
- Groq gets text only, and only for a general question ("what is an astronaut"): the question line, 200
  characters at most. Never audio, tasks, notes, reminders or anything you saved. A line that mentions your
  own things (my, tasks, today, ...) is never a question for Groq.
- With the on-Pi model on (`SAGE_TALK_LLM`), it reads each line first by small questions, one at a time: what kind it is, then its title, then its day and time. The code checks every answer (title words must be words you said), turns the day words into a date and saves. The rules only step in when the model is off, too slow (5 s in all) or gives an answer the check refuses. Nothing goes to a cloud AI. Each model call is logged as `talk-model` (kind, how long, never your words): read them with sage_logs. Hidden items are never matched or spoken.
- Herald speaks answers verbatim and stays silent if the words contain a hidden item's title.
- Limits on Talk clips: 20 seconds in the app, 30 seconds and 1 MB refused by the Pi, 20 clips a minute.

## Checking it

- Offline eval, no audio and no network: `cd raspberry_pi && python tools/talk_eval.py` (add `--all` for known
  gaps). It exits 1 if a delete-type phrase is not blocked or confirmed, or a phrase meant to be saved is read
  as a question. Cases are in `raspberry_pi/tools/talk_eval_cases.json`; alarm and timer lines are checked by
  `npx vitest run src/talk/talkEval.test.ts`. Add a case whenever a phrase is misread.
- Tests: `cd raspberry_pi && python -m unittest tests.test_talk_eval tests.test_talk_api tests.test_talk_commands`.

## Troubleshooting

- "Local voice failed" or no text comes back: the speech model is not installed or the Pi is low on memory.
  Run `sudo deploy/install_pi.sh --only talk`, then check the Sage service log (`journalctl`) for a `local_stt` line.
  The first clip after a rest is slower while the model loads.
- "Can't reach Sage": the phone is not on home Wi-Fi or Tailscale, or the Pi is down. Open the Sage web app
  on the same phone to confirm.
- "That clip is too long" or "Too many clips": keep it under 20 seconds, wait a moment between clips.
- Nothing playing (music or volume): Spotify must be linked and a speaker or device active. Start playback once
  on the speaker from Spotify, then try "play".
- No Herald (the Pi doesn't speak): Herald speaks only at home (the phone must be seen by the Pi), with a
  speaker set up (`--only audio`), outside quiet hours, and with `SAGE_TALK_SPEAK` not `0`. Speaking an answer is
  never needed: the answer is always on the phone screen.
- Token rejected / asks for a token: the link was removed or mistyped. Create a new one in Settings.
- Saved "what time is it" or "tell me a joke" as a task: Talk does not answer these yet. Undo within 60 seconds.
