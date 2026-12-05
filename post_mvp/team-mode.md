# Team mode

**Direction (2026-12-01):** future multi-user use is expected to be cloud-based.
Storage, synchronization, hosting, and access control are post-MVP decisions.
Overlapping sessions by one local user remain part of the
[MVP contract](../docs/mvp-contract.md). No cloud infrastructure or new
pending-note retrieval work is required for the local MVP.

**Earlier proposal from the original spec:** the memory dir becomes its own git
repo (or moves into the project repo), `.hippo` gets committed, Hippo's hooks move into each
repo's committed `.claude/settings.json` so teammates get them without
installing, consolidation runs in CI on merges to main and opens a PR for
human review. Patches stay one file per session to avoid merge conflicts.
This records the original proposal; it is not a selected cloud architecture.

**Related:** split machine-specific files (config.json, bin/, lib/, logs/,
state/, backups/) from shared memory data (projects/), e.g. XDG-style
locations, so only memory is shared.

**Already prepared in the MVP:** `author` in patch notes; per-repo hooks;
plain files throughout.
