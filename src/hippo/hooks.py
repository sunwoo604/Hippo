"""Coding-host hooks: `hippo _hook EVENT [--host claude|codex]`.

The coding host runs these automatically (never the model, never the user). Each
reads the event JSON on stdin and, in repos without `.hippo` or inside Hippo's
own agents, exits silently.

  session-start  adds memory and saves the starting content plus capture generation
  stop           asks once per pending content version; reminders never imply coverage
  session-end    if the session leaves changes no patch note covers, write an
                 "unnoted session" marker for the nightly job

A hook must never break the user's session: any internal error is logged to
~/agent-memory/logs/hooks.log and the hook exits 0 with no output.
"""

import json
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path

from hippo import capture, commands, features, fsutil, git, paths, prompts, sessions
from hippo.errors import HippoError
from hippo.fsutil import atomic_write_text
from hippo.memory import Memory
from hippo.patches import known_slugs, owners
from hippo.project import Project, current
from hippo.sessions import load_state, new_state, save_state, session_filename, state_file

CONTEXT_LIMIT = 9500  # Claude Code caps hook context at 10,000 characters
EVENTS = ("session-start", "stop", "session-end", "auto-link")  # auto-link: the plugin's hook


# --- shared helpers -----------------------------------------------------------

def head(repo: Path) -> str | None:
    return git.head(repo)


def unmatched_content(p: Project, session_id: str, state: dict) -> dict[str, str]:
    """Only this capture generation's exact file evidence acknowledges its work."""
    content = sessions.pending_content(p, state)
    recorded = capture.session_content(p.dir, session_id, state["capture_id"])
    return {path: blob for path, blob in content.items() if blob not in recorded.get(path, set())}


def unnoted_commits(p: Project, state: dict, session_id: str | None = None,
                    pending: dict[str, str] | None = None) -> list[str]:
    """Suggest only commits touching pending paths, excluding this session's evidence."""
    pending = sessions.pending_content(p, state) if pending is None else pending
    if not pending or head(p.repo) is None:
        return []
    rng = f"{state['start_head']}..HEAD" if state.get("start_head") else "HEAD"
    hashes = git.lines(p.repo, "rev-list", "--reverse", rng)
    # Historical receipts suppress old commit suggestions, but never acknowledge
    # current pending content (unmatched_content uses only the latest receipt).
    recorded: dict[str, set[str]] = {}
    if session_id is not None:
        for record in capture.records(p.dir):
            if record.get("session_id") != session_id or record.get("session_run") != state["capture_id"]:
                continue
            for versions in [record["files"], *record["commits"].values()]:
                for path, blob in versions.items():
                    if path not in record["uncertain_files"]:
                        recorded.setdefault(path, set()).add(blob)
    out = []
    for commit in hashes:
        blobs = git.commit_blobs(p.repo, commit)
        if not blobs:
            # diff-tree without -m omits merge entries. Keep merge commits as
            # explicit note suggestions when their parent diffs touch pending
            # files; this does not assign coverage or alter catch-up policy.
            changed = git.path_list(p.repo, "show", "--format=", "--name-only", "-z", "-m",
                                    "--no-renames", "--no-ext-diff", commit, "--")
            if set(changed) & pending.keys():
                out.append(git.short_commit(p.repo, commit))
            continue
        relevant = {path: blob for path, blob in blobs.items() if path in pending}
        if relevant and not all(blob in recorded.get(path, set()) for path, blob in relevant.items()):
            out.append(git.short_commit(p.repo, commit))
    return out


# --- session-start ------------------------------------------------------------

def session_start(event: dict, p: Project) -> dict | None:
    sid = event.get("session_id")
    session_filename(sid)
    with fsutil.project_write_lock(p.uuid, timeout=1):
        p.meta()  # An unlink may have completed after the hook resolved this project.
        state = load_state(p, sid)
        # Resume, compaction, and repeated start events retain their generation.
        if state is not None and event.get("source") == "clear":
            _retain_gap(event, p, sid, state)
            state = None
        state = state if state is not None else new_state(p)
        # A Codex conversation can resume after its short SessionEnd hook.
        # Retain its capture generation until sync reconciles and removes it.
        for key in ("ended_at", "end_reason", "transcript_path"):
            state.pop(key, None)
        save_state(p, sid, state)
        text = context(p, sid, state["capture_id"])
    return {"hookSpecificOutput": {"hookEventName": "SessionStart",
                                   "additionalContext": text}}


