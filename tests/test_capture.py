import copy
import json
import os
import subprocess
import sys
import textwrap
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from hippo import capture, hooks, patches, safety, sync
from hippo.cli import main
from hippo.errors import HippoError
from hippo.memory import Memory, frontmatter
from hippo.project import Project
from tests.conftest import git
from tests.test_patches import BODY, notes, patch, project  # noqa: F401

AUTH = "src/auth/login.ts"
BILLING = "src/billing/charge.ts"
SRC = Path(__file__).parent.parent / "src"


def tree_bytes(directory):
    return {str(p.relative_to(directory)): p.read_bytes()
            for p in directory.rglob("*") if p.is_file()}


def metadata(project):
    [note] = notes(project)
    return frontmatter(note.read_text())


def test_explicit_file_scope_covers_auth_without_billing(project, git_repo, monkeypatch):
    (git_repo / AUTH).write_text("changed auth\n")
    (git_repo / BILLING).write_text("unrelated billing\n")
    assert patch(monkeypatch, BODY, "--feature", "auth", "--file", AUTH) == 0
    meta = metadata(project)
    evidence = meta["capture"]
    auth_blob = git(git_repo, "hash-object", AUTH)
    assert evidence["files"] == {AUTH: auth_blob}
    assert evidence["commits"] == {} and evidence["uncertain_files"] == []
    assert evidence["session_id"] is None and evidence["session_run"] is None
    assert str(UUID(meta["note_id"])) == meta["note_id"] == evidence["note_id"]
    assert capture.covered_content(project) == {AUTH: {auth_blob}}


def test_commit_evidence_uses_committed_version_and_only_declared_files(project, git_repo, monkeypatch):
    (git_repo / AUTH).write_text("committed auth\n")
    (git_repo / BILLING).write_text("committed unrelated billing\n")
    git(git_repo, "add", AUTH, BILLING)
    git(git_repo, "commit", "-qm", "auth and billing changes")
    commit = git(git_repo, "rev-parse", "HEAD")
    committed_blob = git(git_repo, "rev-parse", f"{commit}:{AUTH}")
    (git_repo / AUTH).write_text("newer uncommitted auth\n")
    current_blob = git(git_repo, "hash-object", AUTH)
    assert committed_blob != current_blob

    assert patch(monkeypatch, BODY, "--feature", "auth", "--file", AUTH,
                 "--commit", commit) == 0
    evidence = metadata(project)["capture"]
    assert evidence["files"] == {AUTH: current_blob}
    assert evidence["commits"] == {commit: {AUTH: committed_blob}}
    assert capture.covered_content(project) == {AUTH: {current_blob, committed_blob}}
    assert safety.unexplained(Project(project.name, git_repo), [commit]) == [(commit, [BILLING])]


def test_unscoped_note_remains_readable_without_automatic_coverage(project, git_repo, monkeypatch, capsys):
    (git_repo / AUTH).write_text("changed auth\n")
    git(git_repo, "add", AUTH)
    git(git_repo, "commit", "-qm", "auth change")
    commit = git(git_repo, "rev-parse", "HEAD")
    assert patch(monkeypatch, BODY, "--feature", "auth", "--commit", commit) == 0
    [note] = Memory(project).patches()
    assert note.features == ["auth"]
    assert "Session expiry moved" in note.path.read_text()
    assert note.meta["capture"]["files"] == note.meta["capture"]["commits"] == {}
    assert capture.covered_content(project) == {}
    assert safety.unexplained(Project(project.name, git_repo), [commit]) == [(commit, [AUTH])]
    assert "no --file scope" in capsys.readouterr().out


def test_legacy_notes_and_repo_wide_index_do_not_certify_coverage(project, git_repo):
    (git_repo / AUTH).write_text("changed auth\n")
    git(git_repo, "add", AUTH)
    git(git_repo, "commit", "-qm", "auth change")
    commit = git(git_repo, "rev-parse", "HEAD")
    blob = git(git_repo, "rev-parse", f"{commit}:{AUTH}")
    note = project / "patches" / "legacy.md"
    note.write_text(f"---\nauthor: Test\nfeatures: [auth]\ncommits: [{commit[:7]}]\n---\n" + BODY)
    (project / "noted-files.json").write_text(json.dumps({AUTH: {blob: note.name}}))
    assert Memory(project).patches()[0].features == ["auth"]
    assert capture.covered_content(project) == {}
    assert safety.unexplained(Project(project.name, git_repo), [commit]) == [(commit, [AUTH])]


