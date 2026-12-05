"""Bounded catch-up checkpoints and the lifecycle of detected session gaps."""

import json
import subprocess
from pathlib import Path

import pytest

from hippo import agent, git as hgit, safety
from hippo.cli import main
from tests.conftest import git
from tests.test_safety import captured_note, catch_up_calls, commit, items, meta, project
from tests.test_sync import agent_does, edit, mem, note, sync_now  # noqa: F401


def gap(mem, repo, *, name="session.json", files=None, start=None, legacy=False):
    data = {"session_id": name.removesuffix(".json"), "start_head": start or hgit.head(repo),
            "end_head": hgit.head(repo),
            "changed_files": sorted(files or {})}
    if not legacy:
        data["files"] = files or {}
    path = mem / "unnoted" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(data))
    return path


def resolved(mem, path):
    return json.loads((mem / "archive" / "unnoted" / path.name).read_text())["resolution"]


def test_more_than_ninety_commits_keeps_oldest_work_and_retries_tail(
        mem, git_repo, agent_does, fake_claude, capsys):
    commits = [commit(git_repo, {"src/auth.py": f"work {i}\n"}, f"work-{i:03}") for i in range(91)]
    agent_does()
    assert sync_now() == 0
    assert meta(mem)["last_synced_commit"] == commits[89]
    calls = catch_up_calls(fake_claude)
    assert len(calls) == 3
    assert "work-000" in calls[0]["stdin"]
    assert "work-090" not in "\n".join(c["stdin"] for c in calls)
    assert "1 commit(s) remain for the next sync" in capsys.readouterr().out
    assert safety.commit_range(project(mem, git_repo), commits[-1])[0] == commits[90:]
    assert sync_now() == 0
    assert meta(mem)["last_synced_commit"] == commits[-1]
    assert "work-090" in catch_up_calls(fake_claude)[-1]["stdin"]


def test_batch_snapshot_stops_at_its_checkpoint(mem, git_repo, monkeypatch):
    first = commit(git_repo, {"src/auth.py": "first\n"})
    commit(git_repo, {"src/auth.py": "future\n"})
    monkeypatch.setattr(safety, "BATCH", 1)
    monkeypatch.setattr(safety, "MAX_BATCHES", 1)
    seen = []
    def inspect(prompt, **kwargs):
        seen.append((kwargs["source_root"] / "src/auth.py").read_text())
        return agent.AgentResult(ok=True)
    monkeypatch.setattr(safety.agent, "run", inspect)
    assert sync_now() == 0
    assert seen == ["first\n"]
    assert meta(mem)["last_synced_commit"] == first


def test_failed_later_batch_keeps_prior_checkpoint_and_gap_receipt(mem, git_repo, monkeypatch):
    start = hgit.head(git_repo)
    first = commit(git_repo, {"src/auth.py": "first\n"})
    marker = gap(mem, git_repo, files=hgit.commit_blobs(git_repo, first), start=start)
    last = commit(git_repo, {"src/auth.py": "last\n"})
    monkeypatch.setattr(safety, "BATCH", 1)
    calls = []
    def perform(prompt, **kwargs):
        calls.append(prompt)
        (mem / "features/auth/overview.md").write_text("first" if len(calls) == 1 else "failed")
        return agent.AgentResult(ok=len(calls) == 1, error="injected failure")
    monkeypatch.setattr(safety.agent, "run", perform)
    assert sync_now() == 1
    assert meta(mem)["last_synced_commit"] == first
    assert (mem / "features/auth/overview.md").read_text() == "first"
    assert not marker.exists()
    assert resolved(mem, marker)["accounted_files"]["src/auth.py"]["commit"] == first
    assert safety.commit_range(project(mem, git_repo), last)[0] == [last]


