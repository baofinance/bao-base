"""Lint or format bash scripts, with the shellcheck and shfmt bao-base's environment pins.

`--lint` runs shellcheck, then bao-base's command-substitution check, over every file. Both report, and a finding of
either fails the run. `--check`, the default, shows what shfmt would change, and fails when it would change
anything. `--write` formats each file in place. Both indent by two spaces, a case's arms included. Any other
argument starting with `-` is passed to the tool the mode runs.

A path that is a folder is searched for bash files: a name ending in one of EXTENSIONS, or a first line starting
with one of SHEBANGS. Neither search enters EXCLUDED_FOLDERS. A path that is a file is checked whatever its name.
Without a path, each of CONVENTIONAL_FOLDERS that exists is searched. A file is named as it was found: relative
when the path given was relative.

`.lint-bash-ignore`, in the working directory, names a file per line to leave unchecked; `#` starts a comment. A
listed file that does not exist fails the run before anything is checked, so the list cannot outlive what it
excuses.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

from rich.console import Console

from bao_base import log
from bao_base.checks import THEME

LOGGER = logging.getLogger(__name__)

EXTENSIONS = (".sh", ".bash", ".bats")
SHEBANGS = (
    "#!/bin/bash",
    "#!/usr/bin/env bash",
    "#!/bin/sh",
    "#!/usr/bin/env sh",
    "#!/usr/bin/env bats",
    "#!lib/bao-base/run",
)
# Other repositories' files, and git's own.
EXCLUDED_FOLDERS = frozenset({".git", "node_modules", "lib"})
# The folders bao-base and the repositories that use it keep scripts in.
CONVENTIONAL_FOLDERS = ("bin", "script", "scripts", "test", "tests")
IGNORE_FILE = ".lint-bash-ignore"

# The environment's own bin folder, beside its Python, which holds the shellcheck and shfmt pyproject.toml pins:
# they run whatever is on PATH.
_TOOLS = Path(sys.executable).parent
_SHELLCHECK_SETTINGS = (
    "--external-sources",
    "--shell=bash",
    "--enable=all",
    # SC2310 and SC2312: a function, or a command whose status is masked, under `set -e`. SC2239: a shebang that
    # does not start with `/`, as `#!lib/bao-base/run` does. SC2096: a shebang with more than one word after the
    # program, as `#!/usr/bin/env bash -e` has.
    "--exclude=SC2310,SC2312,SC2239,SC2096",
    "--severity=warning",
)
_SHFMT_STYLE = ("--indent=2", "--case-indent")

# A command substitution: a `$(` that is not the `$((` of an arithmetic expansion, which runs no command.
_SUBSTITUTION = re.compile(r"\$\([^(]")
# A line whose substitution is not a finding: an assignment, whose status the next line can check; a status checked
# by `|| exit` or `|| return`; a comment. The disable comment holds `=`, so it is an assignment's case.
_HANDLED = re.compile(r"=|\|\| (exit|return)|^\s*#")
_DISABLE = "# lint-bash disable=command-substitution"


def _version(tool: str) -> str:
    """The version the environment's `tool` reports."""
    said = subprocess.run([str(_TOOLS / tool), "--version"], capture_output=True, text=True, check=True).stdout
    version = re.search(r"\d+\.\d+\.\d+", said)
    if version is None:
        raise log.Failure(f"{tool} --version said {said!r}, which holds no version")
    return version.group()


@log.entry_point
def main() -> int:
    parser = argparse.ArgumentParser(prog="lint-bash", description=__doc__, allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--lint", dest="mode", action="store_const", const="lint", help="run the linters")
    modes.add_argument("--check", dest="mode", action="store_const", const="check", help="show what shfmt changes")
    modes.add_argument("--write", dest="mode", action="store_const", const="write", help="format the files")
    parser.set_defaults(mode="check")
    parser.add_argument("paths", nargs="*", help="a folder to search, or a file to check")
    arguments, flags = parser.parse_known_intermixed_args()

    # Each path given, or each conventional folder there is. A dict keeps the order found, and each file once.
    found: dict[str, None] = {}
    for given in arguments.paths or [folder for folder in CONVENTIONAL_FOLDERS if Path(folder).is_dir()]:
        if not Path(given).is_dir():
            found[given] = None
            continue
        for folder, subfolders, names in os.walk(given):
            subfolders[:] = sorted(name for name in subfolders if name not in EXCLUDED_FOLDERS)
            for name in sorted(names):
                path = os.path.join(folder, name)
                if name.endswith(EXTENSIONS):
                    found[path] = None
                    continue
                if not os.path.isfile(path):
                    continue
                with open(path, "rb") as file:
                    first_line = file.readline().decode(errors="replace")
                if first_line.startswith(SHEBANGS):
                    found[path] = None

    files = list(found)
    ignore_file = Path(IGNORE_FILE)
    if ignore_file.is_file():
        entries = [line.split("#", 1)[0].strip() for line in ignore_file.read_text().splitlines()]
        entries = [entry for entry in entries if entry]
        if missing := [entry for entry in entries if not Path(entry).exists()]:
            raise log.Failure("\n".join([f"{IGNORE_FILE} names files that do not exist:", *missing]))
        # Compared resolved: a search given an absolute path finds a file by one, and the list names it relatively.
        ignored = {Path(entry).resolve() for entry in entries}
        files = [file for file in files if Path(file).resolve() not in ignored]

    if not files:
        LOGGER.info("no bash files to check")
        return 0

    if arguments.mode != "lint":
        LOGGER.info(f"shfmt {_version('shfmt')}")
        option = "--diff" if arguments.mode == "check" else "--write"
        status = subprocess.run([str(_TOOLS / "shfmt"), option, *flags, *_SHFMT_STYLE, *files]).returncode
        if status != 0:
            raise log.Failure(f"shfmt {option} exited {status}")
        return 0

    LOGGER.info(f"shellcheck {_version('shellcheck')}")
    problems = []
    status = subprocess.run([str(_TOOLS / "shellcheck"), *_SHELLCHECK_SETTINGS, *flags, *files]).returncode
    if status != 0:
        problems.append(f"shellcheck exited {status}")

    # shellcheck does not report a command substitution whose exit status nothing checks: `set -e` does not stop at
    # its failure, so the script runs on. Each is printed as shellcheck prints a finding.
    console = Console(theme=THEME, markup=False, highlight=False, soft_wrap=True)
    substitutions = 0
    for file in files:
        for number, line in enumerate(Path(file).read_text(errors="replace").splitlines(), 1):
            code = line.rstrip()
            if not _SUBSTITUTION.search(code) or _HANDLED.search(code):
                continue
            substitutions += 1
            column = code.index("$(")
            console.print(f"In {file} line {number}:", style="bold")
            console.print(f"  {code}")
            console.print(f"  {' ' * column}^{'-' * (len(code) - column - 1)}", style="failed.detail")
            console.print(
                f"  {' ' * column} warning: Command substitution used as argument without error checking",
                style="failed.detail",
            )
            console.print(f"  if this is an acceptable use of command substitution, end the line with {_DISABLE}")
            console.print()
    if substitutions:
        problems.append(f"the command-substitution check found {substitutions}")

    if problems:
        raise log.Failure("; ".join(problems))
    return 0


if __name__ == "__main__":
    sys.exit(main())
