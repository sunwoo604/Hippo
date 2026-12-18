"""Machine setup chooses an agent without silently changing an existing install."""

import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from hippo import config, deps, paths, schedule
from hippo.cli import main
from tests.conftest import FAKES


class InstalledTools:
    def __init__(self, directory: Path, logs: Path):
        self.directory = directory
        self.logs = logs

    def add(self, *agents: str) -> None:
        for agent in agents:
            shutil.copy(FAKES / agent, self.directory / agent)
            (self.directory / agent).chmod(0o755)

    def calls(self, agent: str) -> list[list[str]]:
        log = self.logs / f"{agent}.jsonl"
        if not log.exists():
            return []
        return [json.loads(line)["argv"] for line in log.read_text().splitlines()]


@pytest.fixture
def tools(tmp_path, monkeypatch, home):
    """Only explicitly added CLIs are visible; never probe the user's real login."""
    directory = tmp_path / "isolated-tools"
    directory.mkdir()
    git = shutil.which("git")
    assert git
    (directory / "git").symlink_to(git)
    (directory / "python3").symlink_to(sys.executable)
    for name in ("launchctl", "osascript"):
        shutil.copy(FAKES / name, directory / name)
        (directory / name).chmod(0o755)
    for agent in ("claude", "codex"):
        for suffix in ("LOGGED_IN", "LOGIN_FILE", "LOGIN_EXIT", "VERSION_EXIT", "EVENTS", "EXIT"):
            monkeypatch.delenv(f"FAKE_{agent.upper()}_{suffix}", raising=False)
        monkeypatch.setenv(f"FAKE_{agent.upper()}_LOG", str(tmp_path / f"{agent}.jsonl"))
    for name in ("HIPPO_ROUTE", "HIPPO_INSTALL_HOST", "HIPPO_MODEL", "HIPPO_AGENT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PATH", str(directory))
    monkeypatch.setattr(deps, "is_interactive", lambda: False)
    return InstalledTools(directory, tmp_path)


def install(*args: str) -> int:
    return main(["install", "--no-schedule", *args])


def assert_not_installed() -> None:
    assert not paths.root().exists()
    assert not schedule.plist_file().exists()


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_standalone_selects_the_only_working_cli(tools, agent):
    tools.add(agent)
    assert install() == 0
    assert config.agent() == agent
    assert config.load()["agent"] == agent
    assert config.load()["route"] == "cli"
    assert agent in config.integrations()
    assert ["--version"] in tools.calls(agent)
    login = ["auth", "status", "--json"] if agent == "claude" else ["login", "status"]
    assert login in tools.calls(agent)


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_marketplace_host_selects_agent_without_prompt(tools, host, monkeypatch):
    tools.add("claude", "codex")
    monkeypatch.setenv("HIPPO_ROUTE", "plugin")
    monkeypatch.setenv("HIPPO_INSTALL_HOST", host)
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("marketplace setup prompted"))
    assert install() == 0
    assert config.agent() == host
    assert config.load()["route"] == "plugin"
    assert host in config.integrations()


def test_explicit_agent_overrides_marketplace_hint(tools, monkeypatch):
    tools.add("claude", "codex")
    monkeypatch.setenv("HIPPO_ROUTE", "plugin")
    monkeypatch.setenv("HIPPO_INSTALL_HOST", "codex")
    assert install("--agent", "claude") == 0
    assert config.agent() == "claude"
    # The interactive host still receives its hooks even with another backend.
    assert "codex" in config.integrations()


@pytest.mark.parametrize("agent", ["claude", "codex"])
def test_standalone_both_clis_asks_once_and_saves_answer(tools, monkeypatch, agent):
    tools.add("claude", "codex")
    monkeypatch.setattr(deps, "is_interactive", lambda: True)
    prompts = []

    def answer(prompt):
        prompts.append(prompt)
        return agent

    monkeypatch.setattr("builtins.input", answer)
    assert install() == 0
    assert config.agent() == agent
    assert len(prompts) == 1
    assert install() == 0
    assert len(prompts) == 1


def test_standalone_both_clis_without_terminal_has_actionable_choice(tools, capsys):
    tools.add("claude", "codex")
    assert install() == 1
    error = capsys.readouterr().err
    assert "--agent claude" in error and "--agent codex" in error
    assert_not_installed()


def test_standalone_no_cli_shows_both_install_options(tools, capsys):
    assert install() == 1
    error = capsys.readouterr().err.lower()
    assert "claude" in error and "codex" in error
    assert "install" in error and "https://" in error
    assert_not_installed()


