"""Commands in an environment of a test's own, for the tests of a tool that starts a command from an environment, or
that starts several commands in order. Each records its name, its arguments, the folder it ran in and the variables it
was given, then runs the test's Python."""

import json
import sys
from pathlib import Path

from bao_base import BAO_BASE

# A command of an environment: it records its name, its arguments, the folder it runs in and the variables that say
# which environment it runs in, then runs the test's Python.
_COMMAND = """#!{python}
import json, os, sys
seen = {{name: os.environ.get(name) for name in ("VIRTUAL_ENV", "PATH", "UV", "PYTHONUNBUFFERED")}}
call = {{"command": {name!r}, "arguments": sys.argv[1:], "folder": os.getcwd(), "environment": seen}}
with open({record!r}, "a") as record:
    record.write(json.dumps(call) + "\\n")
{body}
"""


def environment_command(environment: Path, name: str, body: str = "") -> None:
    """Puts the command `name` in `environment`/bin. It records each call (`environment_calls`), then runs the Python
    `body`. The commands of one environment share one record, so their calls are in the order they were made."""
    (environment / "bin").mkdir(parents=True, exist_ok=True)
    command = environment / "bin" / name
    command.write_text(
        _COMMAND.format(python=sys.executable, name=name, record=str(environment / "calls.jsonl"), body=body)
    )
    command.chmod(0o755)


def yarn_at_the_pin(environment: Path, body: str = "") -> None:
    """yarn in `environment`/bin, as `environment_command` makes a command: it answers `--version` with the version
    packageManager in bao-base's package.json names, as the release .yarnrc.yml names answers it, and runs `body` for
    any other call."""
    pinned = json.loads((BAO_BASE / "package.json").read_text())["packageManager"].removeprefix("yarn@")
    environment_command(
        environment, "yarn", f"if sys.argv[1:] == ['--version']:\n    print({pinned!r})\n    sys.exit(0)\n{body}"
    )


def node_stand_ins(environment: Path) -> None:
    """Stand-ins for node and npm in `environment`/bin, for a tool that runs bin/install-node, as `yarn setup` does: node
    is the version bao-base's .nvmrc pins, and npm's global folder holds yarn's launcher, so install-node installs
    nothing. Each records its calls with the environment's other commands."""
    pinned = (BAO_BASE / ".nvmrc").read_text().strip()
    environment_command(environment, "node", f"print('v{pinned}')")
    prefix = environment / "global"
    (prefix / "bin").mkdir(parents=True)
    (prefix / "bin" / "yarn").touch()
    environment_command(environment, "npm", f"print({str(prefix)!r})")


# The calls bin/install-node makes to the stand-ins of `node_stand_ins`, where Node and yarn's launcher are bao-base's:
# it asks node its version, and npm its global folder. Each runs in bao-base's folder.
NOTHING_TO_INSTALL = [("node", ["--version"], str(BAO_BASE)), ("npm", ["prefix", "--global"], str(BAO_BASE))]


def called(environment: Path) -> list[tuple[str, list[str], str]]:
    """Each call of a command in `environment`, in order: the command, its arguments, and the folder it ran in."""
    return [(call["command"], call["arguments"], call["folder"]) for call in environment_calls(environment)]


def environment_calls(environment: Path) -> list[dict]:
    """Each call of a command in `environment`, in order: the command, its arguments, the folder it ran in, and the
    variables it saw."""
    record = environment / "calls.jsonl"
    if not record.exists():
        return []
    return [json.loads(line) for line in record.read_text().splitlines()]
