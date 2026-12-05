"""Session handoff evidence, reminder lifecycle, and conservative baselines."""

import json
import os
import shlex
import time
from contextlib import contextmanager
from uuid import uuid4

import pytest

from hippo import fsutil, git as hgit, hooks, sessions
from hippo.errors import HippoError
from hippo.project import Project
from tests.conftest import git
from tests.test_hooks import change, fire, markers, project, write_note  # noqa: F401

AUTH = "src/auth/login.ts"
BILLING = "src/billing/charge.ts"


def p(memory, repo):
    return Project(memory.name, repo)


def state(memory, repo, sid="s1"):
    return json.loads(sessions.state_file(p(memory, repo), sid).read_text())


def evidence(memory, sid, generation, files, *, uncertain=(), commits=None, archived=False):
    identity = str(uuid4())
    record = {"version": 1, "note_id": identity, "session_id": sid, "session_run": generation,
              "files": files, "commits": commits or {}, "uncertain_files": list(uncertain)}
    folder = memory / "archive" / "patches" if archived else memory / "patches"
    folder.mkdir(parents=True, exist_ok=True)
    note = folder / f"capture-{identity}.md"
    note.write_text("---\nfeatures: [auth]\ncapture: " + json.dumps(record)
                    + "\n---\n## Changed\n- [auth] Documented work.\n")
    return note


@pytest.mark.parametrize("kind", ["manual", "legacy", "other-session", "other-generation",
                                  "uncertain", "historical-only"])
def test_only_this_generation_current_file_claims_acknowledge(
        project, git_repo, monkeypatch, capsys, kind):
    fire(monkeypatch, capsys, "session-start", git_repo)
    current = state(project, git_repo)
    change(git_repo)
    blobs = hgit.blob_hashes(git_repo, [AUTH])
    if kind == "legacy":
        (project / "patches" / "legacy.md").write_text(
            "---\nfeatures: [auth]\ncommits: []\n---\n## Changed\n- [auth] Work.\n")
    else:
        sid, generation = "s1", current["capture_id"]
        if kind == "manual":
            sid = generation = None
        elif kind == "other-session":
            sid, generation = "s2", str(uuid4())
        elif kind == "other-generation":
            generation = str(uuid4())
        evidence(project, sid, generation, {} if kind == "historical-only" else blobs,
                 uncertain=[AUTH] if kind == "uncertain" else [],
                 commits={hgit.head(git_repo): blobs} if kind == "historical-only" else {})
    assert fire(monkeypatch, capsys, "stop", git_repo)["decision"] == "block"
    fire(monkeypatch, capsys, "session-end", git_repo)
    [marker] = markers(project)
    assert json.loads(marker.read_text())["files"] == blobs


def test_unscoped_session_note_does_not_acknowledge(project, git_repo, monkeypatch, capsys):
    fire(monkeypatch, capsys, "session-start", git_repo)
    change(git_repo)
    write_note(monkeypatch, capsys, session="s1")
    assert fire(monkeypatch, capsys, "stop", git_repo)["decision"] == "block"
    fire(monkeypatch, capsys, "session-end", git_repo)
    assert json.loads(markers(project)[0].read_text())["changed_files"] == [AUTH]


def test_archived_note_evidence_still_acknowledges(project, git_repo, monkeypatch, capsys):
    fire(monkeypatch, capsys, "session-start", git_repo)
    change(git_repo)
    write_note(monkeypatch, capsys, session="s1", files=[AUTH])
    archived = project / "archive" / "patches"
    archived.mkdir()
    [note] = (project / "patches").glob("*.md")
    note.rename(archived / note.name)
    assert fire(monkeypatch, capsys, "stop", git_repo) is None
    fire(monkeypatch, capsys, "session-end", git_repo)
    assert not markers(project)


def test_edit_after_note_before_stop_is_still_pending(project, git_repo, monkeypatch, capsys):
    fire(monkeypatch, capsys, "session-start", git_repo)
    change(git_repo, text="noted\n")
    write_note(monkeypatch, capsys, session="s1", files=[AUTH])
    change(git_repo, text="not noted\n")
    assert fire(monkeypatch, capsys, "stop", git_repo)["decision"] == "block"
    fire(monkeypatch, capsys, "session-end", git_repo)
    assert json.loads(markers(project)[0].read_text())["files"] == hgit.blob_hashes(git_repo, [AUTH])