def context(p: Project, session_id: str | None = None, session_run: str | None = None) -> str:
    mem = Memory(p.dir)
    feats, _ = mem.features()
    pending = sorted(known_slugs(mem)[1])
    lines = [line for line in features.render_index(feats).splitlines() if line.startswith("- ")]
    lines += [f"- {slug}: new, declared in an unmerged patch note" for slug in pending]
    feature_text = "\n".join(lines) or "None yet."

    notes = mem.patches()
    note_lines = []
    for n in reversed(notes):  # newest first
        changed = next((l for l in n.path.read_text().splitlines() if l.startswith("- [")), "")
        note_lines.append(f"- {n.path.name} ({', '.join(n.features)}): {changed[2:][:120]}")

    def render(shown: list[str]) -> str:
        hidden = len(note_lines) - len(shown)
        body = "\n".join(shown) or "None."
        if hidden:
            body += f"\n- ...and {hidden} older notes in patches/"
        patch = commands.hippo("patch", "new")
        if session_id is not None:
            session_filename(session_id)
            patch += (f"--session={session_id}",)
            if session_run is not None:
                patch += (f"--session-run={paths.validate_uuid(session_run)}",)
        return prompts.render("session-context.md", memory_dir=str(p.dir),
                              features=feature_text, patches=body,
                              patch_command=commands.shell(patch))

    shown = note_lines
    text = render(shown)
    while len(text) > CONTEXT_LIMIT and shown:
        shown = shown[:-1]
        text = render(shown)
    return text[:CONTEXT_LIMIT]


# --- stop -----------------------------------------------------------------------

def stop(event: dict, p: Project) -> dict | None:
    sid = event.get("session_id")
    session_filename(sid)
    with fsutil.project_write_lock(p.uuid, timeout=1):
        p.meta()
        state = load_state(p, sid)
        if state is None:  # hooks were registered mid-session: start watching now
            save_state(p, sid, new_state(p))
            return None
        pending = unmatched_content(p, sid, state)
        state["reminded_head"] = head(p.repo)
        documented = capture.run_content(p.dir, state["capture_id"])
        basis = {path: sorted(documented.get(path, set())) for path in pending}
        previous_basis = state.get("reminded_basis", {})
        fresh = any(state["reminded_content"].get(path) != blob
                    or (basis[path] and blob not in basis[path]
                        and previous_basis.get(path, []) != basis[path])
                    for path, blob in pending.items())
        if not fresh or event.get("stop_hook_active"):
            # Remember the reminder, never claim a note exists. Refreshing this
            # snapshot also keeps an active session from aging out of overlap checks.
            state["reminded_content"] = pending
            state["reminded_basis"] = basis
            save_state(p, sid, state)
            return None
        reason = note_request(p, state, sid, pending)
        state["reminded_content"] = pending
        state["reminded_basis"] = basis
        save_state(p, sid, state)
        return {"decision": "block", "reason": reason}


def note_request(p: Project, state: dict, session_id: str | None = None,
                 pending: dict[str, str] | None = None) -> str:
    feats = Memory(p.dir).features()[0]
    pending = sessions.pending_content(p, state) if pending is None else pending
    likely = sorted({o for f in pending for o in owners(f, feats)})
    commits = unnoted_commits(p, state, session_id, pending)
    argv = list(commands.hippo("patch", "new"))
    if session_id is not None:
        session_filename(session_id)
        argv.append(f"--session={session_id}")
        argv.append(f"--session-run={state['capture_id']}")
    for slug in likely:
        argv.extend(("--feature", slug))
    for commit in commits:
        argv.extend(("--commit", commit))
    argv.extend(("--file", "<documented-file>"))
    command = commands.shell(argv)
    if not likely:
        command += " --feature <slug>"  # a prompt placeholder, not a concrete value
    known = ", ".join(f.slug for f in feats) or "none yet"
    candidates = "\n".join(f"- {json.dumps(path, ensure_ascii=False)}" for path in sorted(pending)) or "- None detected."
    return f"""Hippo: this task changed code and has no patch note yet. If the task is done and the change is meaningful, record it now with one shell call:

{command} <<'EOF'
## Changed
- [<slug>] what changed
## Why
- [<slug>] why it changed (usually what the user asked for)
## Decisions
None
## Follow-ups
None
EOF

- Replace <documented-file> with a file this note actually documents; repeat --file for each such file. Candidate paths are listed below, not automatically claimed:
{candidates}
- Tag every line with its feature. Known features: {known}.{' Likely from the files you changed: ' + ', '.join(likely) + '.' if likely else ''}
- A brand-new feature: use --new-feature <slug> "<one-line description>" instead of --feature.
- Keep only files, features, and commits this note actually describes; never claim unrelated shared-working-tree edits. For a filename starting with '-', use --file=PATH. An ambiguous overlap warning means the note was saved but that file remains pending.
- Under Decisions, list only choices the user explicitly agreed to in this session, as: - [<slug>] the choice. Why: ... Rejected: ...
- Write the note only once the task is done: the user confirmed the result, or the change is clearly complete. If still debugging or waiting for feedback, explain that briefly and defer the note. No note is needed for a meaningless change. You will not be reminded again for unchanged pending content. When the task later completes or the user confirms it, save the note with this session's command even if no files changed again. A later completed task may have its own note; do not repeat already recorded work."""


