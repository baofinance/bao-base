"""Run a project's optional package.json script, when the project defines it.

The test-foundry action offers a project two of these: `debug` before the slow steps, `wtf` at the end. A project adds
its own diagnostics and its own checks as package.json scripts, without adding a step to the workflow it copies from
bao-base: a copy may differ only in where the action lives and in the env block carrying its secrets, and
workflow_copy reports any other difference.

The two differ in what output means. For a diagnostic it is information, and the script's exit status is the only
verdict. Checks print nothing when all is well, so for them the output is the verdict: `--output-means-failure`.

It is a tool, not shell inside action.yml: shell inside a step runs only on GitHub, where no test reaches it and
`run CI` cannot replay it.
"""

import argparse
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

from bao_base import log

LOGGER = logging.getLogger("bao_base.optional_yarn_script")


def main(argv: list[str] | None = None) -> int:
    log.configure(os.environ, sys.stderr)
    parser = argparse.ArgumentParser(prog="optional-yarn-script", description=__doc__.partition("\n")[0])
    parser.add_argument("script_name", help="the package.json script to run, when the project defines it")
    parser.add_argument("--output-means-failure", action="store_true", help="fail when the script prints anything")
    arguments = parser.parse_args(argv)
    name = arguments.script_name

    # An absent package.json and an absent script are reported apart: "no 'debug' script in package.json" sends a
    # reader looking for a key in a file that is not there.
    package_json = Path("package.json")
    if not package_json.is_file():
        print(f"{name}: no package.json in {Path.cwd()}, so there is no optional '{name}' script to run")
        return 0
    # A package.json that cannot be read is an error, never an absent script, which would report a broken project as
    # a healthy one with nothing to run.
    try:
        scripts = json.loads(package_json.read_text()).get("scripts") or {}
    except json.JSONDecodeError as error:
        LOGGER.error(f"package.json in {Path.cwd()} is not valid JSON: {error}")
        return 1
    if name not in scripts:
        print(f"{name}: no '{name}' script in package.json, which is fine — it is an optional script")
        return 0

    if not arguments.output_means_failure:
        # Information: shown as it is printed, and the script's exit status is the only verdict.
        status = subprocess.run(["yarn", name], check=False).returncode
        if status != 0:
            LOGGER.error(f"{name}: 'yarn {name}' failed, exiting {status}")
        return status

    # Captured, because printing anything is the verdict. Shown before anything is decided, so a script that explains
    # its failure and then exits non-zero keeps its explanation.
    completed = subprocess.run(["yarn", name], stdout=subprocess.PIPE, text=True, check=False)
    output = completed.stdout.rstrip("\n")
    if output:
        print(output)
    if completed.returncode != 0:
        LOGGER.error(f"{name}: 'yarn {name}' itself failed, exiting {completed.returncode}")
        return completed.returncode
    if output:
        print(f"{name}: issues detected by 'yarn {name}'")
        return 1
    print(f"{name}: no issues detected by 'yarn {name}'")
    return 0
