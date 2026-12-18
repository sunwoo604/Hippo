"""`hippo install`: one-time, idempotent machine setup."""

import argparse
import os
from pathlib import Path

from hippo import __version__, config, deps, integrations, launcher, link, paths, project, registry, schedule, ui
from hippo.errors import HippoError
from hippo.fsutil import atomic_write_text


def run(args: argparse.Namespace) -> int:
    settings = _schedule_settings(args)  # check flags before changing anything
    cfg = config.load()
    deps.require_tools("git")
    selected, hosts = deps.select_agent(getattr(args, "agent", None), cfg)
    deps.require_agent_login(selected)
    selected_cfg = config.select_agent(cfg, selected, hosts)
    ui.say("ok", f"Hippo agent: {deps.AGENT_NAMES[selected]} (init and sync); logged in")

    root = paths.root()
    existed = root.exists()
    for d in (paths.bin_dir(), paths.logs_dir(), paths.projects_dir()):
        d.mkdir(parents=True, exist_ok=True)
    if not paths.registry_file().exists():
        atomic_write_text(paths.registry_file(), "[]\n")
    ui.say("ok" if existed else "created", f"{ui.tilde(root)}/")

    config.save(selected_cfg)
    route = _record_route()

    if paths.legacy_prompts_dir().exists():
        ui.say("note", f"{ui.tilde(paths.legacy_prompts_dir())}/ is no longer used "
                       "(prompts ship with Hippo); you can delete it")

    for status, what in launcher.install(route):
        ui.say(status, ui.tilde(what) if isinstance(what, Path) else what)

    _refresh_linked_repos()

    _setup_schedule(settings)

    hippo = "hippo" if launcher.on_path() else ui.tilde(paths.launcher())
    steps = [f"In a terminal, go to a project folder and run:  {hippo} link"]
    if "codex" in config.integrations():
        steps.append("In Codex, review and trust Hippo's hooks using `/hooks` (or the desktop hook review). "
                     "Review again after linking a project or changing hooks.")
    ui.next_steps(steps)
    return 0


def _refresh_linked_repos() -> None:
    """Keep each linked repo's Hippo hooks pointing at the current launcher."""
    for entry in registry.load():
        repo = Path(entry["repo_path"])
        if not repo.is_dir():
            continue  # repo moved or deleted: nothing to refresh
        try:
            if project.current(repo).uuid != entry["uuid"]:
                continue
        except HippoError:
            continue  # no longer linked to this memory
        for path in integrations.settings_paths():
            ui.say(*link._ignore(repo, str(path)))
        for status, detail in integrations.ensure(repo):
            ui.say(status, detail)


def _record_route() -> str:
    """Remember how Hippo was installed, so later runs don't double-register anything."""
    route = "plugin" if os.environ.get("HIPPO_ROUTE") == "plugin" else "cli"
    cfg = config.load()
    previous = cfg.get("route")
    cfg.update(route=route, version=__version__)
    config.save(cfg)
    if previous and previous != route:
        ui.say("updated", f"install route: {previous} -> {route}")
    else:
        ui.say("ok", f"install route: {route}")
    return route


def _schedule_settings(args: argparse.Namespace) -> dict:
    changes = {}
    model = getattr(args, "sync_model", None)
    if model is not None:
        model = model.strip()
        if not model or any(c.isspace() for c in model):
            raise HippoError("--sync-model needs a model name for the selected agent.")
        changes["sync_model"] = model
    at = getattr(args, "sync_at", None)
    if at is not None:
        hour, minute = schedule.parse_time(at)
        changes["sync_at"] = f"{hour:02d}:{minute:02d}"
    if getattr(args, "no_auto_link", False):
        changes["auto_link"] = False
    elif getattr(args, "auto_link", False):
        changes["auto_link"] = True
    if getattr(args, "no_schedule", False):
        changes["schedule"] = False
    elif getattr(args, "schedule", False) or at is not None:
        changes["schedule"] = True
    return changes


def _setup_schedule(changes: dict) -> None:
    cfg = config.load()
    cfg.update(changes)
    if "sync_model" in changes:
        cfg.setdefault("sync_models", {})[config._agent(cfg)] = changes["sync_model"]
    config.save(cfg)
    if "auto_link" in changes:
        ui.say("ok", "auto-link is " + ("on: your agent asks once in each unlinked git repo (plugin only)"
                                        if changes["auto_link"] else
                                        "off (`hippo install --auto-link` turns it back on)"))
    if not schedule.supported():
        ui.say("note", "daily sync: macOS only for now; run `hippo sync --all` yourself (e.g. from cron)")
        return
    if not config.get("schedule"):
        removed = schedule.remove()
        ui.say("removed" if removed else "ok",
               "daily sync is off (`hippo install --schedule` turns it back on)")
        return
    status, detail = schedule.install(config.get("sync_at"))
    if config.agent() == "codex":
        ui.say(status, f"{detail}: model {config.get('sync_model') or 'agent default'}, "
                       f"up to {config.get('max_tool_calls')} tool calls per run (30-minute timeout)")
        return
    ui.say(status, f"{detail}: model {config.get('sync_model') or 'agent default'}, "
                   f"up to {config.get('max_turns')} turns per agent run")
