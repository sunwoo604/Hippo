import errno
import os
import subprocess
import sys

import pytest

from hippo import git
from hippo.errors import HippoError
from tests.conftest import git as command


def staged_blobs(repo):
    entries = subprocess.run(["git", "ls-files", "--stage", "-z"], cwd=repo,
                             capture_output=True, check=True).stdout
    return {os.fsdecode(path): meta.split()[1].decode("ascii")
            for entry in entries.split(b"\0") if entry
            for meta, _, path in [entry.partition(b"\t")]}


def test_result_keeps_bytes_and_unexpected_status_is_an_error(git_repo):
    result = git.run(git_repo, "rev-parse", "HEAD")
    assert result.returncode == 0
    assert isinstance(result.stdout, bytes) and isinstance(result.stderr, bytes)
    assert result.stdout.decode().strip() == git.head(git_repo)
    with pytest.raises(git.GitError) as caught:
        git.lines(git_repo, "log", "not-a-revision", "--")
    assert caught.value.returncode == 128
    assert caught.value.stderr
    assert caught.value.command[:2] == ("git", "log")


@pytest.mark.parametrize("failure", [FileNotFoundError("missing git"),
                                     subprocess.TimeoutExpired(["git"], 60)])
def test_process_failures_are_user_facing(git_repo, monkeypatch, failure):
    def fail(*args, **kwargs):
        raise failure
    monkeypatch.setattr(git.subprocess, "run", fail)
    with pytest.raises(git.GitError):
        git.head(git_repo)


def test_unborn_repository_and_no_origin_are_expected_absence(tmp_path):
    repo = tmp_path / "empty"
    repo.mkdir()
    command(repo, "init", "-q", "-b", "topic")
    assert git.head(repo) is None
    assert git.commit_of(repo, "HEAD") is None
    assert git.short_commit(repo, "HEAD") is None
    assert git.default_branch(repo) == "topic"
    assert git.branch_tip(repo, "topic") is None
    assert git.remote_url(repo) is None
    assert git.changed_files(repo) == set()
    (repo / "staged.txt").write_text("staged\n")
    command(repo, "add", "staged.txt")
    (repo / "untracked.txt").write_text("untracked\n")
    assert git.changed_files(repo) == {"staged.txt", "untracked.txt"}