def test_capture_metadata_round_trips_odd_filenames(project, git_repo, monkeypatch):
    names = ["src/auth/comma,name.ts", "src/auth/line\nbreak.ts", "src/auth/é雪.ts",
             "src/auth/quotes'\"$name.ts"]
    arguments = ["--feature", "auth"]
    for name in names:
        (git_repo / name).write_text(f"content for {name}\n")
        arguments.extend(("--file", name))
    assert patch(monkeypatch, BODY, *arguments) == 0
    expected = {name: git(git_repo, "hash-object", name) for name in names}
    [note] = Memory(project).patches()
    assert note.meta["capture"]["files"] == expected
    assert capture.records(project) == [note.meta["capture"]]
    assert capture.covered_content(project) == {name: {blob} for name, blob in expected.items()}
    assert "line\\nbreak.ts" in note.path.read_text()


@pytest.mark.parametrize("filename", ["", ".", "..", "../README.md", "/tmp/outside",
                                      "src/auth/", "src/auth", "missing.ts", AUTH, "bad\0name"])
def test_invalid_file_scope_does_not_mutate_memory(project, monkeypatch, filename):
    before = tree_bytes(project)
    assert patch(monkeypatch, BODY, "--feature", "auth", "--file", filename) == 1
    assert tree_bytes(project) == before
    assert capture.covered_content(project) == {}


@pytest.mark.parametrize("session_id", ["never-started", "", "../session"])
def test_unknown_or_invalid_session_is_rejected_without_a_note(project, git_repo, monkeypatch, session_id):
    (git_repo / AUTH).write_text("changed auth\n")
    before = tree_bytes(project)
    assert patch(monkeypatch, BODY, "--feature", "auth", "--file", AUTH,
                 "--session", session_id) == 1
    assert tree_bytes(project) == before
    assert capture.covered_content(project) == {}


def test_session_flag_without_a_value_does_not_write_a_note(project):
    before = tree_bytes(project)
    with pytest.raises(SystemExit) as error:
        main(["patch", "new", "--feature", "auth", "--session"])
    assert error.value.code == 2
    assert tree_bytes(project) == before


def test_publication_failure_does_not_add_a_note_or_coverage(project, git_repo, monkeypatch, capsys):
    (git_repo / AUTH).write_text("changed auth\n")
    before = tree_bytes(project)

    def fail_publication(path, text):
        raise OSError("synthetic publication failure")

    monkeypatch.setattr(patches, "publish_text_exclusive", fail_publication)
    assert patch(monkeypatch, BODY, "--feature", "auth", "--file", AUTH) == 1
    assert "publication" in capsys.readouterr().err
    assert tree_bytes(project) == before
    assert capture.covered_content(project) == {}


def test_existing_archived_timestamp_keeps_its_note_and_new_note_uses_suffix(project, git_repo, monkeypatch):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 10, 17, 14, 30, 12)

    monkeypatch.setattr(patches, "datetime", Frozen)
    (git_repo / AUTH).write_text("changed auth\n")
    assert patch(monkeypatch, BODY, "--feature", "auth", "--file", AUTH) == 0
    [old] = notes(project)
    archived = project / "archive" / "patches" / old.name
    archived.parent.mkdir(parents=True, exist_ok=True)
    previous = old.read_bytes()
    old.rename(archived)
    assert patch(monkeypatch, BODY.replace("7d", "8d"), "--feature", "auth", "--file", AUTH) == 0
    [new] = notes(project)
    assert archived.read_bytes() == previous
    assert new.name == "2026-10-17T143012-2.md"
    assert "8d" in new.read_text()
    assert len({record["note_id"] for record in capture.records(project)}) == 2


