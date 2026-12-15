"""Agent prompts. They ship inside the package and are read from there only.

Prompts are coupled to the code (commands they name, sandbox rules, file
formats), so there are no user-editable copies that could drift out of date.
"""

import re
from importlib import resources

INCLUDE = re.compile(r"\{\{> ([a-z0-9-]+\.md)\}\}\n?")


def template_text(name: str) -> str:
    return resources.files("hippo").joinpath("templates", name).read_text()


def render(name: str, **values: str) -> str:
    """Fill {{key}} placeholders; `{{> other.md}}` pastes a shared fragment first."""
    text = INCLUDE.sub(lambda m: template_text(m.group(1)), template_text(name))
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    return text
