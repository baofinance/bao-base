"""fmt-python: ruff's formatter over the paths given, and what a run shows.

Each test runs fmt-python's entry point on files written for it, with the ruff of bao-base's environment.
"""

import os
import subprocess
import sys
from pathlib import Path

# the folder of the environment's commands, which holds fmt-python's entry point and the ruff it runs
ENVIRONMENT = Path(sys.executable).parent
ENTRY_POINT = ENVIRONMENT / "bao-fmt-python"


def test_ruff_is_named_before_its_report(tmp_path):
    # A line naming ruff and its version, as ruff reports them, comes before what ruff says.
    (tmp_path / "subject.py").write_text("count = 1\n")
    ruff = subprocess.run([str(ENVIRONMENT / "ruff"), "--version"], capture_output=True, text=True, check=True)

    done = subprocess.run(
        [str(ENTRY_POINT), "subject.py"],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        # fmt-python's own line is logged at the default verbosity; a quiet run of the suite exports a lower one
        env={**os.environ, "BAO_BASE_VERBOSITY": "0"},
    )

    assert done.returncode == 0, done.stdout
    assert done.stdout == f"INFO  {ruff.stdout.strip()}\n1 file already formatted\n"