def test_two_real_cli_writers_preserve_both_notes(project, git_repo, home):
    (git_repo / AUTH).write_text("changed auth\n")
    env = {"HOME": str(home), "PATH": os.defpath, "PYTHONPATH": str(SRC),
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "Test",
           "GIT_AUTHOR_EMAIL": "test@example.com"}
    command = [sys.executable, "-m", "hippo", "patch", "new", "--feature", "auth", "--file", AUTH]
    bodies = [textwrap.dedent(BODY).replace("Session expiry", f"Writer {i} session expiry")
              for i in (1, 2)]
    children = []
    try:
        for body in bodies:
            child = subprocess.Popen(command, cwd=git_repo, env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            children.append(child)
            child.stdin.write(body)
            child.stdin.close()
            child.stdin = None
        for child, body in zip(children, bodies):
            stdout, stderr = child.communicate(timeout=10)
            assert child.returncode in (0, 1), (stdout, stderr)
            assert "Traceback" not in stderr
            if child.returncode:
                assert "retry" in stderr.lower()
                retry = subprocess.run(command, cwd=git_repo, env=env, input=body,
                                       capture_output=True, text=True, timeout=10)
                assert retry.returncode == 0, retry.stderr
        saved = notes(project)
        assert len(saved) == 2
        assert len({frontmatter(note.read_text())["note_id"] for note in saved}) == 2
        for marker in ("Writer 1", "Writer 2"):
            assert sum(marker in note.read_text() for note in saved) == 1
        assert list((project / "patches").glob(".*")) == []
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=5)


VALID_CAPTURE = {
    "version": 1, "note_id": "922eb304-f063-4cf1-a005-7e3a71f77e8c",
    "session_id": None, "session_run": None, "files": {AUTH: "a" * 40},
    "commits": {}, "uncertain_files": [],
}


@pytest.mark.parametrize("field,value", [
    ("version", 999), ("note_id", "not-a-uuid"), ("session_run", "a" * 40),
    ("files", []), ("files", {AUTH: "not-an-object-id"}), ("files", {"../outside": "a" * 40}),
    ("commits", {"bad-commit": {AUTH: "a" * 40}}), ("uncertain_files", ["missing.ts"]),
])
def test_corrupted_capture_metadata_fails_without_certifying_content(project, field, value):
    evidence = copy.deepcopy(VALID_CAPTURE)
    evidence[field] = value
    note = project / "patches" / "bad-evidence.md"
    note.write_text(patches.frontmatter({"features": ["auth"], "capture": evidence}) + "\n" + BODY)
    before = tree_bytes(project)
    with pytest.raises(HippoError):
        capture.covered_content(project)
    assert tree_bytes(project) == before


def test_malformed_capture_json_is_not_treated_as_legacy_coverage(project):
    note = project / "patches" / "bad-evidence.md"
    note.write_text("---\nfeatures: [auth]\ncapture: {broken json\n---\n" + BODY)
    with pytest.raises(HippoError, match="patch evidence"):
        capture.covered_content(project)


def test_uncertain_file_claims_do_not_certify_content(project):
    evidence = copy.deepcopy(VALID_CAPTURE)
    evidence["uncertain_files"] = [AUTH]
    note = project / "patches" / "uncertain.md"
    note.write_text(patches.frontmatter({"features": ["auth"], "capture": evidence}) + "\n" + BODY)
    assert capture.records(project) == [evidence]
    assert capture.covered_content(project) == {}


def test_delayed_command_from_cleared_session_cannot_claim_new_generation(
        project, git_repo, monkeypatch):
    p = Project(project.name, git_repo)
    hooks.session_start({"session_id": "s1"}, p)
    old = hooks.load_state(p, "s1")["capture_id"]
    hooks.session_start({"session_id": "s1", "source": "clear"}, p)
    (git_repo / AUTH).write_text("new generation\n")
    assert patch(monkeypatch, BODY, "--feature", "auth", "--file", AUTH,
                 "--session", "s1", "--session-run", old) == 1
    assert notes(project) == []