def test_revert_to_starting_content_after_a_note_requires_corrective_note(
        project, git_repo, monkeypatch, capsys):
    fire(monkeypatch, capsys, "session-start", git_repo)
    change(git_repo, text="documented B\n")
    write_note(monkeypatch, capsys, session="s1", files=[AUTH])
    assert fire(monkeypatch, capsys, "stop", git_repo) is None
    change(git_repo, text="x\n")  # Original HEAD: no longer in git diff.
    assert fire(monkeypatch, capsys, "stop", git_repo)["decision"] == "block"
    write_note(monkeypatch, capsys, session="s1", files=[AUTH])
    assert fire(monkeypatch, capsys, "stop", git_repo) is None
    assert sessions.pending_content(p(project, git_repo), state(project, git_repo)) == {}
    fire(monkeypatch, capsys, "session-end", git_repo)
    assert not markers(project)


def test_earlier_receipt_does_not_hide_a_reversal_after_a_later_note(
        project, git_repo, monkeypatch, capsys):
    fire(monkeypatch, capsys, "session-start", git_repo)
    for value in ("documented B\n", "documented C\n"):
        change(git_repo, text=value)
        write_note(monkeypatch, capsys, session="s1", files=[AUTH])
        assert fire(monkeypatch, capsys, "stop", git_repo) is None
    change(git_repo, text="documented B\n")  # Old receipt B must not overrule the newer C.
    assert fire(monkeypatch, capsys, "stop", git_repo)["decision"] == "block"
    fire(monkeypatch, capsys, "session-end", git_repo)
    assert json.loads(markers(project)[0].read_text())["files"] == hgit.blob_hashes(git_repo, [AUTH])


def test_reversal_reminder_survives_multiple_notes_between_stop_events(
        project, git_repo, monkeypatch, capsys):
    fire(monkeypatch, capsys, "session-start", git_repo)
    change(git_repo, text="B\n")
    assert fire(monkeypatch, capsys, "stop", git_repo)["decision"] == "block"
    write_note(monkeypatch, capsys, session="s1", files=[AUTH])
    change(git_repo, text="C\n")
    write_note(monkeypatch, capsys, session="s1", files=[AUTH])
    change(git_repo, text="B\n")
    assert fire(monkeypatch, capsys, "stop", git_repo)["decision"] == "block"
    assert fire(monkeypatch, capsys, "stop", git_repo) is None


def test_uncertain_note_also_keeps_later_revert_visible(project, git_repo, monkeypatch, capsys):
    fire(monkeypatch, capsys, "session-start", git_repo)
    change(git_repo, text="uncertain B\n")
    evidence(project, "s1", state(project, git_repo)["capture_id"],
             hgit.blob_hashes(git_repo, [AUTH]), uncertain=[AUTH])
    change(git_repo, text="x\n")
    assert fire(monkeypatch, capsys, "stop", git_repo)["decision"] == "block"
    fire(monkeypatch, capsys, "session-end", git_repo)
    assert json.loads(markers(project)[0].read_text())["files"] == hgit.blob_hashes(git_repo, [AUTH])


def test_deleting_a_documented_untracked_file_stays_pending(project, git_repo, monkeypatch, capsys):
    fire(monkeypatch, capsys, "session-start", git_repo)
    new_file = git_repo / "new-helper.ts"
    new_file.write_text("documented new helper\n")
    write_note(monkeypatch, capsys, session="s1", files=[new_file.name])
    assert fire(monkeypatch, capsys, "stop", git_repo) is None
    new_file.unlink()
    assert fire(monkeypatch, capsys, "stop", git_repo)["decision"] == "block"
    fire(monkeypatch, capsys, "session-end", git_repo)
    assert json.loads(markers(project)[0].read_text())["files"] == {new_file.name: hgit.DELETED}


def test_partial_note_keeps_remaining_files_without_repeated_reminder(
        project, git_repo, monkeypatch, capsys):
    fire(monkeypatch, capsys, "session-start", git_repo)
    change(git_repo)
    change(git_repo, BILLING)
    assert fire(monkeypatch, capsys, "stop", git_repo)["decision"] == "block"
    write_note(monkeypatch, capsys, session="s1", files=[AUTH])
    assert fire(monkeypatch, capsys, "stop", git_repo) is None
    fire(monkeypatch, capsys, "session-end", git_repo)
    [marker] = markers(project)
    assert json.loads(marker.read_text())["files"] == hgit.blob_hashes(git_repo, [BILLING])


