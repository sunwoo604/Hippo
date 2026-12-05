# Phase 3: recoverable sync and current project memory

Phase 3 implements the recovery and Git progress requirements in the
[MVP contract](mvp-contract.md). The primary journey is that completed work
becomes useful feature documentation for the next coding session. Git catch-up
can account for code without requiring the user to reconstruct past reasoning.

## Consolidation and explicit recovery

Sync continues to edit live feature files and reuse its existing feature backups;
there is no second published memory tree or general transaction framework.
Before mutation, a small `incomplete-sync.json` record identifies the backup,
exact input notes, prior index, and progress fields. Archive collisions are
checked before invoking the agent.

Ordinary agent, validation, and I/O failures restore the current batch. Recovery
checks both pending and archived note locations, so a failure halfway through
archival returns the entire batch to pending. Inputs changed after interruption
are not overwritten. Earlier completed batches and newly captured notes survive.

Agent review additions are deferred until success. Automatic review changes are
tracked individually; rollback undoes only unchanged items written by that run,
preserving concurrent user dismissals. Corrupt review files and recovery records
fail visibly rather than being treated as empty state.

A hard process interruption leaves the record and backup. Normal sync and reinit
refuse blind replay. `hippo status` identifies the interrupted operation, and
`hippo sync --recover` restores it without calling Claude. The user then explicitly
retries sync or reinit. The agent's owned process group is registered before work
is sent; recovery refuses to restore files while that group is still present.
Exceptional agent exits stop the process group and wait before rollback, and
snapshot cleanup preserves sources belonging to unfinished operations.

This is explicit recovery, not automatic crash replay or atomic publication to
readers. Intermediate live edits remain observable while the agent runs. Filesystem
damage or changed recovery inputs may require inspection of the retained backup.

## Git progress

Catch-up processes the oldest pending first-parent branch transitions in batches
of 30, up to 90 transitions per invocation. Each successful batch advances its own
checkpoint. Work beyond the limit remains for later runs; a failed later batch
does not erase earlier progress. Merge commits are compared with their first
parent so merge resolutions and incoming changes remain observable.

An unreachable checkpoint triggers bounded replay of the available branch
history. Note consolidation timestamps and author dates are not evidence that
Git work was accounted for. Each batch reads a snapshot at its own checkpoint,
so later, unprocessed changes do not influence that batch's generated docs.

A historical note is not blanket coverage for future returns to an old file
version. Exact commit evidence applies to its recorded commit; inferred content
coverage uses the latest note claim and records when that path's claim has been
observed by Git catch-up. Unrelated commits and idle runs do not consume another
file's claim. Legacy memory without that progress may be rechecked conservatively
once during migration.

## Missing-note markers

Markers represent detected file/version evidence, not proof that a task was
complete or that a decision is missing. Exact scoped notes, successfully processed
Git versions, explicit user dismissal, or a concrete existing review item can
account for that evidence. Uncommitted or unprocessed versions remain pending.
Partially resolved markers retain only the remaining paths in their review item.

Resolved markers move to `archive/unnoted/` with their source evidence. This is
internal provenance, not another user approval or an obligation to explain why.
Catch-up writes current behavior naturally; the prompt no longer requires a
"changed without session notes" label on each updated sentence.
Legacy markers without exact versions remain reviewable and dismissible. Previously
dismissed broad folder findings cannot silently dismiss newly detected session work.
Cleanup preserves the last observed pending versions from stale sessions whose
SessionEnd hook did not run, without assigning later working-tree changes to them.

## Source snapshot and reinitialization

Catch-up supplies an internal source context to its helper commands. Feature
key-file existence and glob checks use that exact snapshot, while project identity
and memory destinations remain bound to the linked repository. Missing or mismatched
snapshot context fails explicitly. Ordinary commands use the working checkout.

Reinit shares sync's long-operation lock and takes a unique backup before clearing
generated documents. Handled failures restore previous docs, index, and recorded
decisions. Abrupt exits use the same explicit recovery path. If regenerated feature
names differ, existing decisions retain their locations and review guidance points
to the prior feature docs. Repeating reinit does not duplicate that guidance.
Automatic feature/decision remapping remains deferred.

## Verification

Automated checks use temporary repositories and HOME directories, fake Claude,
launchd and notification commands, and isolated child processes. No live user
memory is modified and no real Claude calls are made.

| Evidence | Behavior checked |
| --- | --- |
| `tests/test_recovery.py` | Partial archival, failed metadata writes, interruptions, explicit recovery, new notes, earlier batches, concurrent review actions, stale sessions, live-agent guard and source lifetime. |
| `tests/test_recovery_review.py` | Corrupt recovery records rejected before mutation; corrupt review bytes preserved. |
| `tests/test_agent_shutdown.py` | Failed registration, exceptions, interrupts and timeout stop the owned agent/tool processes before restoration. |
| `tests/test_safety_progress.py` | Backlogs over 90 commits, checkpoint snapshots, partial success, rewritten/backdated history, merge changes, exact marker resolution, partial/legacy gaps, dismissal and interrupted marker archival. |
| `tests/test_source_context.py` | Snapshot-only paths accepted, checkout-only paths rejected during catch-up, source binding and ordinary command behavior. |
| `tests/test_reinit.py` | Failed regeneration, hard process exit and recovery, decision preservation, changed feature splits, repeated runs and shared lock exclusion. |
| `tests/test_phase3_cuj.py` | Recorded-task and Git-recovery routes both expose updated feature docs to a fresh session, without an extra review step for recovered code. |

Full integration command: `venv/bin/python -m pytest -q`.
Result: **595 passed, 1 skipped**. The skip is the existing environment restriction
on creating a raw non-UTF-8 filename; supported Unicode and unusual filenames are
tested. The final history-replay adjustment is also verified separately against
the complete affected safety/Git suites:
`venv/bin/python -m pytest tests/test_safety.py tests/test_safety_progress.py tests/test_git.py -q`
— **97 passed, 1 skipped**. This run includes the final history-reset and uncertain
note supersession regressions.

`git diff --check` passed and all 32 local documentation links resolved.
Live Claude completion judgment and
documentation quality remain Phase 5. Structural checks cannot prove that every
generated sentence is correct. Prompt budgets and deeper performance optimization
remain Phase 4.
