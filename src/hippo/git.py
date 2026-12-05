"""Read-only Git operations, with explicit failures and lossless path handling.

Git's ordinary output is text, but paths are byte strings delimited by NUL.
Keep subprocess output as bytes until the operation decides how to decode it.
"""

import os
import re
import stat
import subprocess
from pathlib import Path
from typing import Iterable

from hippo.errors import HippoError


TIMEOUT = 60
HASH_ARG_BYTES = 16_384


class GitError(HippoError):
    """An operation failed; callers must not turn it into an empty change set."""

    def __init__(self, cwd: Path, args: tuple[str, ...], *, returncode: int | None = None,
                 stderr: bytes = b"", detail: str = ""):
        self.cwd = cwd
        self.command = ("git", *args)
        self.returncode = returncode
        self.stderr = stderr
        reason = detail or stderr.decode("utf-8", errors="replace").strip()
        reason = reason or f"exit status {returncode}"
        super().__init__(f"git {args[0] if args else ''} failed in {cwd}: {reason}")


def run(repo: Path, *args: str, input: bytes | None = None,
        ok_codes: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess[bytes]:
    """Run Git without a shell. Only the caller's explicit exit codes are accepted."""
    kwargs = {"input": input} if input is not None else {"stdin": subprocess.DEVNULL}
    try:
        result = subprocess.run(
            ["git", *args], cwd=repo, capture_output=True, timeout=TIMEOUT,
            env={**os.environ, "LC_ALL": "C", "GIT_OPTIONAL_LOCKS": "0"}, **kwargs,
        )
    except subprocess.TimeoutExpired as e:
        raise GitError(repo, args, detail=f"timed out after {TIMEOUT} seconds") from e
    except OSError as e:
        raise GitError(repo, args, detail=str(e)) from e
    if result.returncode not in ok_codes:
        raise GitError(repo, args, returncode=result.returncode, stderr=result.stderr)
    return result


def text(repo: Path, *args: str) -> str:
    """Text output, without the final newline. Do not use this for filename lists."""
    return run(repo, *args).stdout.decode("utf-8", errors="replace").removesuffix("\n")


def _optional(repo: Path, *args: str) -> str | None:
    """For quiet Git probes only: exit 1 with no diagnostic means absent."""
    result = run(repo, *args, ok_codes=(0, 1))
    if result.returncode == 1:
        if result.stderr:
            raise GitError(repo, args, returncode=1, stderr=result.stderr)
        return None
    return os.fsdecode(result.stdout).removesuffix("\n") or None


def toplevel(cwd: Path) -> Path:
    try:
        root = os.fsdecode(run(cwd, "rev-parse", "--show-toplevel").stdout).removesuffix("\n")
    except GitError as e:
        if e.returncode == 128 and b"not a git repository" in e.stderr:
            raise HippoError(
                f"not inside a git repository: {cwd}",
                next_steps=["cd into your project's folder (or run `git init` there first).",
                            "Then run `hippo link` again."],
            ) from None
        raise
    if not root:
        raise GitError(cwd, ("rev-parse",), detail="no repository root was returned")
    return Path(root).resolve()


def default_branch(repo: Path) -> str:
    """origin's HEAD if known, else main, else master, else the current branch."""
    remote_head = _optional(repo, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    if remote_head:
        return remote_head.removeprefix("origin/")
    for name in ("main", "master"):
        if commit_of(repo, f"refs/heads/{name}") is not None:
            return name
    # Unborn HEAD (no commits yet) still has a symbolic branch name.
    return _optional(repo, "symbolic-ref", "--quiet", "--short", "HEAD") or "main"


def commit_of(repo: Path, ref: str) -> str | None:
    commit = _optional(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}")
    if commit is None:
        # --quiet also suppresses the missing-object error for a broken branch.
        # Distinguish that from an absent ref (including an unborn HEAD) or a
        # literal commit ID that is no longer available after history cleanup.
        named_ref = _optional(repo, "rev-parse", "--verify", "--quiet", "--symbolic-full-name",
                              "--end-of-options", ref)
        if named_ref:
            run(repo, "show-ref", "--verify", "--quiet", named_ref)
            if named_ref == "HEAD" or named_ref.startswith(("refs/heads/", "refs/remotes/")):
                raise GitError(repo, ("rev-parse",), detail=f"{named_ref} does not point to a commit")
    return commit


def head(repo: Path) -> str | None:
    """Current commit, or None for an unborn HEAD."""
    return commit_of(repo, "HEAD")


def short_commit(repo: Path, ref: str) -> str | None:
    commit = commit_of(repo, ref)
    return text(repo, "rev-parse", "--short=7", "--verify", "--end-of-options", commit) if commit else None


def author(repo: Path) -> str:
    """Git's author identity, including GIT_AUTHOR_NAME when set."""
    try:
        return text(repo, "var", "GIT_AUTHOR_IDENT").partition(" <")[0].strip() or "unknown"
    except GitError as e:
        # A note can precede the user's first commit or identity configuration.
        # Preserve its existing unknown-author fallback for this specific case.
        if e.returncode == 128 and e.stderr.startswith(b"Author identity unknown\n"):
            return "unknown"
        raise


def remote_url(repo: Path) -> str | None:
    # get-url's error for a missing remote is not a general "absence" status.
    # Establish absence separately so configuration/read failures still surface.
    if "origin" not in lines(repo, "remote"):
        return None
    return text(repo, "remote", "get-url", "origin")


def is_ignored(repo: Path, path: str) -> bool:
    return run(repo, "check-ignore", "--quiet", "--", path, ok_codes=(0, 1)).returncode == 0


def normalize_remote(url: str) -> str:
    """Make SSH and HTTPS spellings of one repo compare equal.

    git@github.com:me/app.git, https://github.com/me/app, ssh://git@github.com/me/app.git
    all become github.com/me/app.
    """
    u = url.strip()
    u = re.sub(r"^[a-z+]+://", "", u)          # scheme
    u = re.sub(r"^[^@/]+@", "", u)              # user@
    u = re.sub(r"^([^/:]+):(?!\d+/)", r"\1/", u)  # scp-style host:path (not host:port)
    u = re.sub(r"\.git/?$", "", u.rstrip("/"))
    return u.lower()


# --- content and history (used by patch notes, hooks and the safety net) -------

DELETED = "0" * 40  # stands in for "this file doesn't exist" in blob maps
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def lines(repo: Path, *args: str) -> list[str]:
    """Nonempty text lines; an unsuccessful command raises GitError."""
    return [line for line in text(repo, *args).splitlines() if line]


def path_list(repo: Path, *args: str) -> list[str]:
    """Decode a filename-only command whose arguments request NUL-delimited output."""
    output = run(repo, *args).stdout
    if not output:
        return []
    if not output.endswith(b"\0") or not all(output[:-1].split(b"\0")):
        raise GitError(repo, args, detail="expected NUL-delimited filenames")
    return [os.fsdecode(path) for path in output[:-1].split(b"\0")]


def tracked_files(repo: Path) -> list[str]:
    return path_list(repo, "ls-files", "-z", "--cached")


def untracked_files(repo: Path) -> list[str]:
    return path_list(repo, "ls-files", "-z", "--others", "--exclude-standard")


def diff_files(repo: Path, *revisions: str, cached: bool = False) -> list[str]:
    """Files changed in a working-tree/index diff or between explicit revisions."""
    # A user-supplied leading '-' cannot become an option.
    # A range expression remains a Git revision expression, not a filesystem path.
    resolved = []
    for revision in revisions:
        if revision.startswith("-"):
            raise HippoError(f"invalid Git revision: {revision!r}")
        resolved.append(revision)
    return path_list(repo, "diff", "--name-only", "-z", "--no-ext-diff",
                     *(["--cached"] if cached else []), *resolved, "--")


def changed_files(repo: Path, commits: Iterable[str] = ()) -> set[str]:
    """Files in the named commits, current uncommitted changes and untracked files."""
    files = set()
    for commit in commits:
        resolved = commit_of(repo, commit)
        if resolved is None:
            raise HippoError(f"not a commit in this repository: {commit!r}")
        # Keep git show's combined-merge behavior for explicit --commit notes.
        # diff-tree without a merge mode silently returns no paths for a merge.
        files.update(path_list(repo, "show", "--name-only", "--format=", "-z",
                               "--no-renames", "--no-ext-diff", resolved, "--"))
    if head(repo) is None:
        files.update(diff_files(repo))
        files.update(diff_files(repo, cached=True))
    else:
        files.update(diff_files(repo, "HEAD"))
    return files | set(untracked_files(repo))


def _hash_batches(paths: Iterable[str]):
    batch, size = [], 0
    for path in paths:
        # Account for each encoded argument, its terminator and an argv pointer.
        cost = len(os.fsencode(path)) + 9
        if batch and size + cost > HASH_ARG_BYTES:
            yield batch
            batch, size = [], 0
        batch.append(path)
        size += cost
    if batch:
        yield batch


def blob_hashes(repo: Path, rel_paths) -> dict[str, str]:
    """Git blob id of each file as it is now in the working tree (DELETED if gone)."""
    present, out = [], {}
    root = repo.resolve()
    for path in sorted(set(rel_paths)):
        rel = Path(path)
        if not path or rel.is_absolute() or ".." in rel.parts or "\0" in path:
            raise HippoError(f"cannot hash a path outside the repository: {path!r}")
        file = repo / rel
        if not file.parent.resolve().is_relative_to(root):
            raise HippoError(f"cannot hash a path outside the repository: {path!r}")
        try:
            mode = file.lstat().st_mode
            if stat.S_ISLNK(mode):
                # Git stores the link text, not the target file's content. This also
                # handles dangling links without reading outside the repository.
                out[path] = text_hash(repo, os.fsencode(os.readlink(file)))
            elif stat.S_ISREG(mode):
                present.append(path)
            else:
                out[path] = DELETED
        except FileNotFoundError:
            out[path] = DELETED
        except OSError as e:
            raise HippoError(f"cannot read {file}: {e}") from e
    for batch in _hash_batches(present):
        # --stdin-paths is line-oriented. Real argv preserves tabs/newlines and
        # -- protects leading hyphens; Git still applies the path's clean filters.
        result = run(repo, "hash-object", "--", *batch)
        hashes = result.stdout.splitlines()
        if len(hashes) != len(batch) or any(not re.fullmatch(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})", h)
                                          for h in hashes):
            raise GitError(repo, ("hash-object",), detail="incomplete or invalid blob hash output")
        out.update(zip(batch, (h.decode("ascii") for h in hashes)))
    return out


def text_hash(repo: Path, content: bytes) -> str:
    """Hash literal blob content without following paths or applying clean filters."""
    result = run(repo, "hash-object", "--stdin", "--no-filters", input=content)
    value = result.stdout.removesuffix(b"\n")
    if not re.fullmatch(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})", value):
        raise GitError(repo, ("hash-object",), detail="invalid blob hash output")
    return value.decode("ascii")