def test_rewritten_history_ignores_note_timestamp_and_old_commit_dates(
        mem, git_repo, agent_does, fake_claude, monkeypatch):
    old = commit(git_repo, {"src/auth.py": "old history\n"})
    data = meta(mem)
    data.update(last_synced_commit=old, last_consolidated_at="2099-12-31T23:59:59")
    (mem / "meta.json").write_text(json.dumps(data))
    git(git_repo, "checkout", "-qb", "replacement", f"{old}^")
    monkeypatch.setenv("GIT_AUTHOR_DATE", "2001-01-01T00:00:00Z")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2001-01-01T00:00:00Z")
    replacement = commit(git_repo, {"src/auth.py": "rewritten work\n"}, "rewritten-old-date")
    git(git_repo, "branch", "-f", "main", replacement)
    git(git_repo, "checkout", "-q", "main")
    note(mem)  # consolidation updates its own timestamp before catch-up
    agent_does()
    assert sync_now() == 0
    assert meta(mem)["last_synced_commit"] == replacement
    assert any("rewritten-old-date" in c["stdin"] for c in catch_up_calls(fake_claude))


def test_merge_conflict_resolution_is_an_uncovered_branch_transition(
        mem, git_repo, agent_does, fake_claude):
    git(git_repo, "checkout", "-qb", "side")
    side = commit(git_repo, {"src/auth.py": "side\n"})
    captured_note(mem, files=hgit.commit_blobs(git_repo, side))
    git(git_repo, "checkout", "-q", "main")
    main_commit = commit(git_repo, {"src/auth.py": "main\n"})
    captured_note(mem, files=hgit.commit_blobs(git_repo, main_commit))
    result = subprocess.run(["git", "merge", "side"], cwd=git_repo, capture_output=True)
    assert result.returncode == 1
    merge = commit(git_repo, {"src/auth.py": "resolved-only-in-merge\n"}, "merge-resolution")
    assert hgit.commit_blobs(git_repo, merge) == hgit.blob_hashes(git_repo, ["src/auth.py"])
    agent_does()
    assert sync_now() == 0
    [call] = catch_up_calls(fake_claude)
    assert "merge-resolution" in call["stdin"]
    assert "+resolved-only-in-merge" in call["stdin"]
    assert meta(mem)["last_synced_commit"] == merge


def test_checkpoint_that_becomes_a_merge_side_parent_loses_no_incoming_work(
        mem, git_repo, agent_does, fake_claude):
    old = commit(git_repo, {"src/auth.py": "old branch\n"})
    data = meta(mem)
    data["last_synced_commit"] = old
    (mem / "meta.json").write_text(json.dumps(data))
    git(git_repo, "branch", "old-default")
    git(git_repo, "checkout", "-qb", "replacement", f"{old}^")
    incoming = commit(git_repo, {"src/reports.py": "new branch\n"})
    git(git_repo, "merge", "--no-ff", "old-default", "-m", "bring old branch back")
    tip = hgit.head(git_repo)
    git(git_repo, "branch", "-f", "main", tip)
    git(git_repo, "checkout", "-q", "main")
    assert safety.commit_range(project(mem, git_repo), tip) == ([incoming, tip], None)
    agent_does()
    assert sync_now() == 0
    assert meta(mem)["last_synced_commit"] == tip
    assert "bring old branch back" in catch_up_calls(fake_claude)[0]["stdin"]
    assert any("src/reports.py" in item.get("files", []) for item in items(mem))


def test_idle_sync_retains_uncommitted_gap_until_exact_code_is_committed(
        mem, git_repo, agent_does, fake_claude):
    (git_repo / "src/auth.py").write_text("not committed\n")
    marker = gap(mem, git_repo, files=hgit.blob_hashes(git_repo, ["src/auth.py"]))
    agent_does()
    assert sync_now() == 0
    assert marker.exists()
    [item] = items(mem)
    assert item["kind"] == "unnoted" and item["files"] == ["src/auth.py"]
    assert catch_up_calls(fake_claude) == []
    tip = commit(git_repo, {"src/auth.py": "not committed\n"})
    assert sync_now() == 0
    assert not marker.exists()
    assert resolved(mem, marker)["accounted_files"]["src/auth.py"]["commit"] == tip
    assert "rationale" not in resolved(mem, marker)
    assert items(mem) == []


