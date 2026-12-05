# Phase 1: project, Git, and command correctness

This records the implementation and local verification for Phase 1 of the
[MVP contract](mvp-contract.md). Real Claude journeys remain Phase 5.

## 1A — Project identity and destinations

Project IDs must be canonical UUIDs. Metadata must match the containing project
folder and the repository using it. Copying `.hippo` into another repository
does not silently connect that repository to the original memory. An explicit
`hippo link --reuse UUID` still reconnects moved or re-cloned repositories.

Managed writes check their destinations. Recursive init, sync, unlink, and
engine replacement operations check their trees before copying or removing
files. Symlinks beneath `~/agent-memory` are rejected, including links pointing
to a different location within memory. Relocating the entire memory root with
a symlink remains supported. External Claude settings symlinks keep their
existing behavior. Session IDs must be single filename components.

The registry and metadata receive validation errors instead of being used as
unchecked paths. Status reports unavailable project memory; unlink by UUID
still works when the original repository has disappeared.

## 1B — Git failures and snapshots

Git subprocess handling is shared in `hippo.git`. Unexpected exit statuses,
process-launch failures, timeouts, and malformed machine output raise explicit
errors. Empty repositories, a missing optional remote, and unchanged trees
remain valid results.
Missing Git author configuration retains the existing `unknown` author fallback;
configuration corruption still surfaces as a failure.

Patch creation reads changed files and hashes before publishing the note. A
failed read therefore leaves no new note claiming successful capture. Hook
inspection failures are logged and leave existing session state unchanged while
allowing the coding session to continue. Failed sync inspection does not advance
the Git checkpoint. Scheduled sync records a failure; only a live competing
sync lock is treated as a harmless skip.

Snapshot export and extraction are checked separately. The archive is spooled
through a temporary file, avoiding a complete in-memory archive. Neither failed
process can supply a partial snapshot to the agent, and the snapshot directory
is cleaned up on failure.

## 1C — Filenames and content hashes

Git filename lists use NUL delimiters and filesystem decoding. Spaces, Unicode,
tabs, newlines, quotes, and leading hyphens remain part of the filename. Hashing
uses bounded argument batches instead of a newline-delimited input protocol,
preserves Git clean filters, and hashes symlink text rather than target contents.
Fingerprint encoding preserves filesystem bytes.
Explicit notes naming a merge commit retain the previous handling of files
changed during conflict resolution. The catch-up merge policy is unchanged.

## 1D — Commands and literal arguments

Commands are represented as argument tuples until they need shell text.
Prompts, installed hooks, permission rules, and the Bash guard share this
representation. The guard compares parsed arguments and rejects active shell
expansion, substitution, chaining, pipes, and redirection. Quoted literal dollar
signs and other special characters remain usable values.

Existing Hippo settings entries are refreshed without removing unrelated hooks
or permissions. Launcher paths containing a literal `*` or line break are
explicitly rejected when generating Claude permission rules; they cannot be
represented safely by the rule format used here.

## Verification

Final full-suite command: `venv/bin/python -m pytest -q`.
Result: **400 passed, 1 skipped**. `git diff --check` passed, and all 24 local
links in the contract, verification record, README, and updated backlog docs
resolved successfully.

Regression coverage is recorded in:

- `tests/test_project_safety.py`: identity mismatches, traversal, managed
  symlinks, explicit reuse, missing-repo unlink, init, launcher, and status.
- `tests/test_git.py`: valid absence versus failed Git reads, worktrees,
  unusual filenames, filters, links, and hash output validation.
- `tests/test_phase1_integration.py`: unchanged notes/state/checkpoints on
  inspection failure, scheduled failure reporting, snapshot failures, and
  destination checks before sync agents run.
- `tests/test_commands.py`, `tests/test_guard.py`, and
  `tests/test_claude_settings.py`: argument parsing, settings compatibility,
  and generated prompt commands executed through a real POSIX shell using
  a fake launcher with spaces, quotes, and dollar signs in its path.

Tests use temporary homes and repositories, real local Git and shell processes,
and fake Claude, launchd, and notification commands. They do not exercise live
Claude permission matching or model-generated output.

The raw non-UTF-8 filename filesystem test is skipped when the environment
rejects creating such a name. This macOS environment returns `EPERM` for that
case while allowing a normal filename in the same directory. Raw filename-byte
decoding has a separate deterministic test; actual Unicode, tab, newline, and
quoted filenames are exercised against real Git and the filesystem.

## Remaining phase boundaries

These checks prevent invalid local identities and destinations from being used;
they do not claim protection against hostile concurrent filesystem replacement.
Note attribution and overlapping writers remain Phase 2. Crash-safe publication,
reinit recovery, source-snapshot key-file validation, merge/history policies, and
backlog progress remain Phase 3. Broader prompt budgets and performance work
remain Phase 4. Pending-note retrieval behavior is unchanged.
