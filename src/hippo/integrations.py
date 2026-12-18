"""Project hook registration for the enabled coding hosts."""

from pathlib import Path

from hippo import claude_settings, codex_settings, config

HOSTS = {"claude": claude_settings, "codex": codex_settings}


def settings_paths() -> list[Path]:
    return [HOSTS[host].SETTINGS for host in config.integrations()]


def ensure(repo: Path) -> list[tuple[str, str]]:
    results = []
    for host in config.integrations():
        settings = HOSTS[host]
        status, detail = settings.ensure(repo)
        results.append((status, f"{settings.SETTINGS}: {detail}"))
    return results


def remove(repo: Path) -> list[tuple[str, str]]:
    # Remove owned entries even if the user has since changed enabled hosts.
    results = []
    for settings in HOSTS.values():
        if settings.settings_file(repo).exists():
            status, detail = settings.remove(repo)
            results.append((status, f"{settings.SETTINGS}: {detail}"))
    return results