def commit_blobs(repo: Path, commit: str) -> dict[str, str]:
    """Files changed from the first parent -> resulting blob (DELETED for removals).

    A merge's first-parent diff includes the changes arriving on the branch,
    including conflict resolutions that do not occur in either parent.
    """
    resolved = commit_of(repo, commit)
    if resolved is None:
        raise HippoError(f"not a commit in this repository: {commit!r}")
    r = run(repo, "diff-tree", "-r", "-z", "--no-renames", "--no-commit-id", "--root",
            "-m", "--first-parent", resolved, "--")
    if not r.stdout:
        return {}
    parts = r.stdout.split(b"\0")
    if parts[-1] != b"" or len(parts) % 2 != 1:
        raise GitError(repo, ("diff-tree",), detail="invalid NUL-delimited diff output")
    out = {}
    for meta, path in zip(parts[:-1:2], parts[1::2]):
        fields = meta.split()
        if (len(fields) != 5 or not fields[0].startswith(b":") or not path
                or not re.fullmatch(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})", fields[3])):
            raise GitError(repo, ("diff-tree",), detail="invalid raw diff entry")
        out[os.fsdecode(path)] = DELETED if not fields[3].strip(b"0") else fields[3].decode("ascii")
    return out


def is_ancestor(repo: Path, old: str, new: str) -> bool:
    return run(repo, "merge-base", "--is-ancestor", "--", old, new, ok_codes=(0, 1)).returncode == 0


