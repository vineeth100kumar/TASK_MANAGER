# Notes for Claude

- Start with [CODEMAP.md](CODEMAP.md): where every folder, feature, API route,
  config value and test lives. Update it when you add or move any of those.
- The Pi deploys `claude/project-thread-clc1ti` (its `SAGE_BRANCH`), not `main`.
  Open PRs against that branch.
- Parked options stay in the code on purpose (see "Parked options" in the map).
  Don't delete them as dead code.
- Checks before a PR: `npm run typecheck`, `npm test`, `npm run build`, and
  `cd raspberry_pi && python -m unittest discover -s tests`.

## Standing rules (apply to every task)

1. **Think before coding.** State assumptions; if there are several readings, present them; say if a simpler way exists; if unclear, stop and ask.
2. **Simplicity first.** Minimum code that solves it. No unrequested features, abstractions for one use, config, or error handling for impossible cases.
3. **Surgical changes.** Touch only what you must, match existing style, mention (don't delete) unrelated dead code. Every changed line traces to the request.
4. **Goal-driven.** Turn the task into a check (failing test first for bugs). For multi-step work state a short plan with a verify step each, and loop until verified.

## Project rules

- **Log progress in Sage.** After every finished Sage or LUMO change (feature, fix, firmware or software update), add a dated milestone to the "Sage" project in the Sage app via the `sage_*` connector tools: right branch (new branch for a new line of effort), marked done, with PR links. Do this before calling the work complete. If the `sage_*` tools are missing, say so in one line.
- **PRs.** Open against `claude/project-thread-clc1ti`. Assign and request review from `vineeth100kumar`. Start the PR body with the attribution lines the project gives you.
- **Deploy to the Pi:** `cd ~/sage-os && git pull && sudo deploy/install_pi.sh --only server,web` (add `audio`, `services` when changed).
- **Python on the Pi:** use `raspberry_pi/venv/bin/pip`.
- **Sage runs only on the Pi.** The laptop is never a server.
- **Voice STT runs locally on the Pi, never a cloud service (never Groq).**
- **Radar stays off.** Respect the Herald and notification privacy rules in CODEMAP.md.
- **Local-only context** (paths, notes) is in `CLAUDE.local.md`, not committed.
- **Models:** small changes Sonnet medium; bigger changes Opus medium/low (user is short on credits).