def test_other_content_and_unprocessed_tail_cannot_close_marker(
        mem, git_repo, agent_does, monkeypatch):
    start = hgit.head(git_repo)
    first = commit(git_repo, {"src/auth.py": "first\n"})
    tail = commit(git_repo, {"src/auth.py": "tail\n"})
    marker = gap(mem, git_repo, files=hgit.commit_blobs(git_repo, tail), start=start)
    monkeypatch.setattr(safety, "BATCH", 1)
    monkeypatch.setattr(safety, "MAX_BATCHES", 1)
    agent_does()
    assert sync_now() == 0
    assert marker.exists() and meta(mem)["last_synced_commit"] == first
    assert sync_now() == 0
    assert not marker.exists() and meta(mem)["last_synced_commit"] == tail


def test_partial_marker_retains_uncommitted_file_while_remembering_recovered_file(
        mem, git_repo, agent_does):
    start = hgit.head(git_repo)
    tip = commit(git_repo, {"src/auth.py": "committed\n"})
    (git_repo / "src/reports.py").write_text("still dirty\n")
    marker = gap(mem, git_repo, files=hgit.blob_hashes(git_repo, ["src/auth.py", "src/reports.py"]), start=start)
    agent_does()
    assert sync_now() == 0
    data = json.loads(marker.read_text())
    assert data["accounted_files"]["src/auth.py"]["commit"] == tip
    [item] = items(mem)
    assert item["files"] == ["src/reports.py"]
    assert sync_now() == 0
    assert marker.exists()


def test_review_shrinks_to_remaining_work_after_partial_recovery(mem, git_repo, agent_does):
    for name in ("src/auth.py", "src/reports.py"):
        (git_repo / name).write_text("pending\n")
    marker = gap(mem, git_repo, files=hgit.blob_hashes(git_repo, ["src/auth.py", "src/reports.py"]))
    agent_does()
    assert sync_now() == 0
    assert items(mem)[0]["files"] == ["src/auth.py", "src/reports.py"]
    commit(git_repo, {"src/auth.py": "pending\n"})
    assert sync_now() == 0
    assert marker.exists()
    assert items(mem)[0]["files"] == ["src/reports.py"]


def test_exact_archived_note_resolves_gap_but_uncertain_note_does_not(mem, git_repo, agent_does):
    (git_repo / "src/auth.py").write_text("pending\n")
    content = hgit.blob_hashes(git_repo, ["src/auth.py"])
    marker = gap(mem, git_repo, files=content)
    captured_note(mem, files=content, uncertain=["src/auth.py"])
    agent_does()
    assert sync_now() == 0
    assert marker.exists()
    captured_note(mem, files=content)
    assert sync_now() == 0
    assert not marker.exists()
    assert resolved(mem, marker)["accounted_files"]["src/auth.py"]["via"] == "note"


def test_unclaimed_committed_gap_hands_off_to_existing_code_review(mem, git_repo, agent_does):
    start = hgit.head(git_repo)
    tip = commit(git_repo, {"src/newfeature.py": "new\n"})
    marker = gap(mem, git_repo, files=hgit.commit_blobs(git_repo, tip), start=start)
    agent_does()
    assert sync_now() == 0
    assert not marker.exists()
    [item] = items(mem)
    assert item["kind"] == "unclaimed"
    evidence = resolved(mem, marker)["accounted_files"]["src/newfeature.py"]
    assert evidence["via"] == "review" and evidence["review_id"] == item["id"]


@pytest.mark.parametrize("legacy", [False, True])
def test_user_can_explicitly_close_gap_without_manufacturing_a_reason(
        mem, git_repo, agent_does, legacy):
    (git_repo / "src/auth.py").write_text("uncommitted experiment\n")
    marker = gap(mem, git_repo, files=hgit.blob_hashes(git_repo, ["src/auth.py"]), legacy=legacy)
    agent_does()
    assert sync_now() == 0
    assert marker.exists()
    [item] = items(mem)
    assert main(["review", "done", item["id"]]) == 0
    assert sync_now() == 0
    assert not marker.exists()
    assert resolved(mem, marker)["via"] == "dismissed"
    assert resolved(mem, marker)["review_id"] == item["id"]
    assert items(mem) == []


