# Hippo MVP contract

Updated December 3, 2026.

Hippo preserves meaningful completed work and its reasoning as project memory.
The primary journey is: work in a coding session, save a patch note, consolidate
it into feature docs, and use those docs in later sessions.

This contract was established in Phase 0 and defines targets for phases 1–5.
Implementation and local checks are recorded in the
[Phase 1 verification record](phase1-verification.md) and
[Phase 2 verification record](phase2-verification.md), and
[Phase 3 verification record](phase3-verification.md); unchecked items remain
future work. The original [handoff spec](../Planning.md) remains historical
context; this contract governs the scope decisions covered here.

## Scope and freshness

The MVP serves one person on one machine using Claude Code and local Git repos.
Memory remains in local Markdown and JSON files. Manual sync and the existing
macOS daily job are in scope. Overlapping sessions by the same person are local
MVP use, even though multi-user sharing is deferred.

While a task is ongoing, the agent can use its available session history.
Hippo does not require a persistent note after every reply or intermediate edit.
Feature docs may lag until the next successful sync; manual sync is available
when the user needs them updated sooner.

Pending-note retrieval before consolidation has no new MVP work or release
gate; its existing behavior stays. Later-session acceptance checks use
consolidated memory. Future multi-user use is expected to be cloud-based;
storage, synchronization, and access are separate post-MVP decisions.

## Note capture and ownership

A meaningful task gets a coherent note once its work is clearly complete or the
user confirms completion. Confirmation is not required for every change. A
session can contain several completed tasks and therefore several notes.
Debugging attempts, work awaiting feedback, and unchanged follow-up replies do
not each need a note. Committing already documented work alone does not call for
another note.

A note captures what changed, why, decisions the user explicitly agreed to,
and important unresolved follow-ups. The agent must not turn an inferred
preference into an agreed decision. If there was no meaningful change, no note
is needed.

| Writer | Responsibility |
| --- | --- |
| Coding session | Save validated patch notes; leave feature docs and recorded decisions to Hippo's jobs. |
| Init agent | Describe features from the repo; do not manufacture user decisions. |
| Notes consolidation | Fold notes into current feature docs and record decisions supported by those notes. |
| Git catch-up | Recover code-derived facts for unexplained changes and flag gaps; missing rationale remains unknown. |
| User | Inspect memory and resolve or dismiss review items. |

Detected unnoted work remains pending or visible for review until accounted for.
Successful Git catch-up can close a code gap without a new user action. Its source
can be retained in the existing logs or archived marker; missing rationale does
not create a permanent review obligation. The primary measure is useful, current
memory for the next session, not reconstruction of every previous decision.
Git cannot recover missing user reasoning. Capture is not guaranteed if a process
exits before any hook or note persists evidence; automatic transcript replay is
outside scope.

## State meanings

These definitions do not prescribe new commands or a storage schema.

| State | Meaning |
| --- | --- |
| Recorded | A patch note passed input validation and was successfully saved. |
| Covered by a note | The particular changes marked as covered are supported by that note. Other dirty files, commits, or sessions are not covered merely because a note exists. |
| Consolidated | The note's updates passed the implemented structural and provenance checks, were successfully published to memory, and the processed note was archived. |
| Pending | A saved note, detected gap, or Git range still needs processing, recovery, or review. |
| Failed | An operation did not complete successfully; its incomplete work remains available for retry or explicit recovery. |

Consolidation checks structure and source attribution. It does not prove the
semantic correctness of every generated sentence; fuller output validation and
automatic retry remain [post-MVP](../post_mvp/agent-output-validation.md).

## Reliability requirements

1. **Operate on the intended project.** Validate identity and destinations before
   memory mutations. Init and sync agents leave repo code unchanged and retain
   existing read and command restrictions.
2. **Attribute coverage accurately.** A note covers only its documented changes.
   One session's note cannot acknowledge unrelated work from another session.
   Concurrent operations must preserve both writes or clearly reject an operation
   for retry; successful writes must not silently overwrite each other.
3. **Publish recoverable batches.** Acknowledge inputs only after validated updates
   are published. A failed batch keeps incomplete inputs retryable and prior
   memory preserved or recoverable, including decisions, review state, and
   metadata. Earlier successful batches may remain committed; report remaining
   work accurately. Ordinary failures restore the batch; process interruptions
   retain a small operation record and backup for explicit `hippo sync --recover`.
   Fully staged publication and automatic crash replay are deferred. Live readers
   can observe intermediate edits while an agent is running.
4. **Advance Git progress only through accounted-for work.** Keep note timing
   separate from Git checkpoints. Rewritten history, merge-only changes, and
   work beyond a batch limit must remain processable or explicitly unresolved.
   Caps must not silently discard work. Code with no known feature can remain a
   visible review item.
5. **Distinguish empty results from errors.** An empty repo, missing optional
   remote, or unchanged tree is valid. A failed Git read or snapshot export must
   not be interpreted as successful inspection. Validate feature paths against
   the source tree actually supplied to the agent.
6. **Keep paths and bounded inputs usable.** Handle Unicode filenames and quoted
   executable paths. Preserve mandatory instructions within context limits and
   retain unfinished work. Hook failures must not break coding sessions or
   falsely acknowledge recorded work.

