# Testing backlog

The [MVP acceptance checklist](../docs/mvp-contract.md#acceptance-checklist) tracks
the required behavior and owning phases. Core real-use checks below belong to
Phase 5 even though this file lives in `post_mvp/`. They remain open until actual
verification is recorded; defining the contract does not complete them.

Real-use scenarios recorded as unexercised on 2026-10-19:

- Plugin route through a real marketplace install (`/plugin marketplace add`
  + `/plugin install`), not just `claude --plugin-dir`.
- A long session with several tasks: one note per task, no nagging.
- Claude answering "nothing meaningful changed" to the Stop hook.
- SessionEnd when a session is closed from the desktop app (the first trial
  left its state file behind; see Phase 5 notes).
- Safety net on a real repo: commits made in the terminal after a session's
  note (should count as explained), a GitHub squash merge, a force-push that
  makes `last_synced_commit` unreachable, and origin ahead of local main.
- Interrupted sync/reinit: stop the original agent, restore with
  `hippo sync --recover`, retry, and read the resulting docs in a fresh session.
  Local failure-injection evidence is in the [Phase 3 record](../docs/phase3-verification.md).

Longer-term capacity observation:

- Measure the size and read cost of archived notes, resolved gap evidence, and
  per-path Git coverage progress after several months. `noted-files.json` is a
  legacy file and is no longer updated or trusted for coverage.