def test_same_timestamp_sequence_survives_archive_and_drives_reader_order(
        project, git_repo, monkeypatch):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 10, 17, 14, 30, 12)

    monkeypatch.setattr(patches, "datetime", Frozen)
    for value in ("first", "second", "third"):
        (git_repo / AUTH).write_text(value)
        assert patch(monkeypatch, BODY, "--feature", "auth", "--file", AUTH) == 0
    pending = Memory(project).patches()
    assert [n.meta["capture"]["sequence"] for n in pending] == [1, 2, 3]
    archive = project / "archive" / "patches"
    archive.mkdir()
    pending[1].path.rename(archive / pending[1].path.name)
    assert [r["sequence"] for r in capture.records(project)] == [1, 2, 3]


def test_uncertain_latest_claim_does_not_reactivate_older_receipt(project):
    run = str(uuid4())
    for seq, blob in ((1, "a" * 40), (2, "b" * 40)):
        record = copy.deepcopy(VALID_CAPTURE)
        record.update(note_id=str(uuid4()), sequence=seq, session_id="s1", session_run=run,
                      files={AUTH: blob}, uncertain_files=[AUTH] if seq == 2 else [])
        path = project / "patches" / f"note-{seq}.md"
        path.write_text(patches.frontmatter({"capture": record}) + "\n" + BODY)
    assert capture.session_content(project, "s1", run) == {AUTH: set()}
    assert capture.run_content(project, run) == {AUTH: {"b" * 40}}


def test_capture_evidence_stays_on_disk_but_out_of_consolidation_prompt(
        project, git_repo, monkeypatch):
    (git_repo / AUTH).write_text("changed auth\n")
    assert patch(monkeypatch, BODY, "--feature", "auth", "--file", AUTH) == 0
    [note] = notes(project)
    assert "capture:" in note.read_text()
    prompt = sync.build_prompt(Project(project.name, git_repo), [note])
    assert "capture:" not in prompt
    assert "Session expiry moved" in prompt and f"patches/{note.name}" in prompt


def test_explicit_merge_claim_captures_resolved_content(project, git_repo, monkeypatch):
    git(git_repo, "checkout", "-qb", "side")
    (git_repo / AUTH).write_text("side\n")
    git(git_repo, "commit", "-qam", "side")
    git(git_repo, "checkout", "-q", "main")
    (git_repo / AUTH).write_text("main\n")
    git(git_repo, "commit", "-qam", "main")
    result = subprocess.run(["git", "merge", "side"], cwd=git_repo, capture_output=True)
    assert result.returncode == 1
    (git_repo / AUTH).write_text("resolved\n")
    git(git_repo, "add", AUTH)
    git(git_repo, "commit", "-qm", "resolved")
    commit = git(git_repo, "rev-parse", "HEAD")
    assert patch(monkeypatch, BODY, "--feature", "auth", "--file", AUTH, "--commit", commit) == 0
    evidence = metadata(project)["capture"]
    assert evidence["commits"] == {commit: {AUTH: git(git_repo, "hash-object", AUTH)}}


@pytest.mark.parametrize("ambiguous", ["preexisting", "overlap"])
def test_ambiguous_session_claim_is_saved_but_kept_pending(
        project, git_repo, monkeypatch, ambiguous):
    p = Project(project.name, git_repo)
    if ambiguous == "preexisting":
        (git_repo / AUTH).write_text("already dirty\n")
    hooks.session_start({"session_id": "s1"}, p)
    if ambiguous == "overlap":
        hooks.session_start({"session_id": "s2"}, p)
    (git_repo / AUTH).write_text("shared or mixed work\n")
    assert patch(monkeypatch, BODY, "--feature", "auth", "--file", AUTH, "--session", "s1") == 0
    assert metadata(project)["capture"]["uncertain_files"] == [AUTH]
    assert capture.covered_content(project) == {}
    assert AUTH in hooks.unmatched_content(p, "s1", hooks.load_state(p, "s1"))
    if ambiguous == "overlap":
        assert AUTH in hooks.unmatched_content(p, "s2", hooks.load_state(p, "s2"))
