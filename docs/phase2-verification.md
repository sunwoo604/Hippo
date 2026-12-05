# Phase 2: note capture, attribution, and overlapping writes

Phase 2 implements the capture portion of the [MVP contract](mvp-contract.md).
One session can save several notes. A note's existence no longer acknowledges
every change in the repository or every active session.

## Note identity and file scope

`hippo patch new` accepts repeatable `--file PATH` arguments and optional
`--session ID` / `--session-run ID` flags. Generated commands carry both session
flags. The generation prevents a delayed command from a cleared session from
acknowledging a new generation's work. Manual notes can omit session identity;
they never acknowledge an active session by inference.

Each new note contains a stable UUID and versioned JSON capture evidence in its
Markdown frontmatter. The evidence records explicitly declared current file
versions, scoped versions from named commits, attribution, uncertainty, and a
monotonic publication sequence. It is published together with the prose in one
complete file. Unicode, commas, quotes, tabs, and newlines in filenames are JSON
escaped, retaining the Phase 1 path behavior.

`--file` is a claim that the note documents the file versions captured by that
command, including its declared commit changes. It is not proof of authorship
or semantic completeness. The prompt lists candidate paths separately and asks
the agent to select the task's scope; it never automatically claims all dirty
files. Preexisting dirty content and paths also pending in another active
session are conservatively marked uncertain. The note still saves, but those
paths do not automatically suppress reminders or Git catch-up.

Git catch-up checks scoped path/version evidence. A commit reference alone no
longer skips a whole commit, and a partially covered commit supplies only its
uncovered meaningful files in the catch-up diff/stat. Feature key-file mappings
remain hints, not exhaustive edit-ownership maps.

## Session behavior

Session state stores the starting commit, preexisting dirty-file versions, a
capture generation, and which content has already prompted a reminder. It does
not treat a reminder or an arbitrary new patch file as evidence of recording.

Acknowledgement requires the latest eligible file version from a note belonging
to the same session generation. A later edit, deletion, or revert remains
observable, including returning to the original clean HEAD or an earlier noted
version. Evidence is read from both pending and archived notes. Monotonic note
sequences keep multiple same-second notes ordered through consolidation and
avoid relying on modification time or lexical filename suffixes.

Unchanged pending work is not repeatedly prompted. Partial notes acknowledge
only their scoped versions; the unchanged remainder stays pending. Completion
instructions tell the agent to save a note when work becomes clearly complete
or the user confirms it, even without another code edit. Completion judgment
and fidelity to user-agreed decisions still depend on the agent.

Clear and SessionEnd write generation-specific markers for unmatched work.
Phase 2 records that evidence accurately; the complete resolution/retention
lifecycle of these markers remains Phase 3.

## Local writes

Short per-project POSIX file locks serialize note creation, session updates,
archival boundaries, state cleanup, and unlink interactions. They are released
before model calls; operating-system descriptor cleanup releases a lock after
process death. Contention has a bounded wait and a clear retryable error.

Note publication exposes a complete file atomically without replacing an
existing name. Name allocation checks pending and archived notes. Both the prose
and its capture evidence survive successful overlapping writes. A shared
read-modify-write coverage index is no longer part of note publication.

## Compatibility

- Existing notes remain readable and can still be consolidated. Legacy notes
  without capture metadata have unknown attribution and no inferred file scope.
- `noted-files.json` is left on disk, but its old repository-wide coverage is no
  longer trusted to suppress catch-up. Previously covered history can therefore
  be reconsidered conservatively if it is still in the pending Git range.
- Existing commands without `--file` still save a note, with a warning that no
  automatic file coverage was recorded.
- Legacy session fingerprints are upgraded under the project lock. Their
  unknown baseline cannot certify new coverage; a conservative reminder may
  recur after upgrade.
- Machine capture metadata is excluded from inlined consolidation prompts;
  feature references, commit references, prose, and decision sources remain.

## Verification

Final full-suite command: `venv/bin/python -m pytest -q`.
Result: **497 passed, 1 skipped**. The skip is the same raw non-UTF-8 filename
creation restriction recorded in Phase 1; actual Unicode and unusual supported
filenames are tested. `git diff --check` passed, and all 28 local links in the
updated README, contract, verification records, and backlog docs resolved.

The tests exercise real temporary Git repositories, POSIX shell execution,
multiple CLI processes, publication failures, lock contention/crash release,
and fake Claude/launchd/notification commands. They never mutate the user's
actual memory or call live Claude.

| Evidence | Behavior checked |
| --- | --- |
| `tests/test_capture.py` | Scope, commit versions, odd filenames, stale generations, uncertainty, publication failure, archive collisions, concurrent writers, sequence order, malformed evidence. |
| `tests/test_capture_writes.py` | Exclusive complete-file publication, cross-process locks, crash release, retries, and managed symlink checks. |
| `tests/test_session_capture.py` and `tests/test_hooks.py` | Same-session notes, foreign/legacy notes, archive recognition, deferred and later-completed work, partial coverage, clear/resume, reversals, deletions, and lock errors. |
| `tests/test_safety.py` | Partial commits remain eligible, exact scoped coverage survives archival, and mixed-commit prompts omit covered files. |
| `tests/test_commands.py` | Session/generation arguments and literal file placeholders survive real-shell rendering. |

Real Claude completion behavior remains Phase 5. Capture metadata cannot prove
that prose explains every declared change. Broader crash-safe consolidation,
reinit recovery, marker resolution, Git checkpoint/history policies, and prompt
budgets remain in Phases 3–4. Pending-note retrieval is unchanged.
