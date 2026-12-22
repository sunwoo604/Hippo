<p align="center">
  <img src="docs/assets/hippo_memory_banner.png" alt="Hippo: a cartoon hippo with glasses and a visible brain" width="100%">
</p>

# Hippo

Persistent, structured project memory for coding agents. Hippo keeps feature
docs, decisions and session patch notes for each linked repo under
`~/agent-memory/`, and a daily job folds new notes and commits into the docs.

## Installation

Requires Python 3.12+, Git, and a working, signed-in **Claude Code CLI or
Codex CLI** for initialization and consolidation. Daily scheduling is macOS-only;
other platforms can run `hippo sync --all` manually.

### Marketplace plugins (recommended)

Claude Code:

```bash
claude plugin marketplace add sunwoo604/Hippo
claude plugin install hippo@hippo
```

Codex:

```bash
codex plugin marketplace add sunwoo604/Hippo
codex plugin add hippo@hippo
```

Start a new session and ask the agent to **set up Hippo**. The plugin bundles
the engine and skill, so no pip install is needed. Setup defaults to the
marketplace host on first installation. Reinstalling or adding the other plugin
preserves the saved consolidation agent and adds the new session integration.
Both agents share the same project memory and one daily job.

If the selected CLI is missing, broken, or logged out, setup prints instructions
before registering a job. For Codex, install/update with
`npm install -g @openai/codex@latest`, verify `codex --version`, then run
`codex login`. For Claude, follow [the install guide](https://code.claude.com/docs/en/setup)
and run `claude auth login`. Then ask the plugin to run setup again.

### Standalone CLI via pipx (alternative, not preferred)

Use this when you do not want a marketplace plugin:

```bash
pipx install git+https://github.com/sunwoo604/Hippo
hippo install
```

Install [pipx](https://pipx.pypa.io/stable/installation/) first if necessary.
`pip install git+https://github.com/sunwoo604/Hippo` inside a virtual environment
also works. Setup detects runnable CLIs: one is selected automatically; if both
work, it asks which to use. In a noninteractive setup, specify `--agent claude`
or `--agent codex`. If neither works, it shows installation instructions.
Existing installations preserve their saved choice; older installs retain Claude.

Run `hippo link` in each project. Hooks are registered in
`.claude/settings.local.json` and/or `.codex/hooks.json` for enabled integrations.
**Codex users must review and trust the hooks** in `/hooks` or desktop hook review,
including after changes. Codex may request scoped filesystem approval when a
patch note writes to `~/agent-memory/` outside the current workspace.

## How it works

1. **`hippo link`** in a repo: one agent maps the system (its parts, how they
   talk, the main journeys) and lists the features; then a fresh agent documents
   each feature: its journey, its technical flows step by step, and its internals.
2. **Claude Code and Codex sessions** in that repo load project memory. Hippo's hooks remind
   the agent to record meaningful completed work and why it changed.
3. **Every night** (or on `hippo sync`) the patch notes, and any commits made
   without a session, are folded into the feature docs: the prose, the
   technical flows, and `system.md` when parts of the system or the connections
   between them change. Flow steps that point at code that moved are found by
   Hippo itself and fixed by the same run.

Everything lives in `~/agent-memory/`; nothing is added to your repo except a
gitignored `.hippo` file and Hippo's hooks in the gitignored
`.claude/settings.local.json` and/or `.codex/hooks.json`.

The MVP serves one person on one machine. Notes capture completed tasks; feature
docs are refreshed by sync. The [MVP contract](docs/mvp-contract.md) defines the
target behavior, scope boundaries, and remaining acceptance checks. Broader
features remain in the [post-MVP backlog](post_mvp/README.md).

## Commands

### `hippo install`
One-time machine setup: the `hippo` command, `~/agent-memory/`, and the daily
sync job (macOS). Safe to run again; it only fixes what's missing or out of date.

| Option | Does |
| --- | --- |
| `--agent claude\|codex` | Choose and save the agent for init and sync; normally detected during setup |
| `--sync-at HH:MM` | Time of the daily sync (default `03:00`) |
| `--sync-model MODEL` | Model for the selected agent (Claude: `sonnet`; Codex: its default) |
| `--no-schedule` / `--schedule` | Remove the daily job / turn it back on |
| `--no-auto-link` / `--auto-link` | Stop / resume offering to link unlinked repos (plugin only) |

Use it when:
- setting up Hippo on a new machine
- after updating Hippo, to refresh hooks in every linked repo
- changing the sync time or model: `hippo install --sync-at 02:30`
- you'd rather sync by hand: `hippo install --no-schedule`
- `hippo status` says the daily job is `NOT loaded`

### `hippo link`
Connects the current repo: creates its memory, adds Hippo's hooks for this repo
only, and runs the init agents to write the first memory (a few minutes for a
small repo, longer for a big one):

1. **Mapping:** one agent works out the parts of the system (frontend, APIs,
   workers, jobs...), the gates between them, and the main journeys, writes
   `system.md`, and registers every feature as a *journey* (end to end) or a
   *component* (one part of a bigger pipeline).
2. **Features:** a fresh agent per feature (small features share one) writes its
   technical flows in Hippo's fixed format (`flows.md`), its journey
   (`overview.md`) and its internals (`technical.md`).
3. **Checks:** references between features are checked; one agent fixes what's
   wrong, and anything left becomes a review item.

A repo with no code yet is linked without this step: features come from your
sessions' patch notes.

| Option | Does |
| --- | --- |
| `--read PATH` | A doc the agents must read first, e.g. `docs/architecture.md` (repeatable). It's pasted into every agent's prompt and remembered for `--reinit`. Without it, the repo's README and architecture docs are used |
| `--no-init` | Link without writing feature docs yet |
| `--reinit` | Already linked: regenerate the feature docs (old ones are backed up; decisions are kept). Add `--read` to change the start-here docs |
| `--reuse UUID` | Reconnect to existing memory, e.g. after re-cloning the repo |
| `--new` | Start fresh even if memory for this repo's remote already exists |
| `--later` | Don't link; auto-link asks again in 7 days |
| `--decline` | Don't link, and auto-link never asks about this repo again |

Use it when:
- you start using Hippo in a repo
- you re-cloned a repo or moved it: Hippo finds the old memory by its remote and offers to reuse it
- the feature docs drifted badly or the code was restructured: `hippo link --reinit`
- the repo has an architecture or intro doc the agents should trust first:
  `hippo link --read docs/architecture.md`

**Auto-link** (plugin only): when you start either agent with the plugin in a git repo that isn't
linked, the agent does what you asked, then asks once whether to link it and
suggests start-here docs. Say yes and it gives you the `hippo link` command to
run yourself; "not now" (`--later`) asks again in 7 days; "never" (`--decline`)
stops asking in that repo, as does `hippo unlink`. Answers are kept in
`~/agent-memory/auto-link.json`; `hippo link` clears them.
`hippo install --no-auto-link` turns it off everywhere.

### `hippo open`
Shows what Hippo knows about the current repo.

| Option | Does |
| --- | --- |
| *(none)* | Summary: features, unsynced notes, review items |
| `-f NAME` | One feature: its kind, key files, flows, overview and technical notes (add `--decisions` for its decisions) |
| `--system` | How the parts of the repo fit together: parts, gates, journeys (`system.md`) |
| `--review` | Items that need your judgment (see `hippo review done`) |
| `--path` | Print only the memory folder's path |
| `--finder` | Also open the memory folder in Finder |

Use it when:
- you want to see what the agent will "remember" in its next session
- checking why a decision was made: `hippo open -f auth --decisions`
- the nightly sync flagged something: `hippo open --review`

### `hippo sync`
Folds patch notes and commits made without a session into the feature docs
now, instead of waiting for the night. Changes are checked afterwards and
ordinary failures restore the current batch for retry. Completed earlier batches
stay completed. If a process is interrupted, Hippo reports the unfinished batch
instead of blindly replaying it.

| Option | Does |
| --- | --- |
| `--all` | Every linked repo, from any folder |
| `--recover` | Restore this repo's interrupted sync or reinit batch; does not run an agent |

After recovery, run `hippo sync` or `hippo link --reinit` again. Recovery keeps
notes captured during the failed run. It refuses to overwrite batch inputs that
were changed after interruption and retains the backup for inspection.

Git catch-up processes a bounded backlog over successive runs, including merge
changes. Successfully accounted-for code closes its missing-note marker without
asking you to reconstruct the conversation. Unprocessed changes remain pending;
only unresolved memory questions need review. See the
[Phase 3 verification record](docs/phase3-verification.md) for recovery limits.

Use it when:
- you want the docs current right now, e.g. before a big task in a fresh session
- a nightly run failed (you got a notification) and you want to see why
- before `hippo unlink`, so unsynced notes end up in the docs

### `hippo status`
Every linked repo at a glance, from any folder: last sync, unsynced patch
notes, open review items, commits since the last sync, plus whether the daily
job is loaded, how its last run went, and which agent is selected and whether it is logged in.
Read-only.

Use it when:
- checking the nightly sync is doing its job
- something seems off: problems are listed with the command that fixes them
  (e.g. a repo that was moved or deleted)
- you forgot which repos are linked

### `hippo unlink [repo]`
Disconnects a repo: removes `.hippo` and Hippo's hooks (your own settings are
kept), drops it from the nightly sync, and moves its memory to
`~/agent-memory/archived-projects/`. Nothing is deleted. Asks first (Enter means no).

| Option | Does |
| --- | --- |
| `repo` | A repo name or uuid as `hippo status` shows it; works from any folder. Default: the current repo |
| `-y`, `--yes` | Don't ask (needed outside a terminal) |

Use it when:
- you stop working on a project
- a repo was deleted or moved and `hippo status` flags it: `hippo unlink <name>`
- you linked a repo by mistake

Linking the same repo again starts fresh (restoring the archive is planned).

### `hippo review done ID...`
Dismisses items from `hippo open --review` (e.g. `hippo review done r-001 r-003`).
Dismissed items don't come back. The others also close on their own at a later
sync once they're no longer true: code no feature covered is now listed by a
feature (e.g. after a session worked on it), a missing key file is back, or a
flow step that pointed at moved code (or at a flow that doesn't exist) is fixed.

Use it when an item is noise, or you've dealt with it.

## Commands Hippo's agents use

You don't run these; they're how agents write memory, so every change goes
through a command that validates it (agents can't edit Hippo's files directly).

| Command | Used by | Does |
| --- | --- | --- |
| `hippo patch new` | session agent | Saves the session's patch note (body on stdin) |
| `hippo feature set` | init and sync agents | Creates or updates a feature's `feature.json` |
| `hippo flow set` | init and sync agents | Saves a feature's technical flows from a JSON draft, after checking every field, and writes `flows.md` |
| `hippo decision add` / `supersede` | sync agent | Records a decision you agreed to in a session, or marks an old one replaced |
| `hippo review add` | sync agent | Flags something that needs your judgment |

A coding session can save several notes, one for each meaningful completed task.
Its generated note command carries the session identity and uses repeatable
`--file` arguments to name the files being documented. A note only certifies
those file versions; naming a feature or commit alone does not cover every
change in the repository. Notes without file scope still save, with a warning
that they do not automatically mark changes as covered.

If a task finishes after a later confirmation with no additional edit, the
agent should save the note then. The hook avoids repeating reminders about
unchanged work; it cannot independently judge task completion. See the
[Phase 2 verification record](docs/phase2-verification.md) for compatibility and
overlapping-session behavior.

## Daily sync

`hippo install` registers a launchd job (`~/Library/LaunchAgents/com.hippo.sync.plist`)
that runs `hippo sync --all` every day at 03:00. If the Mac was asleep, it runs
on wake; if it was shut down, it runs at the next login. A failed run shows a
macOS notification; details are in `~/agent-memory/logs/`.

```bash
hippo install --sync-at 02:30        # change the time
hippo install --sync-model haiku     # cheaper model for sync's agents
hippo install --no-schedule          # remove the job (--schedule turns it back on)
```

## Settings: `~/agent-memory/config.json`

| Key | Default | Meaning |
| --- | --- | --- |
| `agent` | detected at setup | Saved agent for init and sync. Change with `hippo install --agent claude` or `--agent codex`. |
| `sync_models` | `{}` | Remembers each agent's sync model when switching. |
| `sync_model` | Claude: `sonnet`; Codex: `null` | Model for sync's agents. The `HIPPO_MODEL` environment variable overrides it. |
| `max_turns` | `50` | Claude turn limit for each sync agent run. A run that hits it fails safely: the docs are restored and the work is retried next time. |
| `max_tool_calls` | `200` | Codex worker tool-call budget per run; exceeding it fails safely for retry. |
| `sync_at` | `03:00` | Time of the daily sync. |
| `schedule` | `true` | `false` after `hippo install --no-schedule`. |

Codex workers use a private tool interface for approved reads, prose writes,
and validated Hippo commands. Native shell tools and hooks are disabled for
background workers; interactive session hooks still work normally. Codex runs
have a 30-minute timeout and tool-call budget. Claude's `max_turns` does not
apply to Codex; unavailable turn counts and dollar costs are logged as `null`.

## Tuning the turn limit and cost

Every agent run (init, the notes pass, the commits pass) adds one line to
`~/agent-memory/logs/agent-runs.jsonl`:

```json
{"at": "2026-11-22T03:00:41", "kind": "notes", "project": "my-app", "uuid": "...",
 "model": "sonnet", "turns": 14, "max_turns": 50, "cost_usd": 0.21,
 "outcome": "ok", "notes": 2}
```

- `kind`: `init`, `notes` (patch notes folded in) or `catch-up` (commits without notes)
- `outcome`: `ok`, `failed`, or `hit_turn_limit`
- `notes` / `commits`: how much work the run had
- `cost_usd`: the API-equivalent cost Claude Code reports (on a Pro/Max plan this counts toward usage limits instead)

To see the turns used per kind of run:

```bash
python3 -c "
import json, collections, statistics
runs = collections.defaultdict(list)
for line in open('$HOME/agent-memory/logs/agent-runs.jsonl'):
    r = json.loads(line); runs[r['kind']].append(r)
for kind, rs in runs.items():
    t = [r['turns'] or 0 for r in rs]
    print(f\"{kind:9} runs {len(rs):3}  turns median {statistics.median(t):4} max {max(t):3}  \"
          f\"hit limit {sum(r['outcome'] == 'hit_turn_limit' for r in rs)}  \"
          f\"cost \${sum(r['cost_usd'] or 0 for r in rs):.2f}\")
"
```

How to tune:
- **Runs hitting the limit** (`hit_turn_limit`) with a big batch (many notes or
  commits): raise `max_turns`, e.g. to 80.
- **Normal runs far below the limit** (typical: 9–20 turns): you can lower it
  to catch runaway runs sooner, but keep it well above the largest normal run.
- **Cost too high**: try `hippo install --sync-model haiku` and compare the
  docs it writes over a few days.

## License

Copyright 2026 Sunwoo Kim. Licensed under the [Apache License 2.0](LICENSE).