def test_remote_url_and_symbolic_default_branch(git_repo):
    assert git.remote_url(git_repo) is None
    assert git.default_branch(git_repo) == "main"
    command(git_repo, "remote", "add", "origin", "ssh://example.invalid/app.git")
    command(git_repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    assert git.remote_url(git_repo) == "ssh://example.invalid/app.git"
    assert git.default_branch(git_repo) == "trunk"


def test_remote_lookup_failure_is_not_treated_as_absent(git_repo, monkeypatch):
    command(git_repo, "remote", "add", "origin", "ssh://example.invalid/app.git")
    original = git.subprocess.run
    def fail_lookup(args, **kwargs):
        if args[1:3] == ["remote", "get-url"]:
            return subprocess.CompletedProcess(args, 128, b"", b"cannot read configuration")
        return original(args, **kwargs)
    monkeypatch.setattr(git.subprocess, "run", fail_lookup)
    with pytest.raises(git.GitError):
        git.remote_url(git_repo)


@pytest.mark.parametrize("operation", [
    lambda repo: git.head(repo),
    lambda repo: git.default_branch(repo),
    lambda repo: git.remote_url(repo),
    lambda repo: git.is_ignored(repo, "file"),
    lambda repo: git.tracked_files(repo),
    lambda repo: git.diff_files(repo, "HEAD"),
    lambda repo: git.author(repo),
])
def test_corrupt_configuration_is_never_an_empty_result(git_repo, operation):
    (git_repo / ".git" / "config").write_text("[unfinished\n")
    with pytest.raises(git.GitError):
        operation(git_repo)


@pytest.mark.parametrize("target", ["missing-object", "blob"])
def test_broken_object_reference_is_not_an_unborn_head(git_repo, target):
    oid = "a" * 40 if target == "missing-object" else staged_blobs(git_repo)["README.md"]
    (git_repo / ".git" / "refs" / "heads" / "main").write_text(oid + "\n")
    with pytest.raises(git.GitError):
        git.head(git_repo)


def test_ancestry_false_and_invalid_revision_are_different(git_repo):
    first = git.head(git_repo)
    (git_repo / "README.md").write_text("second\n")
    command(git_repo, "commit", "-qam", "second")
    second = git.head(git_repo)
    assert git.is_ancestor(git_repo, first, second)
    assert not git.is_ancestor(git_repo, second, first)
    with pytest.raises(git.GitError):
        git.is_ancestor(git_repo, "deadbeef", second)
    with pytest.raises(git.GitError):
        git.is_ancestor(git_repo, first, "--help")


def test_missing_commit_is_optional_but_cannot_be_used_as_empty_history(git_repo):
    assert git.commit_of(git_repo, "does-not-exist") is None
    assert git.short_commit(git_repo, "--help") is None
    with pytest.raises(HippoError):
        git.commit_blobs(git_repo, "does-not-exist")
    with pytest.raises(HippoError):
        git.tree_files(git_repo, "does-not-exist")


def test_worktree_root_and_changes_are_independent(git_repo, tmp_path):
    worktree = tmp_path / "work tree\n"
    command(git_repo, "worktree", "add", "--detach", str(worktree), "HEAD")
    subdir = worktree / "nested"
    subdir.mkdir()
    (subdir / "new.txt").write_text("new\n")
    assert (worktree / ".git").is_file()
    assert git.toplevel(subdir) == worktree.resolve()
    assert git.head(worktree) == git.head(git_repo)
    assert git.untracked_files(worktree) == ["nested/new.txt"]
    assert git.untracked_files(git_repo) == []


def test_author_and_ignore_checks(git_repo, monkeypatch):
    monkeypatch.setenv("GIT_AUTHOR_NAME", "A Person")
    assert git.author(git_repo) == "A Person"
    (git_repo / ".gitignore").write_text("ignored\n")
    assert git.is_ignored(git_repo, "ignored")
    assert not git.is_ignored(git_repo, "-not-an-option")


def test_missing_author_configuration_keeps_unknown_author_fallback(git_repo, monkeypatch):
    monkeypatch.delenv("GIT_AUTHOR_NAME", raising=False)
    monkeypatch.delenv("GIT_AUTHOR_EMAIL", raising=False)
    command(git_repo, "config", "user.useConfigOnly", "true")
    assert git.author(git_repo) == "unknown"


ODD_PATHS = [
    "has space.txt", "tab\tname.txt", "new\nline.txt", '"quoted".txt',
    "-leading.txt", "日本語.txt", "trailing\n", "dir\nfolder/file\tname",
]


def test_paths_and_hashes_round_trip_without_line_splitting(git_repo):
    for i, path in enumerate(ODD_PATHS):
        file = git_repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"content {i}\n")
    assert set(git.untracked_files(git_repo)) == set(ODD_PATHS)
    working = git.blob_hashes(git_repo, ODD_PATHS)
    command(git_repo, "add", "--all", "--")
    assert set(ODD_PATHS) <= set(git.tracked_files(git_repo))
    assert {p: staged_blobs(git_repo)[p] for p in ODD_PATHS} == working
    command(git_repo, "commit", "-qm", "odd paths")
    commit = git.head(git_repo)
    assert git.commit_blobs(git_repo, commit) == working
    assert set(ODD_PATHS) <= set(git.tree_files(git_repo, commit))
    assert {p: git.tree_blobs(git_repo, commit)[p] for p in ODD_PATHS} == working
    for path in ODD_PATHS:
        (git_repo / path).write_text("new content\n")
    assert set(git.diff_files(git_repo, "HEAD")) == set(ODD_PATHS)
    assert git.changed_files(git_repo) == set(ODD_PATHS)


def test_raw_filename_bytes_round_trip_when_filesystem_supports_them(git_repo):
    path = os.fsdecode(b"raw-\xff.txt")
    try:
        (git_repo / path).write_bytes(b"raw filename\n")
    except UnicodeError:
        pytest.skip("filesystem requires Unicode filenames")
    except OSError as error:
        if error.errno == errno.EILSEQ:
            pytest.skip("filesystem requires Unicode filenames")
        if sys.platform == "darwin" and error.errno == errno.EPERM:
            # Distinguish the filename restriction from a non-writable test repo.
            control = git_repo / "valid-filename-probe.txt"
            control.write_bytes(b"probe")
            control.unlink()
            pytest.skip("this macOS environment rejects non-UTF-8 filenames")
        raise
    assert git.untracked_files(git_repo) == [path]
    hashes = git.blob_hashes(git_repo, [path])
    command(git_repo, "add", "--all", "--")
    assert staged_blobs(git_repo)[path] == hashes[path]


def test_filename_decoding_preserves_raw_bytes_without_filesystem_support(git_repo, monkeypatch):
    raw = b"raw-\xff\t\n.txt"
    monkeypatch.setattr(git, "run", lambda *a, **k: subprocess.CompletedProcess(
        ["git", "ls-files"], 0, raw + b"\0", b""))
    [path] = git.tracked_files(git_repo)
    assert os.fsencode(path) == raw