def test_new_marker_can_reuse_archived_exact_code_receipt(mem, git_repo, agent_does, monkeypatch):
    start = hgit.head(git_repo)
    first = commit(git_repo, {"src/auth.py": "first\n"})
    content = hgit.commit_blobs(git_repo, first)
    original = gap(mem, git_repo, files=content, start=start)
    agent_does()
    assert sync_now() == 0 and not original.exists()
    commit(git_repo, {"src/auth.py": "second\n"})
    assert sync_now() == 0
    later = gap(mem, git_repo, name="late-session.json", files=content, start=start)
    data = json.loads(later.read_text())
    data["end_head"] = first  # delayed persistence of the earlier observation
    later.write_text(json.dumps(data))
    # Older work is outside the bounded history inspection, but its archived
    # recovery receipt still supplies exact file/version evidence.
    monkeypatch.setattr(safety, "BATCH", 1)
    monkeypatch.setattr(safety, "MAX_BATCHES", 1)
    assert sync_now() == 0
    assert not later.exists()
    assert resolved(mem, later)["accounted_files"]["src/auth.py"]["commit"] == first


def test_deletion_gap_requires_processed_deletion_evidence(mem, git_repo, agent_does):
    start = hgit.head(git_repo)
    (git_repo / "src/auth.py").unlink()
    marker = gap(mem, git_repo, files={"src/auth.py": hgit.DELETED}, start=start)
    agent_does()
    assert sync_now() == 0 and marker.exists()
    git(git_repo, "add", "-u")
    git(git_repo, "commit", "-qm", "remove auth")
    assert sync_now() == 0
    assert not marker.exists()
    assert resolved(mem, marker)["accounted_files"]["src/auth.py"]["blob"] == hgit.DELETED


def test_archive_written_before_unlink_is_safe_to_retry(mem, git_repo, agent_does, monkeypatch):
    start = hgit.head(git_repo)
    tip = commit(git_repo, {"src/auth.py": "work\n"})
    marker = gap(mem, git_repo, files=hgit.commit_blobs(git_repo, tip), start=start)
    original = Path.unlink
    failed = []
    def interrupted(path, *args, **kwargs):
        if path == marker and not failed:
            failed.append(True)
            raise OSError("injected interruption after archive write")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "unlink", interrupted)
    agent_does()
    with pytest.raises(OSError, match="injected interruption"):
        sync_now()
    assert marker.exists()
    assert resolved(mem, marker)["accounted_files"]["src/auth.py"]["blob"]
    assert sync_now() == 0
    assert not marker.exists()


def test_hook_replacing_marker_during_inspection_keeps_new_evidence(
        mem, git_repo, agent_does, monkeypatch):
    start = hgit.head(git_repo)
    tip = commit(git_repo, {"src/auth.py": "first\n"})
    marker = gap(mem, git_repo, files=hgit.commit_blobs(git_repo, tip), start=start)
    (git_repo / "src/auth.py").write_text("new uncommitted\n")
    updated = hgit.blob_hashes(git_repo, ["src/auth.py"])
    original = hgit.tree_blobs
    def change(repo, commit):
        data = json.loads(marker.read_text())
        data["files"] = updated
        marker.write_text(json.dumps(data))
        return original(repo, commit)
    monkeypatch.setattr(hgit, "tree_blobs", change)
    agent_does()
    assert sync_now() == 0
    assert marker.exists()
    assert json.loads(marker.read_text())["files"] == updated
    assert items(mem)[0]["kind"] == "unnoted"


