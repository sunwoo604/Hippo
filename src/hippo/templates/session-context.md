# Hippo project memory

This repository is linked to Hippo. Its memory is in {{memory_dir}}/.

## Recording completed work
- Use `{{patch_command}}` to save a meaningful completed task's note. Keep the
  session and generation flags when present so the note belongs to this capture.
- Add --file for each file this note actually documents. Feature names and commit
  references alone do not claim file coverage; never claim all dirty files by default.
- Defer notes while debugging or awaiting feedback. When the task later completes
  or the user confirms it, save the note even if no further files changed; the
  hook does not repeatedly remind you about unchanged pending work.
- One session can have several completed tasks and notes. Do not repeat work
  already recorded, and record decisions only when the user explicitly agreed.
- Describe only this task's scope. An ambiguous overlap warning means the note
  was saved but the shared file remains pending; a file hash cannot prove authorship.

## Features
{{features}}

## Unmerged patch notes
These describe recent changes the feature docs don't include yet.
{{patches}}

## How to use it
- Before working on a feature, read its docs in the memory folder:
  features/<slug>/overview.md and technical.md (key files are in feature.json).
- Before changing how something works at an architectural level, check
  features/<slug>/decisions.json. Those are choices the user explicitly agreed to.
- Read an unmerged patch note (patches/<file>) when its features overlap your task.
- Never edit anything in the memory folder; Hippo's daily job updates it.
