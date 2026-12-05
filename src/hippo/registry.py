"""projects.json: the list of linked projects the daily job loops over."""

import json
from pathlib import Path

from hippo import paths
from hippo.errors import HippoError
from hippo.fsutil import atomic_write_text


def load() -> list[dict]:
    f = paths.registry_file()
    try:
        entries = json.loads(f.read_text()) if f.exists() else []
    except (OSError, json.JSONDecodeError) as e:
        raise HippoError(f"cannot read project registry {f}: {e}") from None
    _validate(entries)
    return entries


def _validate(entries: list[dict]) -> None:
    if not isinstance(entries, list):
        raise HippoError("project registry must contain a list of projects.")
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise HippoError("invalid entry in project registry.")
        uuid = paths.validate_uuid(entry.get("uuid"))
        repo = entry.get("repo_path")
        if not isinstance(repo, str) or not Path(repo).is_absolute():
            raise HippoError(f"invalid repo_path for project {uuid}; expected an absolute path.")
        if uuid in seen:
            raise HippoError(f"duplicate project uuid in registry: {uuid}")
        seen.add(uuid)


def save(entries: list[dict]) -> None:
    _validate(entries)
    atomic_write_text(paths.registry_file(), json.dumps(entries, indent=2) + "\n")


def upsert(uuid: str, repo_path: str) -> None:
    """Register a project, replacing any entry for the same uuid or the same repo
    (e.g. one left behind when its memory or `.hippo` was deleted by hand)."""
    paths.validate_uuid(uuid)
    entries = [e for e in load() if e["uuid"] != uuid and e["repo_path"] != repo_path]
    entries.append({"uuid": uuid, "repo_path": repo_path})
    save(entries)


def remove(uuid: str) -> bool:
    paths.validate_uuid(uuid)
    entries = load()
    kept = [e for e in entries if e["uuid"] != uuid]
    save(kept)
    return len(kept) != len(entries)