def test_prior_folder_dismissal_cannot_silently_clear_new_session_work(
        mem, git_repo, agent_does):
    commit(git_repo, {"src/newfeature.py": "first\n"})
    agent_does()
    assert sync_now() == 0
    assert main(["review", "done", items(mem)[0]["id"]]) == 0
    start = hgit.head(git_repo)
    tip = commit(git_repo, {"src/newfeature.py": "different work\n"})
    marker = gap(mem, git_repo, files=hgit.commit_blobs(git_repo, tip), start=start)
    assert sync_now() == 0
    assert marker.exists()
    [item] = items(mem)
    assert item["kind"] == "unnoted" and item["files"] == ["src/newfeature.py"]


@pytest.mark.parametrize("note_second_version", [False, True])
def test_old_note_cannot_cover_revert_after_docs_changed(
        mem, git_repo, agent_does, fake_claude, note_second_version):
    (git_repo / "src/auth.py").write_text("A\n")
    captured_note(mem, files=hgit.blob_hashes(git_repo, ["src/auth.py"]))
    commit(git_repo, {"src/auth.py": "A\n"})
    agent_does(edit("features/auth/overview.md", "Docs A"))
    assert sync_now() == 0
    (git_repo / "src/auth.py").write_text("B\n")
    if note_second_version:
        captured_note(mem, files=hgit.blob_hashes(git_repo, ["src/auth.py"]))
    commit(git_repo, {"src/auth.py": "B\n"})
    agent_does(edit("features/auth/overview.md", "Docs B"))
    assert sync_now() == 0
    before = len(catch_up_calls(fake_claude))
    revert = commit(git_repo, {"src/auth.py": "A\n"}, "revert to old noted bytes")
    assert safety.unexplained(project(mem, git_repo), [revert]) == [(revert, ["src/auth.py"])]
    agent_does(edit("features/auth/overview.md", "Docs A again"))
    assert sync_now() == 0
    assert len(catch_up_calls(fake_claude)) == before + 1
    assert (mem / "features/auth/overview.md").read_text() == "Docs A again"


def test_idle_or_unrelated_git_work_does_not_consume_uncommitted_note(
        mem, git_repo, agent_does, fake_claude):
    (git_repo / "src/auth.py").write_text("noted before commit\n")
    captured_note(mem, files=hgit.blob_hashes(git_repo, ["src/auth.py"]))
    agent_does()
    assert sync_now() == 0  # archives the note with no new Git transition
    assert meta(mem)["git_note_sequences"] == {}
    commit(git_repo, {"src/reports.py": "unrelated\n"})
    assert sync_now() == 0
    assert "src/auth.py" not in meta(mem)["git_note_sequences"]
    commit(git_repo, {"src/auth.py": "noted before commit\n"})
    assert sync_now() == 0
    assert catch_up_calls(fake_claude) == []


def test_exact_old_commit_claim_does_not_cover_later_same_byte_commit(
        mem, git_repo, agent_does, fake_claude):
    first = commit(git_repo, {"src/auth.py": "A\n"})
    captured_note(mem, commits={first: hgit.commit_blobs(git_repo, first)})
    agent_does()
    assert sync_now() == 0
    assert catch_up_calls(fake_claude) == []
    commit(git_repo, {"src/auth.py": "B\n"})
    assert sync_now() == 0
    revert = commit(git_repo, {"src/auth.py": "A\n"})
    assert safety.unexplained(project(mem, git_repo), [revert]) == [(revert, ["src/auth.py"])]


