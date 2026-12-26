# Copyright (c) 2026 e3-sdk Contributors
# Licensed under the Apache License, Version 2.0.

"""Offline shell completion for the argparse CLI."""

from __future__ import annotations

import argparse
import os
from collections.abc import Iterable
from typing import Any

from e3_sdk.core.sites import BUILTIN_SITES
from e3_sdk.domains.mail import VALID_FOLDERS

SHELLS = ("bash", "zsh", "fish")

_SCRIPTS = {
    "bash": """# Load with: eval "$(e3 completion bash)"
_e3_complete() {
    local candidate word join=0 split_prefix=""
    local -a words=()
    for word in "${COMP_WORDS[@]:1:COMP_CWORD}"; do
        split_prefix=""
        if (( join )); then
            words[${#words[@]}-1]+="$word"
            split_prefix="${words[${#words[@]}-1]%%=*}="
            join=0
        elif [[ $word == = && ${#words[@]} -gt 0 && ${words[${#words[@]}-1]} == --* ]]; then
            words[${#words[@]}-1]+="="
            split_prefix="${words[${#words[@]}-1]}"
            join=1
        else
            words+=("$word")
        fi
    done
    COMPREPLY=()
    while IFS= read -r candidate; do
        COMPREPLY+=("${candidate#"$split_prefix"}")
    done < <(command e3 __complete -- "${words[@]}")
}
complete -o filenames -F _e3_complete e3
""",
    "zsh": """# Load after compinit with: eval "$(e3 completion zsh)"
_e3_complete() {
    local -a candidates
    candidates=("${(@f)$(command e3 __complete -- "${words[@]:1:CURRENT-1}")}")
    (( ${#candidates} )) && compadd -a candidates
}
compdef _e3_complete e3
""",
    "fish": """# Load with: e3 completion fish | source
function __e3_complete
    set -l words (commandline -opc)
    set -e words[1]
    set -l current (commandline -ct)
    command e3 __complete -- $words "$current"
end
complete -c e3 -f -a '(__e3_complete)'
""",
}


def shell_script(shell: str) -> str:
    """Return the completion script for a supported shell."""
    return _SCRIPTS[shell]


def _directories(prefix: str) -> list[str]:
    parent, fragment = os.path.split(prefix)
    try:
        with os.scandir(os.path.expanduser(parent or ".")) as entries:
            names = [
                os.path.join(parent, entry.name) + os.sep
                for entry in entries
                if entry.name.startswith(fragment) and entry.is_dir()
            ]
    except OSError:
        return []
    return sorted(names)


def _values(action: argparse.Action, prefix: str) -> list[str]:
    values: Iterable[Any]
    if action.dest == "site":
        values = [site.id for site in BUILTIN_SITES]
    elif action.dest == "folder":
        values = VALID_FOLDERS
    elif action.dest == "plugin":
        values = ("dcpcmail", "local_mail", "mail")
    elif action.dest == "output":
        return _directories(prefix)
    else:
        values = action.choices or ()
    return [str(value) for value in values if str(value).startswith(prefix)]


def candidates(parser: argparse.ArgumentParser, words: list[str]) -> list[str]:
    """Complete shell words, with the last word representing the current prefix."""
    previous = words[:-1] if words else []
    prefix = words[-1] if words else ""
    subparsers = next(
        action for action in parser._actions if isinstance(action, argparse._SubParsersAction)
    )
    commands = subparsers.choices
    if not previous:
        return sorted(name for name in commands if name.startswith(prefix)) + [
            name for name in ("-h", "--help") if prefix.startswith("-") and name.startswith(prefix)
        ]

    command = previous[0]
    if command not in commands:
        return []
    current = commands[command]
    idx = 1
    while idx < len(previous):
        nested = next(
            (action for action in current._actions if isinstance(action, argparse._SubParsersAction)),
            None,
        )
        if nested is None or previous[idx] not in nested.choices:
            break
        current = nested.choices[previous[idx]]
        idx += 1

    nested = next(
        (action for action in current._actions if isinstance(action, argparse._SubParsersAction)),
        None,
    )
    if nested is not None and idx == len(previous):
        return sorted(name for name in nested.choices if name.startswith(prefix)) + [
            name for name in ("-h", "--help") if prefix.startswith("-") and name.startswith(prefix)
        ]

    options = {
        name: action
        for action in current._actions
        for name in action.option_strings
    }
    pending = None
    positional_count = 0
    end_options = False
    for word in previous[idx:]:
        if pending is not None:
            pending = None
        elif word == "--":
            end_options = True
        elif not end_options and word.startswith("-"):
            name, separator, _value = word.partition("=")
            action = options.get(name)
            if action and action.nargs != 0 and not separator:
                pending = action
        else:
            positional_count += 1

    if pending is not None:
        return _values(pending, prefix)
    if not end_options and prefix.startswith("-"):
        name, separator, value = prefix.partition("=")
        if separator and name in options and options[name].nargs != 0:
            return [f"{name}={item}" for item in _values(options[name], value)]
        return sorted(name for name in options if name.startswith(prefix))
    positionals = [action for action in current._actions if not action.option_strings]
    if positional_count < len(positionals):
        values = _values(positionals[positional_count], prefix)
        if values or prefix:
            return values
    if not prefix and not end_options:
        return sorted(options)
    return []
