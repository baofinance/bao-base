"""Tests for bao-base's GitHub actions: what the commands they type ask of the tools they run."""

import re
from pathlib import Path

ACTIONS = sorted((Path(__file__).resolve().parents[2] / ".github" / "actions").rglob("action.yml"))


def test_every_uv_command_in_an_action_is_locked():
    # A uv.lock that does not match pyproject.toml fails CI, and is not written again: every `uv sync` and `uv run` an
    # action types passes --locked.
    assert ACTIONS, "bao-base has no action"
    commands = [
        (path.parent.name, line.strip())
        for path in ACTIONS
        for line in path.read_text().splitlines()
        if not line.strip().startswith("#") and re.search(r"\buv\s+(sync|run)\b", line)
    ]

    assert commands, "no action types `uv sync` or `uv run`"
    assert [(action, line) for action, line in commands if "--locked" not in line.split()] == []
