"""Checks for the external tools Hippo shells out to."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from hippo import config, paths, ui
from hippo.errors import HippoError

AUTH_TIMEOUT = 30
CLI_TIMEOUT = 5
AGENT_NAMES = {"claude": "Claude Code", "codex": "Codex CLI"}

# Login needs a browser and a real terminal, so it's always the user's step.
LOGIN_STEPS = [
    "In your own terminal, run:  claude auth login",
    "Then run `hippo install` again.",
]

FIXES = {
    "git": "Install git (e.g. `xcode-select --install` or `brew install git`).",
    "claude": "Install Claude Code: https://docs.claude.com/en/docs/claude-code",
    "codex": "Install or repair Codex CLI: `npm install -g @openai/codex@latest` "
             "(https://developers.openai.com/codex/cli).",
}


def cli_problem(name: str) -> str | None:
    """A PATH entry can be a broken launcher; verify it actually starts."""
    if shutil.which(name) is None:
        return f"`{name}` not found on PATH"
    try:
        result = subprocess.run([name, "--version"], stdin=subprocess.DEVNULL,
                                cwd=Path.home(), capture_output=True, text=True, timeout=CLI_TIMEOUT)
    except subprocess.TimeoutExpired:
        return f"`{name} --version` did not respond within {CLI_TIMEOUT}s"
    except OSError as e:
        return f"`{name}` could not start: {e.strerror or e}"
    if result.returncode:
        return f"`{name} --version` failed (exit {result.returncode}); the CLI may need reinstalling"
    return None


def require_agent_cli(name: str | None = None) -> None:
    name = name or config.agent()
    problem = cli_problem(name)
    if problem:
        raise HippoError(problem, [FIXES[name], f"Verify it works: `{name} --version`.",
                                   "Then run `hippo install` again."])


def select_agent(explicit: str | None, cfg: dict) -> tuple[str, list[str]]:
    """Explicit choice > saved/legacy choice > marketplace host > runnable CLIs.

    The host hint applies only during setup, never to scheduled runs. It also
    enables that host's session integration without changing a saved backend.
    """
    host = os.environ.get("HIPPO_INSTALL_HOST") or None
    if host is not None and host not in config.AGENTS:
        raise HippoError("HIPPO_INSTALL_HOST must be claude or codex")
    if explicit is not None:
        if explicit not in config.AGENTS:
            raise HippoError("--agent must be claude or codex")
        selected = explicit
    elif paths.config_file().exists():
        selected = config._agent(cfg)
    elif host:
        selected = host
    else:
        problems = {name: cli_problem(name) for name in config.AGENTS}
        available = [name for name, problem in problems.items() if problem is None]
        if not available:
            raise HippoError("no working agent CLI found: " + "; ".join(problems.values()),
                             [FIXES[name] for name in config.AGENTS] +
                             ["Then run `hippo install` again."])
        if len(available) == 1:
            return available[0], available
        choices = ["Run `hippo install --agent claude` or `hippo install --agent codex`."]
        if not is_interactive():
            raise HippoError("both Claude Code and Codex CLI are available; choose Hippo's agent", choices)
        try:
            answer = input("Both Claude Code and Codex CLI are available. "
                           "Which should Hippo use for init and sync? [claude/codex] ").strip().lower()
        except EOFError:
            answer = ""
        selected = {"1": "claude", "2": "codex"}.get(answer, answer)
        if selected not in available:
            raise HippoError("choose claude or codex; setup has not changed anything", choices)
        return selected, available
    require_agent_cli(selected)
    return selected, [host] if host else [selected]


def require_tools(*tools: str) -> None:
    missing = [t for t in tools if shutil.which(t) is None]
    if missing:
        raise HippoError(
            f"required tool not found on PATH: {', '.join(missing)}",
            next_steps=[FIXES[t] for t in missing] + ["Then run `hippo install` again."],
        )


def is_interactive() -> bool:
    return sys.stdin.isatty()


def claude_logged_in() -> bool:
    try:
        r = subprocess.run(
            ["claude", "auth", "status", "--json"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=AUTH_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise HippoError(
            f"`claude auth status` did not respond within {AUTH_TIMEOUT}s.",
            next_steps=["Check that Claude Code works: run `claude auth status`.",
                        "Then run `hippo install` again."],
        ) from None
    except OSError:
        return False
    try:
        return json.loads(r.stdout).get("loggedIn") is True
    except (json.JSONDecodeError, AttributeError):
        return False


def require_claude_login() -> None:
    """Headless runs can't prompt for login, so settle it up front.

    In a terminal, offer to run `claude auth login`; otherwise fail with the fix.
    """
    if claude_logged_in():
        return
    if is_interactive() and ui.confirm(
        "Claude Code is not logged in (or the login expired). Log in now? [Y/n] "
    ):
        # Inherit the terminal: login is interactive and may open a browser.
        subprocess.run(["claude", "auth", "login"])
        if claude_logged_in():
            return
        raise HippoError("still not logged in after `claude auth login`.", LOGIN_STEPS)
    raise HippoError("Claude Code is not logged in (or the login expired).", LOGIN_STEPS)


def login_command(name: str) -> str:
    return "claude auth login" if name == "claude" else "codex login"


def agent_logged_in(name: str | None = None) -> bool:
    name = name or config.agent()
    if name == "claude":
        return claude_logged_in()
    try:
        result = subprocess.run(["codex", "login", "status"], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=AUTH_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise HippoError(f"`codex login status` did not respond within {AUTH_TIMEOUT}s.",
                         ["Check that Codex works: run `codex login status`.",
                          "Then run `hippo install` again."]) from None
    except OSError:
        return False
    return result.returncode == 0


def require_agent_login(name: str | None = None) -> None:
    name = name or config.agent()
    if name == "claude":
        return require_claude_login()
    if agent_logged_in(name):
        return
    steps = ["In your own terminal, run:  codex login", "Then run `hippo install` again."]
    if is_interactive() and ui.confirm("Codex CLI is not logged in. Log in now? [Y/n] "):
        subprocess.run(["codex", "login"])
        if agent_logged_in(name):
            return
        raise HippoError("still not logged in after `codex login`.", steps)
    raise HippoError("Codex CLI is not logged in (or the login expired).", steps)
