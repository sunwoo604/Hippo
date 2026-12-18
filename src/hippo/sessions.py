"""Session capture state. Callers hold the project's write lock for mutations.

The baseline is the dirty content already present when a session starts. It is
not evidence that any task was recorded. Capture IDs distinguish cleared/reused
session IDs, and recorded coverage lives in notes rather than in this state.
"""

import json
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from hippo import git, paths
from hippo.errors import HippoError
from hippo.fsutil import atomic_write_text
from hippo.project import Project

STALE_SECONDS = 2 * 24 * 3600


def session_filename(session_id: str) -> str:
    """Session IDs are opaque filename components, not necessarily UUIDs."""
    if (not isinstance(session_id, str) or not session_id or session_id in (".", "..")
            or any(c in session_id for c in "/\\")
            or any(ord(c) < 32 for c in session_id)):
        raise HippoError("invalid session ID: expected a single filename component")
    return f"{session_id}.json"


def state_file(p: Project, session_id: str) -> Path:
    return paths.validate_managed(paths.root() / "state" / p.uuid / session_filename(session_id))


def save_state(p: Project, session_id: str, state: dict) -> None:
    atomic_write_text(state_file(p, session_id), json.dumps(state, indent=2) + "\n")


def load_state(p: Project, session_id: str) -> dict | None:
    """Read state, persisting a conservative legacy upgrade under the caller's lock."""
    f = state_file(p, session_id)
    if not f.exists():
        return None
    state = json.loads(f.read_text())
    if not isinstance(state, dict):
        raise HippoError(f"invalid session state: {f}")
    if "capture_id" not in state:
        # Old fingerprints cannot identify which files a note covered. Keep the
        # original range but assume no known baseline/acknowledgement for it.
        state = {"version": 1, "capture_id": str(uuid4()),
                 "started_at": state.get("started_at") or datetime.now().isoformat(timespec="seconds"),
                 "start_head": state.get("start_head"), "baseline": {}, "reminded_content": {},
                 "legacy_baseline_unknown": True}
        save_state(p, session_id, state)
    paths.validate_uuid(state["capture_id"])
    if not isinstance(state.get("baseline"), dict) or not isinstance(state.get("reminded_content"), dict):
        raise HippoError(f"invalid session capture state: {f}")
    return state


def changed_content(p: Project, state: dict) -> dict[str, str]:
    """Current file versions differing from the starting HEAD, plus untracked files."""
    start = state.get("start_head")
    tracked = git.diff_files(p.repo, start) if start else git.tracked_files(p.repo)
    return git.blob_hashes(p.repo, tracked + git.untracked_files(p.repo))


def new_state(p: Project) -> dict:
    state = {"version": 1, "capture_id": str(uuid4()),
             "started_at": datetime.now().isoformat(timespec="seconds"),
             "start_head": git.head(p.repo), "reminded_content": {}}
    state["baseline"] = changed_content(p, state)
    return state


def pending_content(p: Project, state: dict) -> dict[str, str]:
    """Changes relative to the start snapshot, before subtracting note evidence.

    A preexisting dirty file or documented file reverted to HEAD disappears
    from Git's diff. Revisit both so a reversal after a note stays detectable.
    """
    from hippo import capture

    baseline = state["baseline"]
    content = changed_content(p, state)
    changed = set(content)
    documented = capture.run_content(p.dir, state["capture_id"])
    content.update(git.blob_hashes(p.repo, (baseline.keys() | documented.keys()) - content.keys()))
    return {path: blob for path, blob in content.items()
            if ((path in changed or path in baseline) and baseline.get(path) != blob)
            or (path in documented and blob not in documented[path])}


def active_states(p: Project) -> list[tuple[str, dict]]:
    """Other live capture generations; expired state is neither loaded nor upgraded."""
    folder = paths.validate_managed(paths.root() / "state" / p.uuid, recursive=True)
    cutoff = time.time() - STALE_SECONDS
    found = []
    for f in sorted(folder.glob("*.json")):
        if f.stat().st_mtime < cutoff:
            continue
        state = load_state(p, f.stem)
        if state is not None and not state.get("ended_at"):
            found.append((f.stem, state))
    return found