@pytest.mark.parametrize("old_receipt", [False, True])
@pytest.mark.parametrize("uncertain", [False, True])
def test_uncommitted_revert_after_newer_note_is_not_closed_by_old_git_or_receipt(
        mem, git_repo, agent_does, old_receipt, uncertain):
    start = hgit.head(git_repo)
    first = commit(git_repo, {"src/auth.py": "A\n"})
    if old_receipt:
        gap(mem, git_repo, name="old-session.json", files=hgit.commit_blobs(git_repo, first), start=start)
    agent_does(edit("features/auth/overview.md", "Docs A"))
    assert sync_now() == 0
    (git_repo / "src/auth.py").write_text("B\n")
    captured_note(mem, files=hgit.blob_hashes(git_repo, ["src/auth.py"]),
                  uncertain=["src/auth.py"] if uncertain else [])
    agent_does(edit("features/auth/overview.md", "Docs B"))
    assert sync_now() == 0
    (git_repo / "src/auth.py").write_text("A\n")
    # The long session began before A was committed, so its interval includes
    # old A. That old event still cannot certify the newer reversal after B.
    marker = gap(mem, git_repo, name="new-session.json", files=hgit.blob_hashes(git_repo, ["src/auth.py"]),
                 start=start)
    assert sync_now() == 0
    assert marker.exists()
    assert (mem / "features/auth/overview.md").read_text() == "Docs B"
    assert any(i["kind"] == "unnoted" and i["path"] == marker.name for i in items(mem))
    captured_note(mem, files=hgit.blob_hashes(git_repo, ["src/auth.py"]))
    agent_does(edit("features/auth/overview.md", "Docs A again"))
    assert sync_now() == 0
    assert not marker.exists()
    assert resolved(mem, marker)["accounted_files"]["src/auth.py"]["via"] == "note"


def test_uncommitted_return_to_earlier_session_commit_requires_later_recovery(
        mem, git_repo, agent_does):
    start = hgit.head(git_repo)
    commit(git_repo, {"src/auth.py": "A\n"})
    commit(git_repo, {"src/auth.py": "B\n"})
    (git_repo / "src/auth.py").write_text("A\n")
    marker = gap(mem, git_repo, files=hgit.blob_hashes(git_repo, ["src/auth.py"]), start=start)
    agent_does()
    assert sync_now() == 0
    assert marker.exists()  # earlier A is before the marker's end_head B
    commit(git_repo, {"src/auth.py": "A\n"})
    assert sync_now() == 0
    assert not marker.exists()


def test_fresh_note_can_cover_a_return_to_previously_documented_bytes(
        mem, git_repo, agent_does, fake_claude):
    (git_repo / "src/auth.py").write_text("A\n")
    captured_note(mem, files=hgit.blob_hashes(git_repo, ["src/auth.py"]))
    commit(git_repo, {"src/auth.py": "A\n"})
    agent_does()
    assert sync_now() == 0
    commit(git_repo, {"src/auth.py": "B\n"})
    assert sync_now() == 0
    before = len(catch_up_calls(fake_claude))
    (git_repo / "src/auth.py").write_text("A\n")
    captured_note(mem, files=hgit.blob_hashes(git_repo, ["src/auth.py"]))
    commit(git_repo, {"src/auth.py": "A\n"})
    assert sync_now() == 0
    assert len(catch_up_calls(fake_claude)) == before
    assert meta(mem)["git_note_sequences"]["src/auth.py"] == 2


def test_history_reset_republishes_old_noted_commit_after_newer_docs(
        mem, git_repo, agent_does, monkeypatch):
    first = commit(git_repo, {"src/auth.py": "A\n"})
    captured_note(mem, commits={first: hgit.commit_blobs(git_repo, first)})
    agent_does(edit("features/auth/overview.md", "Docs A"))
    assert sync_now() == 0
    commit(git_repo, {"src/auth.py": "B\n"})
    agent_does(edit("features/auth/overview.md", "Docs B"))
    assert sync_now() == 0
    git(git_repo, "checkout", "-qb", "rewound", first)
    git(git_repo, "branch", "-f", "main", first)
    git(git_repo, "checkout", "-q", "main")
    monkeypatch.setattr(safety, "BATCH", 1)
    monkeypatch.setattr(safety, "MAX_BATCHES", 10)
    def update_from_snapshot(prompt, **kwargs):
        content = (kwargs["source_root"] / "src/auth.py").read_text().strip()
        (mem / "features/auth/overview.md").write_text(f"Docs {content}")
        return agent.AgentResult(ok=True)
    monkeypatch.setattr(safety.agent, "run", update_from_snapshot)
    assert sync_now() == 0
    assert meta(mem)["last_synced_commit"] == first
    assert (mem / "features/auth/overview.md").read_text() == "Docs A"
