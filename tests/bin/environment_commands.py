"""Commands in an environment of a test's own, for the tests of a tool that starts a command from an environment. Each
records its arguments and the variables it was given, then runs the test's Python."""

import json
import sys
from pathlib import Path

# A command of an environment: it records its arguments and the variables that say which environment it runs in, then
# runs the test's Python.
_COMMAND = """#!{python}
import json, os, sys
seen = {{name: os.environ.get(name) for name in ("VIRTUAL_ENV", "PATH", "UV", "PYTHONUNBUFFERED")}}
with open({record!r}, "a") as record:
    record.write(json.dumps({{"arguments": sys.argv[1:], "environment": seen}}) + "\\n")
{body}
"""


def environment_command(environment: Path, name: str, body: str = "") -> None:
    """Puts the command `name` in `environment`/bin. It records each call (`environment_calls`), then runs the Python
    `body`."""
    (environment / "bin").mkdir(parents=True, exist_ok=True)
    command = environment / "bin" / name
    command.write_text(_COMMAND.format(python=sys.executable, record=str(environment / "calls.jsonl"), body=body))
    command.chmod(0o755)


def environment_calls(environment: Path) -> list[dict]:
    """Each call of a command in `environment`, in order: its arguments, and the variables it saw."""
    record = environment / "calls.jsonl"
    if not record.exists():
        return []
    return [json.loads(line) for line in record.read_text().splitlines()]
