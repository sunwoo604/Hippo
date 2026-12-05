# Post-MVP backlog

Ideas and decisions deliberately postponed while building the MVP, so they
aren't lost. One file per item: what it is, why it waited, and notes from the
discussion that produced it.

The [MVP contract](../docs/mvp-contract.md) defines the current scope and acceptance
checklist. Its requirements are implementation targets, not a claim that the
reviewed defects have been fixed. Historical reasons for deferral below remain
context; the following distinctions govern current prioritization.

| Area | Required for MVP | Remains deferred |
| --- | --- | --- |
| Security | Correct project destinations and command handling; preserve existing restrictions | Broader prompt-injection defenses and secret scanning |
| Validation and recovery | Structural/source checks, rollback on ordinary failures, explicit recovery of interrupted batches | Fuller semantic output validation, automatic agent retry, fully staged publication and automatic crash replay |
| Scale | Enforce input limits without silently discarding work | Large-monorepo exploration and deeper storage/snapshot optimization |
| Sessions and sharing | Accurate attribution for overlapping local sessions | Cloud-based multi-user design, hosting, and shared access |
| Verification | Core acceptance checks and real MVP journeys | Longer-term capacity observations |

Pending-note retrieval before consolidation has no new MVP work or release gate;
the existing behavior stays in place. The testing backlog includes MVP release
checks despite its historical location in this folder.

| Item | Area |
| --- | --- |
| [Prompt additions](prompt-additions.md) | Customisation |
| [`--revises` / `--amend` for patch notes](revises-flag.md) | Patch notes |
| [Feature renames and splits](feature-renames-and-splits.md) | Feature docs |
| [MCP layer](mcp-layer.md) | Integrations |
| [Large repos and monorepos](large-repos-and-monorepos.md) | Init agent |
| [Agent output validation and retry](agent-output-validation.md) | Agents |
| [Prompt-injection hardening](prompt-injection-hardening.md) | Security |
| [Post-run secret scan](post-run-secret-scan.md) | Security |
| [Team mode](team-mode.md) | Sharing |
| [`hippo uninstall`](uninstall-command.md) | CLI |
| [Restore archived memory when relinking](relink-restore.md) | CLI |
| [Daily sync on Linux](linux-scheduler.md) | Scheduler |
| [Testing backlog](testing-backlog.md) | Verification |
