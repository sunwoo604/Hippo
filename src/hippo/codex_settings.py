"""Register only Hippo's hooks in a linked project's Codex configuration.

Codex requires review and trust of these hooks before they run. No trust state
or sandbox permissions are changed here.
"""

import copy
import json
import shutil
from datetime import datetime
from pathlib import Path

from hippo import commands, paths
from hippo.fsutil import atomic_write_text

SETTINGS = Path(".codex") / "hooks.json"
EVENTS = {
    "SessionStart": ("session-start", 30),
    "Stop": ("stop", 30),
    "SessionEnd": ("session-end", 3),
}


def settings_file(repo: Path) -> Path:
    return repo / SETTINGS


def spec() -> dict:
    return {event: [{"hooks": [{
        "type": "command",
        "command": commands.shell(commands.hippo("_hook", name, "--host", "codex")),
        "timeout": timeout,
    }]}] for event, (name, timeout) in EVENTS.items()}


def _hippo_hook(command: str) -> bool:
    try:
        argv = commands.literal_argv(command)
    except (TypeError, ValueError):
        return False
    return (len(argv) == 5 and Path(argv[0]).name == "hippo"
            and argv[1] == "_hook" and argv[2] in {name for name, _ in EVENTS.values()}
            and argv[3:] == ["--host", "codex"])


def _without_hippo(settings: dict) -> dict:
    new = copy.deepcopy(settings)
    hooks = new.get("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("hooks must be an object")
    for event, groups in list(hooks.items()):
        if not isinstance(groups, list):
            raise ValueError(f"hooks.{event} must be a list")
        kept = []
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                raise ValueError(f"hooks.{event} has an invalid matcher group")
            if not all(isinstance(h, dict) for h in group["hooks"]):
                raise ValueError(f"hooks.{event} has an invalid handler")
            remaining = [h for h in group["hooks"] if not _hippo_hook(h.get("command", ""))]
            if remaining or not group["hooks"]:
                kept.append({**group, "hooks": remaining})
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    if "hooks" in new and not hooks:
        del new["hooks"]
    return new


def with_hippo(settings: dict) -> dict:
    new = _without_hippo(settings)
    hooks = new.setdefault("hooks", {})
    for event, groups in spec().items():
        hooks[event] = hooks.get(event, []) + groups
    return new


def _read(f: Path) -> dict:
    current = json.loads(f.read_text()) if f.exists() else {}
    if not isinstance(current, dict):
        raise ValueError("hook configuration must be an object")
    return current


def _backup(f: Path, repo: Path) -> None:
    dest = paths.validate_managed(paths.backups_dir() /
                                 f"{repo.name}-codex-hooks-{datetime.now():%Y-%m-%dT%H%M%S%f}.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(f, dest)


def ensure(repo: Path) -> tuple[str, str]:
    f = settings_file(repo)
    try:
        current = _read(f)
        new = with_hippo(current)
    except ValueError as e:
        return "skipped", f"invalid hook configuration ({e}); left untouched; Hippo hooks aren't set up"
    if new == current:
        return "ok", "Hippo hooks (review and trust them in Codex if pending)"
    if f.exists():
        _backup(f, repo)
    f.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(f, json.dumps(new, indent=2) + "\n")
    return ("updated" if current else "created",
            "hooks (session start, stop, session end); review and trust them in Codex (/hooks in CLI)")


def remove(repo: Path) -> tuple[str, str]:
    f = settings_file(repo)
    if not f.exists():
        return "ok", "no Hippo hooks"
    try:
        current = _read(f)
        new = _without_hippo(current)
    except ValueError as e:
        return "skipped", f"invalid hook configuration ({e}); left untouched; remove Hippo's _hook entries manually"
    if new == current:
        return "ok", "no Hippo hooks"
    _backup(f, repo)
    if new:
        atomic_write_text(f, json.dumps(new, indent=2) + "\n")
        return "updated", "removed Hippo's hooks"
    f.unlink()
    return "removed", "it only held Hippo's hooks"
