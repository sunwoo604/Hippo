"""Machine-wide settings in ~/agent-memory/config.json.

  agent        saved CLI for init and sync (claude | codex)
  integrations session hosts enabled by setup; adding a plugin extends the list
  sync_models  per-agent sync model choices preserved when switching
  max_tool_calls Codex worker tool budget (Claude uses max_turns)
  route        how Hippo was installed (cli | plugin)
  version      Hippo version that last ran `hippo install`
  sync_model   model for `hippo sync`'s agents (HIPPO_MODEL overrides it)
  max_turns    turn limit for each sync agent run; a run that hits it fails
               safely and is retried next time (see logs/agent-runs.jsonl)
  sync_at      time of the daily job, HH:MM
  schedule     false: no daily job (`hippo install --no-schedule`)
  auto_link    false: the plugin's hook never offers to link an unlinked repo
               (`hippo install --no-auto-link`)
"""

import json

from hippo import paths
from hippo.errors import HippoError
from hippo.fsutil import atomic_write_text

ROUTES = ("cli", "plugin")
AGENTS = ("claude", "codex")
DEFAULTS = {"sync_model": "sonnet", "max_turns": 50, "sync_at": "03:00", "schedule": True,
            "auto_link": True, "max_tool_calls": 200}


def load() -> dict:
    f = paths.config_file()
    return json.loads(f.read_text()) if f.exists() else {}


def get(key: str):
    cfg = load()
    if key == "sync_model":
        # Keep the documented top-level setting editable, while retaining each
        # provider's model when the user switches agents during setup.
        if "sync_model" in cfg:
            return cfg["sync_model"]
        backend = _agent(cfg)
        return cfg.get("sync_models", {}).get(backend, "sonnet" if backend == "claude" else None)
    return cfg.get(key, DEFAULTS.get(key))


def _agent(cfg: dict) -> str:
    value = cfg.get("agent", "claude")  # older installs have always used Claude
    if value not in AGENTS:
        raise HippoError(f"unknown Hippo agent: {value!r}",
                         ["Choose one with `hippo install --agent claude` or `hippo install --agent codex`."])
    return value


def agent() -> str:
    return _agent(load())


def integrations() -> list[str]:
    cfg = load()
    hosts = cfg.get("integrations", [_agent(cfg)])
    if not isinstance(hosts, list) or any(host not in AGENTS for host in hosts):
        raise HippoError("invalid integrations in ~/agent-memory/config.json")
    return list(dict.fromkeys(hosts))


def select_agent(cfg: dict, selected: str, hosts: list[str]) -> dict:
    """Prepare a settings update without writing; legacy models belong to Claude."""
    previous = _agent(cfg)
    models = dict(cfg.get("sync_models", {}))
    if "sync_model" in cfg:
        models[previous] = cfg["sync_model"]
    old_hosts = cfg.get("integrations", [previous] if cfg else [])
    result = {**cfg, "agent": selected,
              "integrations": list(dict.fromkeys([*old_hosts, *hosts, selected])),
              "sync_models": models}
    if selected != previous:
        result["sync_model"] = models.get(selected, "sonnet" if selected == "claude" else None)
        models[selected] = result["sync_model"]
    return result


def save(config: dict) -> None:
    atomic_write_text(paths.config_file(), json.dumps(config, indent=2) + "\n")