def test_completion_without_further_edits_accepts_deliberate_note(
        project, git_repo, monkeypatch, capsys):
    ctx = fire(monkeypatch, capsys, "session-start", git_repo)["hookSpecificOutput"]["additionalContext"]
    assert "even if no further files changed" in ctx
    change(git_repo)
    fire(monkeypatch, capsys, "stop", git_repo)
    assert fire(monkeypatch, capsys, "stop", git_repo, stop_hook_active=True) is None
    assert fire(monkeypatch, capsys, "stop", git_repo) is None
    # A later user confirmation prompts the agent to save, without another edit.
    write_note(monkeypatch, capsys, session="s1", files=[AUTH])
    assert fire(monkeypatch, capsys, "stop", git_repo) is None
    fire(monkeypatch, capsys, "session-end", git_repo)
    assert not markers(project)


def test_multiple_completed_tasks_keep_one_capture_generation(project, git_repo, monkeypatch, capsys):
    fire(monkeypatch, capsys, "session-start", git_repo)
    generation = state(project, git_repo)["capture_id"]
    for value in ("first task\n", "second task\n"):
        change(git_repo, text=value)
        assert fire(monkeypatch, capsys, "stop", git_repo)["decision"] == "block"
        write_note(monkeypatch, capsys, session="s1", files=[AUTH])
        assert fire(monkeypatch, capsys, "stop", git_repo) is None
        assert state(project, git_repo)["capture_id"] == generation
    assert len(list((project / "patches").glob("*.md"))) == 2
    fire(monkeypatch, capsys, "session-end", git_repo)
    assert not markers(project)


def test_later_task_does_not_resuggest_commits_from_earlier_notes(project, git_repo, monkeypatch, capsys):
    fire(monkeypatch, capsys, "session-start", git_repo)
    noted = []
    for value in ("first task\n", "second task\n"):
        change(git_repo, text=value)
        git(git_repo, "commit", "-qam", value.strip())
        commit = git(git_repo, "rev-parse", "--short=7", "HEAD")
        noted.append(commit)
        write_note(monkeypatch, capsys, "--commit", commit, session="s1", files=[AUTH])
        assert fire(monkeypatch, capsys, "stop", git_repo) is None
    change(git_repo, text="third task\n")
    git(git_repo, "commit", "-qam", "third task")
    latest = git(git_repo, "rev-parse", "--short=7", "HEAD")
    reason = fire(monkeypatch, capsys, "stop", git_repo)["reason"]
    assert f"--commit {latest}" in reason
    assert all(f"--commit {commit}" not in reason for commit in noted)


def test_resume_and_compaction_keep_generation_clear_preserves_old_gap(
        project, git_repo, monkeypatch, capsys):
    fire(monkeypatch, capsys, "session-start", git_repo)
    old = state(project, git_repo)
    change(git_repo, text="old generation work\n")
    for source in ("resume", "compact", "startup"):
        fire(monkeypatch, capsys, "session-start", git_repo, source=source)
        assert state(project, git_repo)["capture_id"] == old["capture_id"]
    fire(monkeypatch, capsys, "session-start", git_repo, source="clear")
    new = state(project, git_repo)
    assert new["capture_id"] != old["capture_id"]
    assert new["baseline"][AUTH] == hgit.blob_hashes(git_repo, [AUTH])[AUTH]
    assert json.loads(markers(project)[0].read_text())["session_run"] == old["capture_id"]
    change(git_repo, text="new generation work\n")
    # Even an exact current blob cannot be acknowledged by an old generation.
    evidence(project, "s1", old["capture_id"], hgit.blob_hashes(git_repo, [AUTH]))
    assert fire(monkeypatch, capsys, "stop", git_repo)["decision"] == "block"
    fire(monkeypatch, capsys, "session-end", git_repo)
    assert {json.loads(f.read_text())["session_run"] for f in markers(project)} == {
        old["capture_id"], new["capture_id"]}


def test_preexisting_baseline_detects_later_reverts_and_deletions(project, git_repo):
    change(git_repo, text="preexisting\n")
    scratch = git_repo / "scratch.txt"
    scratch.write_text("preexisting\n")
    (git_repo / BILLING).unlink()
    current = sessions.new_state(p(project, git_repo))
    assert sessions.pending_content(p(project, git_repo), current) == {}
    change(git_repo, text="x\n")  # Back to HEAD: disappears from Git's diff.
    scratch.unlink()               # Preexisting untracked file also disappears.
    change(git_repo, BILLING, "x\n")
    pending = sessions.pending_content(p(project, git_repo), current)
    assert pending == hgit.blob_hashes(git_repo, [AUTH, BILLING, "scratch.txt"])
    assert pending["scratch.txt"] == hgit.DELETED


