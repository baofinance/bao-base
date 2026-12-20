"""Tests for bao-base's GitHub actions: how CI gets the tools and the packages it runs with, which must be what a
developer's `yarn setup` installs, from the versions each repository pins."""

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


@pytest.mark.parametrize("action", ACTIONS, ids=lambda action: action.parent.name)
def test_each_action_installs_with_yarn_setup_alone(action):
    # The packages CI runs with are installed as a developer's are: by `yarn setup`, from the locks, after Node and
    # yarn's launcher are installed. No step installs packages itself, and none uses Corepack: the yarn release each
    # repository commits is what runs.
    lines = [line for step in steps(action) for line in typed_lines(step)]
    setting_up = first_step(action, lambda step: "yarn setup" in typed_lines(step))

    assert [line for line in lines if re.search(r"\buv\s+sync\b|\bcorepack\b|^yarn(\s+install)?$", line)] == []
    assert setting_up > first_step(action, lambda step: str(step.get("uses", "")).startswith("actions/setup-node@"))
    assert setting_up > first_step(action, installs_node)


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
def test_each_action_installs_yarns_launcher_as_a_developer_does(action):
    # bao-base's bin/install-node finds the Node setup-node installed at the pin, and installs yarn's launcher in it, as
    # it does on a developer's computer. No step installs the launcher itself.
    lines = [line for step in steps(action) for line in typed_lines(step)]

    assert len([step for step in steps(action) if installs_node(step)]) == 1
    assert [line for line in lines if "npm install" in line] == []