## Compatibility

Keep existing commands, valid project identities, notes, and decisions usable.
Format changes must define how older records are read. Legacy notes without
session identity have unknown attribution; they do not belong to the active
session by default.

Reuse must still reconnect existing memory to a moved or re-cloned repo. Unlink
by project identity must still work when the original repo is gone. Reinit keeps
recorded decisions discoverable with a clear recovery path if feature boundaries
change. Automatic decision remapping, feature renaming, and restoration from an
unlink archive remain deferred.

## Acceptance checklist

Check items only after recording verification. Add regressions in the indicated
phase and exercise real-session journeys in Phase 5. Phase 0 completion does
not complete these checks.

- [ ] **A01 — Completed task.** Save one coherent note with change and reasoning;
  decision entries reflect explicit user agreement. Phase 2.
- [ ] **A02 — Ongoing work.** Avoid repetitive notes during debugging and unchanged
  replies; capture later completed tasks in the same session. Phase 2.
- [x] **A03 — Commit after recording.** Committing documented content alone causes
  no duplicate note or redundant catch-up. Phases 2–3.
- [x] **A04 — Partial coverage.** Edit auth and billing, save an auth-only note,
  commit both: billing remains eligible for catch-up or review. Phase 2.
- [x] **A05 — Overlapping sessions.** Neither session acknowledges unrelated work
  or loses a successful note or coverage update through concurrent writes. Phase 2.
- [x] **A06 — Missing note.** Keep detected gaps pending or visible for review;
  catch-up recovers code facts without inventing rationale. Phases 2–3.
- [x] **A07 — Consolidation.** Publish expected updates, archive processed notes,
  record progress, and retrieve the explanation in a later session. Phase 3.
- [x] **A08 — Failure and restart.** Inject agent, validation, I/O, and interruption
  failures around publication, archival, and checkpoints. Recover retryable inputs
  and usable memory without duplicate decisions. Phase 3.
- [x] **A09 — Git recovery.** History rewrites with pending notes, merge-only
  changes, and backlogs above 90 commits lose no unresolved work. Phase 3.
- [x] **A10 — Source snapshot.** When the default branch is ahead of the checkout,
  validate key files against the supplied snapshot. Phase 3.
- [x] **A11 — Identity and commands.** Reject invalid destinations before mutation;
  support quoted launchers and literal arguments; reject shell expansion. Phase 1.
- [x] **A12 — Git inputs.** Track Unicode/unusual filenames and valid empty states;
  distinguish Git and extraction failures from success. Phase 1.
- [ ] **A13 — Input limits.** Bound large diffs, notes, and indexes while retaining
  required instructions and unfinished work. Idle sync invokes no model. Phase 4.
- [x] **A14 — Existing memory.** Read legacy records with unknown attribution;
  preserve data through reuse, failed reinit, and unlink with a missing repo.
  Phases 1–3.
- [ ] **A15 — Real journeys.** Verify installation routes, task completion, local
  overlapping sessions, closure, manual/nightly sync, status/review, reinit/unlink,
  and a fresh session after consolidation using actual Claude. Phase 5.

A11 and A12 are verified by local automated checks; their evidence and limits
are in the [Phase 1 verification record](phase1-verification.md). A14 combines
Phase 1 reuse/missing-repo checks, Phase 2 legacy attribution, and Phase 3 reinit
recovery. Live Claude verification remains A15.

A04 and A05 have local regression coverage recorded in
[Phase 2](phase2-verification.md), including conservative handling of ambiguous
shared-file claims. Phase 2 also implements the note/session mechanics for
A01–A03 and A06, plus legacy attribution for A14. A01 and A02 remain unchecked
for real-agent completion judgment and decision fidelity. Phase 3 records local
verification for A03, A06–A10 and the remaining A14 recovery behavior, including
the work-to-sync-to-fresh-session plumbing. Model behavior is not proven by
stubbed CLI tests; the checked items do not complete the real journeys in A15.

## Phase boundaries and deferred work

| Phase | Deliverable |
| --- | --- |
| 0 | This behavior contract, acceptance checklist, README entry, and clarified backlog scope. No runtime changes. |
| 1 | Validated project destinations, dependable Git inputs, and correctly constructed commands. |
| 2 | Accurate note coverage, session attribution, and safe overlapping local operations. |
| 3 | Recoverable consolidation and reinit, with dependable Git progress tracking. |
| 4 | Bounded prompts and measured reductions in repeated work. |
| 5 | Regression verification and real user-journey checks, with results recorded. |

Keep refactoring proportional; no database migration, general storage framework,
or provider plugin architecture is required.

The [post-MVP backlog](../post_mvp/README.md) retains cloud/team design, MCP,
feature renames and splits, note amendment, archive restoration, Linux scheduling,
uninstall, prompt customization, broad prompt-injection defenses, secret
scanning, fuller semantic validation/retry, and large-monorepo optimization.
Basic path and command correctness, recoverable writes, and enforceable input
limits remain MVP requirements even where related enhancements are deferred.