def test_broken_cli_is_not_selected_when_the_other_runs(tools, monkeypatch):
    tools.add("claude", "codex")
    monkeypatch.setenv("FAKE_CODEX_VERSION_EXIT", "1")
    assert install() == 0
    assert config.agent() == "claude"
    assert ["login", "status"] not in tools.calls("codex")


def test_selected_broken_cli_reports_repair_instead_of_switching(tools, monkeypatch, capsys):
    tools.add("claude", "codex")
    monkeypatch.setenv("FAKE_CODEX_VERSION_EXIT", "1")
    assert install("--agent", "codex") == 1
    error = capsys.readouterr().err.lower()
    assert "codex" in error and "install" in error
    assert_not_installed()


def test_missing_marketplace_host_does_not_select_the_other_agent(tools, monkeypatch, capsys):
    tools.add("claude")
    monkeypatch.setenv("HIPPO_ROUTE", "plugin")
    monkeypatch.setenv("HIPPO_INSTALL_HOST", "codex")
    assert install() == 1
    error = capsys.readouterr().err
    assert "codex" in error.lower() and "install" in error.lower()
    assert_not_installed()


def test_codex_logged_out_explains_login_before_any_setup(tools, monkeypatch, capsys):
    tools.add("codex")
    monkeypatch.setenv("FAKE_CODEX_LOGGED_IN", "0")
    assert install() == 1
    assert "codex login" in capsys.readouterr().err
    assert ["login"] not in tools.calls("codex")
    assert_not_installed()


def test_codex_interactive_login_can_complete_setup(tools, monkeypatch, tmp_path):
    tools.add("codex")
    monkeypatch.setenv("FAKE_CODEX_LOGGED_IN", "0")
    monkeypatch.setenv("FAKE_CODEX_LOGIN_FILE", str(tmp_path / "codex-login"))
    monkeypatch.setattr(deps, "is_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "y")
    assert install() == 0
    assert config.agent() == "codex"
    assert ["login"] in tools.calls("codex")


def test_reinstall_from_other_marketplace_keeps_saved_agent(tools, monkeypatch):
    tools.add("claude", "codex")
    monkeypatch.setenv("HIPPO_ROUTE", "plugin")
    monkeypatch.setenv("HIPPO_INSTALL_HOST", "claude")
    assert install() == 0
    monkeypatch.setenv("HIPPO_INSTALL_HOST", "codex")
    assert install() == 0
    assert config.agent() == "claude"
    assert set(config.integrations()) == {"claude", "codex"}
    # A one-time hint must not be frozen into the shared nightly launcher.
    assert "HIPPO_INSTALL_HOST" not in paths.launcher().read_text()


def test_reinstall_keeps_saved_codex_without_host_hint(tools, monkeypatch):
    tools.add("claude", "codex")
    assert install("--agent", "codex") == 0
    assert install() == 0
    assert config.agent() == "codex"


def test_legacy_install_stays_on_claude_when_codex_plugin_is_added(tools, monkeypatch):
    tools.add("claude", "codex")
    config.save({"route": "cli", "version": "0.1.0", "sync_model": "haiku"})
    monkeypatch.setenv("HIPPO_ROUTE", "plugin")
    monkeypatch.setenv("HIPPO_INSTALL_HOST", "codex")
    assert install() == 0
    assert config.agent() == "claude"
    assert config.get("sync_model") == "haiku"
    assert "codex" in config.integrations()


def test_explicit_switch_preserves_agent_specific_models(tools):
    tools.add("claude", "codex")
    assert install("--agent", "claude", "--sync-model", "haiku") == 0
    assert install("--agent", "codex") == 0
    assert config.get("sync_model") is None
    assert install("--sync-model", "codex-test-model") == 0
    assert config.get("sync_model") == "codex-test-model"
    assert install("--agent", "claude") == 0
    assert config.get("sync_model") == "haiku"
    assert install("--agent", "codex") == 0
    assert config.get("sync_model") == "codex-test-model"


def test_failed_switch_preserves_existing_config_and_launcher(tools, monkeypatch):
    tools.add("claude", "codex")
    assert install("--agent", "claude") == 0
    old_config = paths.config_file().read_bytes()
    old_launcher = paths.launcher().read_bytes()
    monkeypatch.setenv("FAKE_CODEX_LOGGED_IN", "0")
    assert install("--agent", "codex") == 1
    assert paths.config_file().read_bytes() == old_config
    assert paths.launcher().read_bytes() == old_launcher


def test_bad_options_do_not_launch_any_cli(tools):
    tools.add("claude", "codex")
    assert install("--agent", "codex", "--sync-at", "25:00") == 1
    assert tools.calls("claude") == []
    assert tools.calls("codex") == []
    assert_not_installed()
