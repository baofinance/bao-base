"""Tests for bao-base's GitHub actions: how CI gets the tools and the packages it runs with, which must be what a
developer's first setup in a clone installs, from the versions each repository pins."""

import re
from pathlib import Path

import pytest
import yaml

ACTIONS = sorted((Path(__file__).resolve().parents[2] / ".github" / "actions").rglob("action.yml"))


def steps(action: Path) -> list[dict]:
    return yaml.safe_load(action.read_text())["runs"]["steps"]


def typed_lines(step: dict) -> list[str]:
    """The lines a step's shell runs, comments left out."""
    return [
        line.strip() for line in step.get("run", "").splitlines() if line.strip() and not line.strip().startswith("#")
    ]


def first_step(action: Path, matches) -> int:
    """The index of the action's first step that `matches`."""
    found = [index for index, step in enumerate(steps(action)) if matches(step)]
    assert found, f"{action.parent.name}: no step found"
    return found[0]


def test_there_are_actions():
    assert len(ACTIONS) == 2, ACTIONS


def installs_node(step: dict) -> bool:
    """Whether the step runs bao-base's bin/install-node, as a repository that uses bao-base holds it, or bao-base."""
    return any(re.search(r"(^|\s)(lib/bao-base/)?bin/install-node\b", line) for line in typed_lines(step))


def sets_up_by_path(step: dict) -> bool:
    """Whether the step runs setup by bao-base's `run`, typed by its path: lib/bao-base/run in a repository that uses
    bao-base, ./run in bao-base."""
    return any(re.search(r"(^|\s)(lib/bao-base|\.)/run setup\b", line) for line in typed_lines(step))


@pytest.mark.parametrize("action", ACTIONS, ids=lambda action: action.parent.name)
def test_each_action_installs_with_setup_typed_by_its_path(action):
    # The packages CI runs with are installed as a developer's are in a new clone: by setup, typed by the path of
    # bao-base's `run`, after Node. yarn runs no script in a clone it has not installed, so no step types
    # `yarn setup`. No step installs packages itself, and none uses Corepack: the yarn release each repository commits
    # is what runs.
    lines = [line for step in steps(action) for line in typed_lines(step)]
    setting_up = first_step(action, sets_up_by_path)

    assert [line for line in lines if re.search(r"\byarn\s+setup\b", line)] == []
    assert [line for line in lines if re.search(r"\buv\s+sync\b|\bcorepack\b|^yarn(\s+install)?$", line)] == []
    assert setting_up > first_step(action, lambda step: str(step.get("uses", "")).startswith("actions/setup-node@"))


@pytest.mark.parametrize("action", ACTIONS, ids=lambda action: action.parent.name)
def test_each_action_takes_node_from_the_repositorys_pin_and_installs_no_uv(action):
    # Node's version is read from the repository's .nvmrc. uv is installed as on a developer's computer: bao-base's
    # starters install the version its uv.toml pins in bao-base's folder. No version is typed in the action, and no
    # installer script fetches the latest.
    node = steps(action)[first_step(action, lambda step: str(step.get("uses", "")).startswith("actions/setup-node@"))]
    lines = [line for step in steps(action) for line in typed_lines(step)]

    assert node.get("with") == {"node-version-file": "${{ inputs.cwd }}/.nvmrc"}
    assert [step for step in steps(action) if str(step.get("uses", "")).startswith("astral-sh/setup-uv@")] == []
    assert [line for line in lines if "install.sh" in line] == []


@pytest.mark.parametrize("action", ACTIONS, ids=lambda action: action.parent.name)
def test_no_action_installs_yarns_launcher_itself(action):
    # setup runs bao-base's bin/install-node, which finds the Node setup-node installed at the pin, and installs yarn's
    # launcher in it, as it does on a developer's computer. No step runs install-node or installs the launcher itself.
    lines = [line for step in steps(action) for line in typed_lines(step)]

    assert [step for step in steps(action) if installs_node(step)] == []
    assert [line for line in lines if "npm install" in line] == []
