"""Small recovery record for one live-memory operation, not staged publication.

Ordinary failures roll back. An interrupted process leaves the record and its
backup for explicit `hippo sync --recover`; a new job must not blindly replay it.
The caller holds the long sync lock. Short locks protect notes and review edits.
"""

import hashlib
import json
import os
from datetime import date, datetime
from pathlib import Path

from hippo import capture, paths
from hippo.errors import HippoError
from hippo.fsutil import atomic_write_text, project_write_lock
from hippo.project import Project

FILE = "incomplete-sync.json"
PROGRESS = ("last_consolidated_at", "last_synced_commit", "last_synced_at", "git_note_sequences")


def read(p: Project) -> dict | None:
    f = paths.validate_managed(p.dir / FILE)
    if not f.exists():
        return None
    try:
        record = json.loads(f.read_text())
        if (record["version"] != 1 or record["uuid"] != p.uuid
                or record["kind"] not in ("notes", "catch-up", "reinit")):
            raise ValueError("unknown operation")
        backup = Path(record["backup"])
        prefix = "features-before-reinit-" if record["kind"] == "reinit" else "features-before-sync-"
        if (len(backup.parts) != 2 or backup.parts[0] != "archive"
                or not backup.name.startswith(prefix) or backup.name == prefix):
            raise ValueError("invalid backup location")
        paths.validate_managed(p.dir / backup, recursive=True)
        if not isinstance(record["notes"], dict) or not isinstance(record["progress"], dict):
            raise ValueError("invalid inputs")
        for name, digest in record["notes"].items():
            if (Path(name).name != name or not name.endswith(".md")
                    or not isinstance(digest, str) or len(digest) != 64
                    or set(digest) - set("0123456789abcdef")):
                raise ValueError("invalid note identity")
        if record["index"] is not None and not isinstance(record["index"], str):
            raise ValueError("invalid index backup")
        for key, value in record["progress"].items():
            if key not in PROGRESS:
                raise ValueError("invalid progress backup")
            if key == "git_note_sequences":
                if not isinstance(value, dict) or any(
                        capture.file_path(path) != path or type(seq) is not int or seq < 0
                        for path, seq in value.items()):
                    raise ValueError("invalid note progress backup")
            elif value is not None and not isinstance(value, str):
                raise ValueError("invalid progress backup")
        if not isinstance(record["review_additions"], list) or not isinstance(record["published_reviews"], list):
            raise ValueError("invalid review records")
        for addition in record["review_additions"]:
            if (not isinstance(addition, dict) or not isinstance(addition["detail"], str)
                    or (addition["feature"] is not None and not isinstance(addition["feature"], str))):
                raise ValueError("invalid deferred review")
        for item in record["published_reviews"]:
            if not isinstance(item, dict) or not isinstance(item["id"], str):
                raise ValueError("invalid published review")
        updates = record.get("review_updates", [])
        if not isinstance(updates, list):
            raise ValueError("invalid review changes")
        for change in updates:
            if not isinstance(change, dict) or not isinstance(change["id"], str):
                raise ValueError("invalid review change")
            for side in ("before", "after"):
                item = change[side]
                if item is not None and (not isinstance(item, dict) or item.get("id") != change["id"]):
                    raise ValueError("invalid review change identity")
        group = record.get("agent_group")
        if group is not None and (type(group) is not int or group <= 1):
            raise ValueError("invalid agent process group")
        return record
    except (KeyError, TypeError, ValueError) as e:
        raise HippoError(f"cannot read recovery record {f}: {e}; keep it and its backup for recovery") from e


def _save(p: Project, record: dict) -> None:
    atomic_write_text(p.dir / FILE, json.dumps(record, indent=2) + "\n")


def ensure_clear(p: Project) -> None:
    record = read(p)
    if record is not None:
        raise HippoError(f"unfinished {record['kind']} operation for {p.repo.name}; "
                        f"backup: {p.dir / record['backup']}",
                        next_steps=["Run `hippo sync --recover` in this repo to restore the interrupted "
                                    "batch, then retry sync or reinit."])


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def preflight_notes(p: Project, notes: list[Path]) -> None:
    for note in notes:
        paths.validate_managed(note)
        if note.parent != p.dir / "patches" or not note.is_file():
            raise HippoError(f"patch note is unavailable: {note}")
        dest = paths.validate_managed(p.dir / "archive" / "patches" / note.name)
        if dest.exists():
            raise HippoError(f"archived note already exists: {dest}; current notes were kept")


