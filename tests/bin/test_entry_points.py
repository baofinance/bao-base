"""Tests for the tools' entry points: `[project.scripts]` in pyproject.toml, which `run <name>` reaches as
`bao-<name>`, and the tools `run` starts as modules of bao_base, without the environment.

Each name carries the `bao-` prefix. uv puts the environment's bin/ first on the PATH, so an entry point named
`anvil`, `pytest` or `coverage` would hide the command of that name from every tool, the tool itself included.
"""

import importlib
import re
import tomllib
from pathlib import Path

import pytest

from bao_base import STARTED_WITHOUT_THE_ENVIRONMENT, log

BAO_BASE = Path(__file__).resolve().parents[2]
SCRIPTS = tomllib.loads((BAO_BASE / "pyproject.toml").read_text())["project"]["scripts"]


def names_passed_to_run() -> list[str]:
    """Each name bao-base's yarn scripts and GitHub actions pass to `run`, typed as `<folder>/run <name>`."""
    texts = [(BAO_BASE / "package.json").read_text()]
    texts += [path.read_text() for path in sorted((BAO_BASE / ".github").rglob("*.yml"))]
    return sorted({name for text in texts for name in re.findall(r"/run\s+([A-Za-z][\w-]*)", text)})


def test_every_entry_point_starts_with_bao():
    assert SCRIPTS, "pyproject.toml declares no entry point"
    assert [name for name in SCRIPTS if not name.startswith("bao-")] == []


@pytest.mark.parametrize("name", sorted(SCRIPTS))
def test_every_entry_point_names_a_function(name):
    module, _, function = SCRIPTS[name].partition(":")

    assert callable(getattr(importlib.import_module(module), function))


@pytest.mark.parametrize("name", sorted(name for name, target in SCRIPTS.items() if target.startswith("bao_base.")))
def test_every_tool_of_bao_bases_wears_entry_point(name):
    # Only through log.entry_point are a tool's messages configured, and a Failure it raises one error with exit
    # status 1: a tool without it ends a Failure, its own or a library's, with a traceback.
    module, _, function = SCRIPTS[name].partition(":")
    started = getattr(importlib.import_module(module), function)

    assert started.__code__ is log.entry_point(lambda: None).__code__


@pytest.mark.parametrize("name", STARTED_WITHOUT_THE_ENVIRONMENT)
def test_each_tool_started_without_the_environment_is_a_module_that_wears_entry_point(name):
    # `run` starts it as the module bao_base.<name>, which runs its `main` through log.entry_point. It has no entry
    # point, so `run` has one way to start it.
    started = importlib.import_module(f"bao_base.{name}").main

    assert started.__code__ is log.entry_point(lambda: None).__code__
    assert f"bao-{name}" not in SCRIPTS


def test_every_name_bao_base_passes_to_run_is_a_tool():
    # Each is an entry point, or a tool `run` starts without the environment.
    names = names_passed_to_run()

    assert names, "no `run <name>` found in package.json or .github"
    assert [n for n in names if f"bao-{n}" not in SCRIPTS and n not in STARTED_WITHOUT_THE_ENVIRONMENT] == []