def test_legacy_state_upgrade_never_turns_fingerprints_into_coverage(
        project, git_repo, monkeypatch, capsys):
    fire(monkeypatch, capsys, "session-start", git_repo)
    change(git_repo)
    file = sessions.state_file(p(project, git_repo), "s1")
    file.write_text(json.dumps({"started_at": "2026-11-01T00:00:00", "start_head": hgit.head(git_repo),
                                "seen_fp": "legacy-content-digest",
                                "noted_fp": "claimed", "mark": time.time() + 100}))
    assert fire(monkeypatch, capsys, "stop", git_repo)["decision"] == "block"
    upgraded = state(project, git_repo)
    assert upgraded["baseline"] == {} and upgraded["legacy_baseline_unknown"]
    assert "noted_fp" not in upgraded and "seen_fp" not in upgraded
    fire(monkeypatch, capsys, "session-start", git_repo, source="resume")
    assert state(project, git_repo)["capture_id"] == upgraded["capture_id"]
    fire(monkeypatch, capsys, "session-end", git_repo)
    assert AUTH in json.loads(markers(project)[0].read_text())["files"]


def test_active_states_does_not_load_or_upgrade_expired_state(project, git_repo, monkeypatch, capsys):
    fire(monkeypatch, capsys, "session-start", git_repo)
    stale = sessions.state_file(p(project, git_repo), "expired")
    stale.write_text("{corrupt old state")
    old = time.time() - sessions.STALE_SECONDS - 10
    os.utime(stale, (old, old))
    with fsutil.project_write_lock(project.name):
        assert [sid for sid, _ in sessions.active_states(p(project, git_repo))] == ["s1"]
    assert stale.read_text() == "{corrupt old state"


def test_generated_commands_bind_opaque_session_and_generation(project, git_repo, monkeypatch, capsys):
    sid = "-opaque session"
    ctx = fire(monkeypatch, capsys, "session-start", git_repo, session_id=sid)["hookSpecificOutput"]["additionalContext"]
    generation = state(project, git_repo, sid)["capture_id"]
    assert f"--session-run={generation}" in ctx
    change(git_repo)
    reason = fire(monkeypatch, capsys, "stop", git_repo, session_id=sid)["reason"]
    command = reason.split("\n\n", 1)[1].split("<<'EOF'", 1)[0]
    argv = shlex.split(command)
    assert f"--session={sid}" in argv and f"--session-run={generation}" in argv
    assert argv[argv.index("--file") + 1] == "<documented-file>"
    assert AUTH not in argv  # Candidate paths are not automatically claimed.


@pytest.mark.parametrize("event", ["session-start", "stop", "session-end"])
def test_busy_project_lock_leaves_state_unchanged(project, git_repo, monkeypatch, capsys, home, event):
    fire(monkeypatch, capsys, "session-start", git_repo)
    change(git_repo)
    file = sessions.state_file(p(project, git_repo), "s1")
    before = file.read_bytes()
    @contextmanager
    def busy(*args, **kwargs):
        raise HippoError("synthetic project lock contention")
        yield
    monkeypatch.setattr(fsutil, "project_write_lock", busy)
    assert fire(monkeypatch, capsys, event, git_repo) is None
    assert file.read_bytes() == before and not markers(project)
    assert "synthetic project lock contention" in (home / "agent-memory/logs/hooks.log").read_text()


def test_merge_commit_remains_an_explicit_note_suggestion(project, git_repo, monkeypatch, capsys):
    fire(monkeypatch, capsys, "session-start", git_repo)
    git(git_repo, "checkout", "-qb", "other")
    change(git_repo, text="side work\n")
    git(git_repo, "commit", "-qam", "side change")
    git(git_repo, "checkout", "-q", "main")
    change(git_repo, BILLING, "main work\n")
    git(git_repo, "commit", "-qam", "main change")
    git(git_repo, "merge", "--no-ff", "-qm", "merge feature", "other")
    merge = git(git_repo, "rev-parse", "--short=7", "HEAD")
    reason = fire(monkeypatch, capsys, "stop", git_repo)["reason"]
    assert f"--commit {merge}" in reason