def begin(p: Project, saved: Path, *, kind: str, notes: list[Path] = ()) -> None:
    with project_write_lock(p.uuid):
        p.validate_tree()
        ensure_clear(p)
        preflight_notes(p, notes)
        relative = saved.relative_to(p.dir)
        prefix = "features-before-reinit-" if kind == "reinit" else "features-before-sync-"
        if (kind not in ("notes", "catch-up", "reinit") or len(relative.parts) != 2
                or relative.parts[0] != "archive" or not relative.name.startswith(prefix)
                or not saved.is_dir()):
            raise HippoError(f"invalid feature backup: {saved}")
        meta = p.meta()
        index = p.dir / "index.md"
        _save(p, {"version": 1, "uuid": p.uuid, "kind": kind,
                  "started_at": datetime.now().isoformat(timespec="seconds"),
                  "backup": str(relative), "notes": {n.name: _digest(n) for n in notes},
                  "progress": {key: meta[key] for key in PROGRESS if key in meta},
                  "index": index.read_text() if index.exists() else None,
                  "review_additions": [], "published_reviews": [], "review_updates": []})


def track_review_changes(p: Project, before: list[dict], after: list[dict]) -> None:
    """Called under the review write lock before publishing automatic findings.

    Keep only this operation's changes. Replacing a whole review backup during
    rollback would erase user dismissals made while the agent was working.
    """
    record = read(p)
    if record is None:
        return
    old = {i["id"]: i for i in before}
    new = {i["id"]: i for i in after}
    changes = [{"id": key, "before": old.get(key), "after": new.get(key)}
               for key in sorted(old.keys() | new.keys()) if old.get(key) != new.get(key)]
    if changes:
        record.setdefault("review_updates", []).extend(changes)
        _save(p, record)


def queue_review(p: Project, feature: str | None, detail: str) -> bool:
    """Defer agent findings until successful completion; False outside a batch."""
    with project_write_lock(p.uuid):
        record = read(p)
        if record is None:
            return False
        addition = {"feature": feature, "detail": detail}
        if addition not in record["review_additions"]:
            record["review_additions"].append(addition)
            _save(p, record)
        return True


def attach_agent(p: Project, group: int) -> None:
    """Record the owned agent group before it receives a prompt and can write."""
    with project_write_lock(p.uuid):
        record = read(p)
        if record is not None:
            record["agent_group"] = group
            _save(p, record)


def complete(p: Project) -> None:
    from hippo import review

    with project_write_lock(p.uuid):
        record = read(p)
        if record is None:
            raise HippoError("operation recovery record disappeared before completion")
        items = review.load(p.dir)
        added = []
        for finding in record["review_additions"]:
            if any(i.get("kind") == "agent" and i.get("feature") == finding["feature"]
                   and i.get("detail") == finding["detail"] for i in items):
                continue
            item = {"id": review._next_id(items), "created": date.today().isoformat(),
                    "kind": "agent", "path": None, "status": "open", **finding}
            items.append(item)
            added.append(item)
        if added:
            # Save identities first so even an interrupted review write is recoverable.
            record["published_reviews"] = added
            _save(p, record)
            review.save(p.dir, items)
        (p.dir / FILE).unlink()


def rollback(p: Project, restore) -> None:
    from hippo import review

    with project_write_lock(p.uuid):
        p.validate_tree()
        record = read(p)
        if record is None:
            raise HippoError("no interrupted operation to recover")
        group = record.get("agent_group")
        if group is not None:
            try:
                os.killpg(group, 0)
            except ProcessLookupError:
                pass
            except PermissionError as e:
                raise HippoError(f"cannot confirm agent group {group} has stopped; recovery kept") from e
            else:
                raise HippoError(f"agent process group {group} is still present; wait for the original "
                                "agent to exit or stop it before running `hippo sync --recover`")
        saved = p.dir / record["backup"]
        if not saved.is_dir():
            raise HippoError(f"recovery backup is missing: {saved}")
        moved = []
        # Check every input before restoring anything. Never overwrite later edits.
        for name, digest in record["notes"].items():
            pending = paths.validate_managed(p.dir / "patches" / name)
            archived = paths.validate_managed(p.dir / "archive" / "patches" / name)
            locations = [f for f in (pending, archived) if f.exists()]
            if len(locations) != 1 or _digest(locations[0]) != digest:
                raise HippoError(f"cannot safely restore changed or missing note {name}; "
                                f"recovery record and backup kept at {p.dir / FILE}")
            if locations[0] == archived:
                moved.append((archived, pending))
        for archived, pending in moved:
            archived.rename(pending)
        restore(p, saved)
        index = p.dir / "index.md"
        if record["index"] is None:
            index.unlink(missing_ok=True)
        else:
            atomic_write_text(index, record["index"])
        meta = p.meta()
        for key in PROGRESS:
            if key in record["progress"]:
                meta[key] = record["progress"][key]
            else:
                meta.pop(key, None)
        p.save_meta(meta)
        added = record.get("published_reviews", [])
        updates = record.get("review_updates", [])
        if added or updates:
            # Undo only unchanged run-written entries; concurrent user actions win.
            items = [i for i in review.load(p.dir) if i not in added]
            for change in reversed(updates):
                current = next((i for i in items if i.get("id") == change["id"]), None)
                if current != change["after"]:
                    continue
                items = [i for i in items if i.get("id") != change["id"]]
                if change["before"] is not None:
                    items.append(change["before"])
            review.save(p.dir, items)
        (p.dir / FILE).unlink()
