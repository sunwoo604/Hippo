---
name: hippo
description: Set up and use Hippo, persistent project memory for Claude Code and Codex. Use when the user asks to install or set up Hippo, give the agent memory of a project, link a repo to Hippo, see what Hippo knows about a project, or asks what Hippo is.
---

# Hippo

Hippo gives each linked project a memory: feature docs, decisions the user agreed
to, and patch notes from past sessions. Its hooks load that memory at the start of
every session in a linked repo and ask for a patch note when a task changed code.

## Setting it up

1. Identify the current host: Claude Code or Codex. Resolve `../../bin/hippo`
   relative to this SKILL.md file's directory, and use the absolute path to that
   bundled launcher for setup and updates, even if another hippo is on PATH.
2. Run `HIPPO_INSTALL_HOST=claude "<plugin-root>/bin/hippo" install` in Claude,
   or `HIPPO_INSTALL_HOST=codex "<plugin-root>/bin/hippo" install` in Codex.
   This supplies a first-install default without overwriting a saved choice.
   Never pass `--agent` unless the user explicitly chooses or switches agents.
3. Without the plugin, use `pipx install git+https://github.com/sunwoo604/Hippo`
   then `hippo install`. If both CLIs are available and setup requests a choice,
   ask the user and pass their selection with `--agent claude` or `--agent codex`.
4. Show the output's "── Next steps for you ──" block word for word. The user
   may need to install/repair the CLI or sign in from their own terminal.
   Codex hooks require review and trust; never bypass hook trust. When a note
   needs filesystem permission outside the workspace, use normal scoped approval.

## Linking a project

Never run `hippo link` yourself. It reads the codebase with the selected Hippo agent, takes
a few minutes, sets up Hippo's hooks for that repo, and ends with a review the
user should do. Give the user the command to run in their own terminal, inside
the project:

    hippo link

Add `--read <path>` for a doc that explains how the system fits together better
than the README (repeatable).

With the plugin, Hippo's auto-link note may ask you to offer linking in an
unlinked repo. Follow it: ask once, and record a "not now" or "never" answer
with `hippo link --later` or `hippo link --decline` (these only record the
answer; they're the only `hippo link` forms you may run).

## Looking at a project's memory

These are safe to run and show the user:
- `hippo open`: the project's features with keywords, unmerged notes, review items
- `hippo open --feature <name>`: one feature's summary, key files and docs
- `hippo open --feature <name> --decisions`: decisions the user agreed to

## While working in a linked repo

The memory arrives at session start. Don't edit files in the memory folder.
Save a patch note when a meaningful task is clearly complete or the user
confirms it, including confirmation without another file edit. Use the session
ID supplied in Hippo's context and explicit `--file` arguments for the files
the note documents. Several tasks in one session can produce several notes.
When Hippo's hook reminds you, follow its instructions; defer while work is
ongoing. Record a decision only if the user explicitly agreed to it in this
session.