def test_deleted_and_renamed_paths_are_explicit(git_repo):
    command(git_repo, "config", "diff.renames", "true")
    command(git_repo, "mv", "--", "README.md", "renamed\nfile")
    command(git_repo, "commit", "-qm", "rename")
    blobs = git.commit_blobs(git_repo, "HEAD")
    assert blobs["README.md"] == git.DELETED
    assert blobs["renamed\nfile"] == staged_blobs(git_repo)["renamed\nfile"]
    assert git.blob_hashes(git_repo, ["README.md"]) == {"README.md": git.DELETED}


def test_explicit_merge_note_keeps_conflict_resolution_paths(git_repo):
    name = "resolved\t日本語\n.txt"
    file = git_repo / name
    file.write_text("base\n")
    command(git_repo, "add", "--", name)
    command(git_repo, "commit", "-qm", "base")
    command(git_repo, "checkout", "-qb", "side")
    file.write_text("side\n")
    command(git_repo, "commit", "-qam", "side")
    command(git_repo, "checkout", "-q", "main")
    file.write_text("main\n")
    command(git_repo, "commit", "-qam", "main")
    result = subprocess.run(["git", "merge", "side"], cwd=git_repo, capture_output=True)
    assert result.returncode == 1
    file.write_text("resolved\n")
    command(git_repo, "add", "--", name)
    command(git_repo, "commit", "-qm", "resolve conflict")
    assert git.changed_files(git_repo, ["HEAD"]) == {name}


def test_hashing_preserves_git_clean_filter_semantics(git_repo):
    (git_repo / ".gitattributes").write_text("*.txt text eol=lf\n")
    (git_repo / "windows.txt").write_bytes(b"one\r\ntwo\r\n")
    result = git.blob_hashes(git_repo, ["windows.txt"])
    command(git_repo, "add", "--", "windows.txt")
    assert result["windows.txt"] == staged_blobs(git_repo)["windows.txt"]
    assert result["windows.txt"] != git.text_hash(git_repo, b"one\r\ntwo\r\n")


def test_hashing_links_uses_link_text_not_targets(git_repo, tmp_path):
    target = tmp_path / "outside.txt"
    target.write_text("must not be hashed\n")
    (git_repo / "external-link").symlink_to(target)
    (git_repo / "dangling-link").symlink_to("missing-target")
    result = git.blob_hashes(git_repo, ["external-link", "dangling-link"])
    command(git_repo, "add", "--", "external-link", "dangling-link")
    assert result == {p: staged_blobs(git_repo)[p] for p in result}
    assert result["external-link"] != git.text_hash(git_repo, target.read_bytes())


@pytest.mark.parametrize("path", ["../outside", "/outside", "has\0null"])
def test_hashing_rejects_paths_outside_repository(git_repo, path):
    with pytest.raises(HippoError):
        git.blob_hashes(git_repo, [path])


def test_hashing_rejects_symlinked_parent_outside_repository(git_repo, tmp_path):
    (tmp_path / "outside.txt").write_text("outside\n")
    (git_repo / "linked-dir").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(HippoError):
        git.blob_hashes(git_repo, ["linked-dir/outside.txt"])


def test_hash_arguments_are_bounded_and_results_stay_associated(git_repo, monkeypatch):
    paths = [f"file-{n:03}.txt" for n in range(10)]
    for path in paths:
        (git_repo / path).write_text(path)
    original, calls = git.run, []
    def record(repo, *args, **kwargs):
        if args[0] == "hash-object":
            calls.append(args)
        return original(repo, *args, **kwargs)
    monkeypatch.setattr(git, "HASH_ARG_BYTES", 80)
    monkeypatch.setattr(git, "run", record)
    result = git.blob_hashes(git_repo, paths)
    assert len(calls) > 1
    assert all(args[:2] == ("hash-object", "--") for args in calls)
    assert all(sum(len(os.fsencode(p)) + 9 for p in args[2:]) <= 80 for args in calls)
    command(git_repo, "add", "--all", "--")
    assert result == {p: staged_blobs(git_repo)[p] for p in paths}


def test_incomplete_hash_output_fails_instead_of_returning_partial_map(git_repo, monkeypatch):
    (git_repo / "other.txt").write_text("other\n")
    monkeypatch.setattr(git, "run", lambda *a, **k: subprocess.CompletedProcess(
        ["git", "hash-object"], 0, b"a" * 40 + b"\n", b""))
    with pytest.raises(git.GitError, match="incomplete"):
        git.blob_hashes(git_repo, ["README.md", "other.txt"])


@pytest.mark.parametrize("output", [b"not nul terminated\n", b"\0", b"one\0\0"])
def test_malformed_filename_output_is_an_error(git_repo, monkeypatch, output):
    monkeypatch.setattr(git, "run", lambda *a, **k: subprocess.CompletedProcess(
        ["git", "ls-files"], 0, output, b""))
    with pytest.raises(git.GitError):
        git.tracked_files(git_repo)
