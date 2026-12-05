"""Validated, immutable coverage evidence stored in each patch note.

Legacy notes remain readable but have no inferred session or file coverage.
The old noted-files.json index was repo-wide, so it cannot certify scoped work.
Readers that can race archival hold the project's short write lock.
"""

import os
import re
from uuid import uuid4
from pathlib import Path, PurePosixPath

from hippo import git, paths
from hippo.errors import HippoError
from hippo.memory import frontmatter

VERSION = 1
OBJECT_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


def file_path(value: str) -> str:
    """A literal repository-relative file, never a directory or traversal."""
    if not isinstance(value, str) or not value or "\0" in value:
        raise HippoError("--file needs a repository-relative filename")
    p = PurePosixPath(value)
    if p.is_absolute() or ".." in p.parts or not p.parts or value.endswith("/"):
        raise HippoError(f"invalid coverage filename: {value!r}; use a repository-relative file")
    return p.as_posix()


def _blobs(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    for path, blob in value.items():
        if file_path(path) != path or not isinstance(blob, str) or not OBJECT_ID.fullmatch(blob):
            return False
    return True


def validate(record: object) -> dict:
    if (not isinstance(record, dict) or type(record.get("version")) is not int
            or record.get("version") != VERSION):
        raise HippoError("unsupported or malformed patch capture metadata")
    paths.validate_uuid(record.get("note_id"))
    if "sequence" in record and (type(record["sequence"]) is not int or record["sequence"] < 1):
        raise HippoError("invalid patch capture sequence")
    sid, run = record.get("session_id"), record.get("session_run")
    if sid is not None:
        from hippo.sessions import session_filename
        session_filename(sid)
        paths.validate_uuid(run)
    elif run is not None:
        raise HippoError("patch capture has a session generation without a session ID")
    if not _blobs(record.get("files")):
        raise HippoError("invalid file versions in patch capture metadata")
    commits = record.get("commits")
    if not isinstance(commits, dict) or any(
            not isinstance(c, str) or not OBJECT_ID.fullmatch(c) or not _blobs(blobs)
            for c, blobs in commits.items()):
        raise HippoError("invalid commit versions in patch capture metadata")
    uncertain = record.get("uncertain_files")
    known = set(record["files"]) | {p for blobs in commits.values() for p in blobs}
    if (not isinstance(uncertain, list) or any(not isinstance(p, str) or p not in known
                                               for p in uncertain)):
        raise HippoError("invalid uncertain files in patch capture metadata")
    return record


def records(memory_dir: Path) -> list[dict]:
    """Read evidence from both active and consolidated notes, once per note ID."""
    found, order, sequences = {}, {}, {}
    for folder in (memory_dir / "patches", memory_dir / "archive" / "patches"):
        paths.validate_managed(folder, recursive=True)
        for note in sorted(folder.glob("*.md")):
            try:
                meta = frontmatter(note.read_text())
            except (OSError, UnicodeError) as e:
                raise HippoError(f"cannot read patch evidence {note}: {e}") from e
            if "capture" not in meta:
                continue
            try:
                record = validate(meta["capture"])
            except HippoError as e:
                raise HippoError(f"invalid patch evidence in {note}: {e}") from e
            identity = record["note_id"]
            if identity in found and found[identity] != record:
                raise HippoError(f"conflicting capture evidence for note {identity}")
            sequence = record.get("sequence")
            if sequence is not None:
                if sequence in sequences and sequences[sequence] != identity:
                    raise HippoError(f"duplicate patch capture sequence {sequence}")
                sequences[sequence] = identity
            found[identity] = record
            order[identity] = (record.get("sequence", 0), str(meta.get("created_at", "")), note.name)
    return [found[identity] for identity in sorted(found, key=order.get)]


def _include(out: dict[str, set[str]], record: dict, *, commits: bool) -> None:
    uncertain = set(record["uncertain_files"])
    maps = [record["files"]]
    if commits:
        maps.extend(record["commits"].values())
    for blobs in maps:
        for path, blob in blobs.items():
            if path not in uncertain:
                out.setdefault(path, set()).add(blob)


def covered_content(memory_dir: Path) -> dict[str, set[str]]:
    """Exact versions explicitly claimed by scoped notes, for Git catch-up."""
    out = {}
    for record in records(memory_dir):
        _include(out, record, commits=True)
    return out


def session_content(memory_dir: Path, session_id: str, session_run: str) -> dict[str, set[str]]:
    """Latest current-work claims; an old version cannot acknowledge a reversal."""
    out = {}
    for record in records(memory_dir):
        if record.get("session_id") == session_id and record.get("session_run") == session_run:
            for path, blob in record["files"].items():
                out[path] = {blob} if path not in record["uncertain_files"] else set()
    return out


def run_content(memory_dir: Path, session_run: str) -> dict[str, set[str]]:
    """Latest claimed snapshots, including uncertain ones, for detecting reversals.

    This is observation history, NOT permission to acknowledge recorded work.
    Only session_content filters claims eligible for acknowledgement.
    """
    out = {}
    for record in records(memory_dir):
        if record.get("session_run") == session_run:
            out.update({path: {blob} for path, blob in record["files"].items()})
    return out


def _commit_versions(repo: Path, commit: str, selected: set[str]) -> dict[str, str]:
    """Exact post-commit content for declared files, including resolved merges."""
    changed = set(git.path_list(repo, "show", "--format=", "--name-only", "-z",
                                "--no-renames", "--no-ext-diff", commit, "--")) & selected
    if not changed:
        return {}
    out = {p: git.DELETED for p in changed}
    result = git.run(repo, "ls-tree", "-r", "-z", "--full-tree", commit, "--").stdout
    if result and not result.endswith(b"\0"):
        raise git.GitError(repo, ("ls-tree",), detail="invalid NUL-delimited tree output")
    for entry in result.split(b"\0"):
        if not entry:
            continue
        header, separator, raw_path = entry.partition(b"\t")
        fields = header.split()
        if not separator or len(fields) != 3:
            raise git.GitError(repo, ("ls-tree",), detail="invalid tree entry")
        path = os.fsdecode(raw_path)
        if path in changed:
            blob = fields[2].decode("ascii")
            if not OBJECT_ID.fullmatch(blob):
                raise git.GitError(repo, ("ls-tree",), detail="invalid object ID")
            out[path] = blob
    return out


def prepare(p, selected_files: list[str], commits: list[str], session_id: str | None,
            session_run: str | None = None) -> tuple[dict, set[str]]:
    """Build one immutable claim before publishing a note; caller holds the lock."""
    from hippo import sessions

    selected = {file_path(path) for path in selected_files}
    state = None
    if session_run is not None and session_id is None:
        raise HippoError("--session-run requires --session")
    if session_id is not None:
        sessions.session_filename(session_id)
        state = sessions.load_state(p, session_id)
        if state is None:
            raise HippoError(f"no active Hippo state for session {session_id!r}; resume the session "
                             "or omit --session when writing a manual note")
        if session_run is not None and session_run != state["capture_id"]:
            raise HippoError("this note command belongs to an earlier session generation; "
                             "use the command supplied by the current Hippo session context")

    # Unscoped notes are still valid prose, but cannot certify a whole dirty tree.
    current = git.changed_files(p.repo)
    pending = sessions.pending_content(p, state) if state is not None else {}
    current |= set(pending)
    commit_versions = {}
    for value in commits:
        commit = git.commit_of(p.repo, value)
        if commit is None:
            raise HippoError(f"commit is no longer available: {value}")
        versions = _commit_versions(p.repo, commit, selected)
        if versions:
            commit_versions[commit] = versions
    touched = current | {f for blobs in commit_versions.values() for f in blobs}
    missing = selected - touched
    if missing:
        raise HippoError("declared files have no detected changes: "
                         + ", ".join(repr(p) for p in sorted(missing)),
                         next_steps=["Use --commit for already committed work, or remove files "
                                     "this note does not document."])
    files = git.blob_hashes(p.repo, sorted(selected & current))
    uncertain = set()
    if state is not None:
        # Baseline dirty content predates this session. Concurrent sessions share
        # a checkout, so an observed blob alone cannot identify edit ownership.
        uncertain.update(selected & set(state["baseline"]))
        if state.get("legacy_baseline_unknown"):
            uncertain.update(selected)
        for other_id, other in sessions.active_states(p):
            if other_id != session_id:
                uncertain.update(selected & set(sessions.pending_content(p, other)))
    record = {
        "version": VERSION,
        "note_id": str(uuid4()),
        "sequence": max((r.get("sequence", 0) for r in records(p.dir)), default=0) + 1,
        "session_id": session_id,
        "session_run": state["capture_id"] if state is not None else None,
        "files": files,
        "commits": commit_versions,
        "uncertain_files": sorted(uncertain),
    }
    validate(record)
    return record, touched
