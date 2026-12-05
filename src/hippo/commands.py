"""Hippo command arguments and their representations at shell boundaries."""

import shlex
from collections.abc import Sequence

from hippo import paths
from hippo.errors import HippoError

Command = tuple[str, ...]


def hippo(*args: str) -> Command:
    return (str(paths.launcher()), *args)


def shell(argv: Sequence[str]) -> str:
    """Render arguments for a POSIX shell, preserving each literal value."""
    return shlex.join(argv)


def bash_rule(argv: Sequence[str]) -> str:
    """Claude's Bash patterns match command text, not argument lists.

    Match the spelling used in our prompts, then allow argument text after it.
    The trailing wildcard belongs to the permission grammar, not the shell.
    Claude's rule grammar has no documented literal-star escape, so a star in
    the fixed prefix must not accidentally become an additional wildcard.
    """
    prefix = shell(argv)
    if any(c in prefix for c in ("*", "\n", "\r", "\0")):
        raise HippoError("the Hippo command path cannot contain '*' or line breaks "
                         "in a Claude Bash permission rule.")
    return f"Bash({prefix} *)"


def literal_argv(command: str) -> list[str]:
    """Parse one literal POSIX command, refusing expansions and shell syntax.

    This deliberately accepts only words, quotes, escapes and line continuations.
    Tracking quote state keeps a quoted '$NAME', '*' or ';' literal without
    allowing their unquoted shell meaning. Unsupported syntax fails closed.
    """
    if not isinstance(command, str):
        raise ValueError("could not parse the command")
    tokens, word = [], []
    quote = None
    started = False
    i = 0
    while i < len(command):
        char = command[i]
        if char == "\\" and quote != "'":
            if i + 1 == len(command):
                raise ValueError("could not parse the command")
            following = command[i + 1]
            if following == "\n":
                i += 2
                continue
            if following in ("\r", "\0"):
                raise ValueError("could not parse the command")
            if quote == '"' and following not in '$`"\\':
                word.append("\\")  # POSIX double quotes retain this backslash
                started = True
                i += 1
                continue
            word.append(following)
            started = True
            i += 2
            continue
        if char in ("\n", "\r", "\0"):
            raise ValueError("no substitution or multi-line commands")
        if quote == "'":
            if char == "'":
                quote = None
            else:
                word.append(char)
        elif quote == '"':
            if char == '"':
                quote = None
            elif char in "$`":
                raise ValueError("no substitution or shell expansion")
            else:
                word.append(char)
        elif char in " \t":
            if started:
                tokens.append("".join(word))
                word = []
                started = False
        elif char in "'\"":
            quote = char
            started = True
        elif char in "&|;<>()":
            raise ValueError("no chaining, pipes or redirection")
        elif char in "$`":
            raise ValueError("no substitution or shell expansion")
        elif char in "*?[]{}~#":
            raise ValueError("no shell expansion; quote literal special characters")
        else:
            word.append(char)
            started = True
        i += 1
    if quote is not None:
        raise ValueError("could not parse the command")
    if started:
        tokens.append("".join(word))
    return tokens