# --- session-end ----------------------------------------------------------------

def _retain_gap(event: dict, p: Project, sid: str, state: dict) -> None:
    pending = unmatched_content(p, sid, state)
    if pending:
        marker = {
            "session_id": sid,
            "session_run": state["capture_id"],
            "started_at": state["started_at"],
            "ended_at": datetime.now().isoformat(timespec="seconds"),
            "end_reason": event.get("reason"),
            "transcript_path": event.get("transcript_path"),
            "start_head": state.get("start_head"),
            "end_head": head(p.repo),
            "unnoted_commits": unnoted_commits(p, state, sid, pending),
            "changed_files": sorted(pending),
            "files": pending,
        }
        atomic_write_text(p.dir / "unnoted" / session_filename(f"{sid}-{state['capture_id']}"),
                          json.dumps(marker, indent=2) + "\n")


def session_end(event: dict, p: Project) -> dict | None:
    sid = event.get("session_id")
    session_filename(sid)
    with fsutil.project_write_lock(p.uuid, timeout=1):
        p.meta()
        state = load_state(p, sid)
        if state is not None:
            if event.get("hippo_host") == "codex":
                # Codex allows at most three seconds for SessionEnd. Avoid Git
                # history scans here: Stop already saved observed content. Sync
                # reconciles this state immediately, filtering any later notes.
                # Changes never observed by Stop remain Git catch-up's concern.
                state.update(ended_at=datetime.now().isoformat(timespec="seconds"),
                             end_reason=event.get("reason") or "session-end",
                             transcript_path=event.get("transcript_path"))
                save_state(p, sid, state)
                return None
            _retain_gap(event, p, sid, state)
            state_file(p, sid).unlink(missing_ok=True)
    return None


# --- entry point ----------------------------------------------------------------

HANDLERS = {"session-start": session_start, "stop": stop, "session-end": session_end}


def main(event_name: str, host: str = "claude") -> int:
    try:
        if os.environ.get("HIPPO_AGENT"):
            return 0
        event = json.loads(sys.stdin.read() or "{}")
        if host not in ("claude", "codex") or not isinstance(event, dict):
            raise ValueError("invalid hook host or event")
        event["hippo_host"] = host
        if event_name == "auto-link":  # unlinked repos only; see autolink.py
            from hippo import autolink
            out = autolink.hook(event)
            if out:
                print(json.dumps(out))
            return 0
        if host == "codex":
            sid = event.get("session_id")
            session_filename(sid)
            event["session_id"] = f"codex-{sid}"
        try:
            p = current(Path(event.get("cwd") or os.getcwd()))
        except git.GitError:
            raise  # inspection failed: the outer handler logs it without blocking Claude
        except HippoError:
            return 0  # not a linked repo (or memory missing): stay out of the way
        out = HANDLERS[event_name](event, p)
        if out:
            print(json.dumps(out))
    except Exception:
        _log_failure(event_name)
    return 0


def _log_failure(event_name: str) -> None:
    try:
        log = paths.validate_managed(paths.logs_dir() / "hooks.log")
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a") as f:
            f.write(f"{datetime.now().isoformat(timespec='seconds')} {event_name}\n"
                    f"{traceback.format_exc()}\n")
    except Exception:
        pass