def branch_tip(repo: Path, branch: str) -> str | None:
    """Local branch or origin's copy, whichever is further ahead (local if they diverged)."""
    local = commit_of(repo, f"refs/heads/{branch}")
    remote = commit_of(repo, f"refs/remotes/origin/{branch}")
    if local and remote and local != remote and is_ancestor(repo, local, remote):
        return remote
    return local or remote


def tree_files(repo: Path, commit: str) -> list[str]:
    resolved = commit_of(repo, commit)
    if resolved is None:
        raise HippoError(f"not a commit in this repository: {commit!r}")
    return path_list(repo, "ls-tree", "-r", "-z", "--name-only", "--full-tree", resolved, "--")


def tree_blobs(repo: Path, commit: str) -> dict[str, str]:
    """Paths and object IDs at a committed tree, preserving arbitrary filenames."""
    resolved = commit_of(repo, commit)
    if resolved is None:
        raise HippoError(f"not a commit in this repository: {commit!r}")
    output = run(repo, "ls-tree", "-r", "-z", "--full-tree", resolved, "--").stdout
    if output and not output.endswith(b"\0"):
        raise GitError(repo, ("ls-tree",), detail="invalid NUL-delimited tree output")
    out = {}
    for entry in output.split(b"\0")[:-1]:
        info, sep, path = entry.partition(b"\t")
        fields = info.split()
        if (not sep or not path or len(fields) != 3
                or not re.fullmatch(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})", fields[2])):
            raise GitError(repo, ("ls-tree",), detail="invalid tree entry")
        out[os.fsdecode(path)] = fields[2].decode("ascii")
    return out
