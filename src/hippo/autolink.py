"""Auto-link: in a git repo that isn't linked, the agent asks once whether to link it.

Hippo's plugin runs `hippo _hook auto-link` at the start of every session
(hooks/hooks.json). In a linked repo, outside git, or when Hippo isn't installed
it does nothing; otherwise it gives Claude a short note: ask the user, then give
them the `hippo link` command (Claude never runs it), or record their answer with

    hippo link --later     ask again in SNOOZE_DAYS days
    hippo link --decline   never ask in this repo (`hippo unlink` records this too)

Answers live in ~/agent-memory/auto-link.json, keyed by the repo's path:
  {"/path/to/repo": {"state": "declined" | "snoozed", "at": "...", "until": "..."}}
A plain `hippo link` clears the entry. `hippo install --no-auto-link` turns it off.
"""

import json
from datetime import datetime, timedelta
from pathlib import Path

from hippo import commands, config, git, launcher, paths, project, prompts, ui
from hippo.errors import HippoError
from hippo.fsutil import atomic_write_text

SNOOZE_DAYS = 7
MAX_DOC_HINTS = 8


def state_file() -> Path:
    return paths.validate_managed(paths.root() / "auto-link.json")


def _load() -> dict:
    f = state_file()
    try:
        data = json.loads(f.read_text()) if f.exists() else {}
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def _save(data: dict) -> None:
    atomic_write_text(state_file(), json.dumps(data, indent=2, sort_keys=True) + "\n")


def answer(repo: Path) -> str | None:
    """'declined', 'snoozed' (still in effect), or None: ask."""
    entry = _load().get(str(repo))
    if not isinstance(entry, dict):
        return None
    if entry.get("state") == "declined":
        return "declined"
    if entry.get("state") == "snoozed":
        try:
            if datetime.fromisoformat(entry["until"]) > datetime.now():
                return "snoozed"
        except (KeyError, TypeError, ValueError):
            pass
    return None


def record(repo: Path, state: str) -> None:
    now = datetime.now()
    entry = {"state": state, "at": now.isoformat(timespec="seconds")}
    if state == "snoozed":
        entry["until"] = (now + timedelta(days=SNOOZE_DAYS)).isoformat(timespec="seconds")
    data = _load()
    data[str(repo)] = entry
    _save(data)


def clear(repo: Path) -> None:
    data = _load()
    if data.pop(str(repo), None) is not None:
        _save(data)


# --- `hippo link --decline | --later` -------------------------------------------------

def run_answer(repo: Path, state: str) -> int:
    if project.dot_file(repo).exists() or project.dot_file(repo).is_symlink():
        raise HippoError(f"already linked: {repo}",
                         next_steps=["To unlink it, run:  hippo unlink"])
    record(repo, state)
    if state == "declined":
        ui.say("ok", f"Hippo won't ask to link {ui.tilde(repo)} again")
    else:
        ui.say("ok", f"Hippo will ask about linking {ui.tilde(repo)} again in {SNOOZE_DAYS} days")
    ui.next_steps(["To link it whenever you like, run `hippo link` in it."])
    return 0


# --- the hook ----------------------------------------------------------------------------

def _repo(cwd: Path) -> Path | None:
    try:
        repo = git.toplevel(cwd)
    except HippoError:
        return None  # not a git repo (GitError is a HippoError)
    if repo == Path.home().resolve() or repo == Path.home():
        return None  # a dotfiles repo in HOME isn't a project
    try:
        repo.resolve().relative_to(paths.root().resolve())
        return None  # Hippo's own folder
    except ValueError:
        return repo


def _doc_hints(repo: Path) -> str:
    from hippo import survey
    defaults = survey.default_docs(repo)
    others = sorted(str(f.relative_to(repo)) for f in (repo / "docs").glob("*.md")
                    if f.is_file() and str(f.relative_to(repo)) not in defaults)[:MAX_DOC_HINTS]
    if not defaults and not others:
        return ("The repo has no README or architecture doc, so the init agents will work "
                "from the code; no `--read` needed.")
    lines = []
    if defaults:
        lines.append("Without `--read`, the init agents start from " + ", ".join(defaults) + ".")
    if others:
        lines.append("Other docs that may explain the system: " + ", ".join(others) + ". "
                     "Glance at their titles; if one explains how the parts fit together better "
                     "than the default, add `--read <path>` for it (repeatable) and say why.")
    return " ".join(lines)


def hook(event: dict) -> dict | None:
    if not paths.config_file().exists() or config.get("auto_link") is False:
        return None
    repo = _repo(Path(event.get("cwd") or "."))
    if repo is None or project.dot_file(repo).exists() or project.dot_file(repo).is_symlink():
        return None
    if answer(repo) is not None:
        return None
    user_hippo = "hippo" if launcher.on_path() else ui.tilde(paths.launcher())
    text = prompts.render("auto-link.md", repo=str(repo), user_hippo=user_hippo,
                          agent="Codex" if config.agent() == "codex" else "Claude Code",
                          docs=_doc_hints(repo),
                          later=commands.shell(commands.hippo("link", "--later")),
                          decline=commands.shell(commands.hippo("link", "--decline")),
                          days=str(SNOOZE_DAYS))
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}
