"""The sizes build `yarn sizes` makes: forge's contract size table, compiled from empty folders so that every
machine measures the sources CI measures.

The build has folders of its own, BUILD and CACHE. `--force` empties both before compiling, so no artifact of a
source since moved or deleted reaches the table, and the other builds' folders are left alone. extract_sizes
reads each contract's source from BUILD alone.

forge exits 1 when a contract exceeds EIP-170's runtime size limit, and prints the table all the same. That
contract is a row of the table, with a negative margin, so the run succeeds. Any other error fails it.
"""

import os
import shlex
import subprocess
import sys
from collections.abc import Mapping, Sequence

from bao_base.forge_test_runs import verbosity

BUILD = "out/_sizes"
CACHE = "cache/_sizes"

# What forge prints on standard error, alone, when the only error is a contract over the runtime size limit.
_OVER_THE_SIZE_LIMIT = "Error: some contracts exceed the runtime size limit (EIP-170: 24576 bytes)"


def command(environ: Mapping[str, str], arguments: Sequence[str]) -> list[str]:
    """The forge command of the sizes build, with the caller's `arguments` before the folders it compiles."""
    return [
        "forge",
        "build",
        verbosity(environ, "-v"),
        "--sizes",
        "--force",
        "--out",
        BUILD,
        "--cache-path",
        CACHE,
        "--deny",
        "never",
        "--no-dynamic-test-linking",
        *arguments,
        "src",
        "test/_sizes",
        "script",
    ]


def main(arguments: Sequence[str] | None = None) -> int:
    """Make the sizes build with the caller's `arguments`, by default the command line's; 0 when forge succeeds or
    its only error is a contract over the size limit, else forge's exit status."""
    forge = command(os.environ, sys.argv[1:] if arguments is None else arguments)
    print("+ " + shlex.join(forge), file=sys.stderr, flush=True)
    finished = subprocess.run(forge, stderr=subprocess.PIPE, text=True, check=False)
    sys.stderr.write(finished.stderr)
    errors = [line for line in finished.stderr.splitlines() if line.startswith("Error")]
    if finished.returncode != 0 and errors == [_OVER_THE_SIZE_LIMIT]:
        return 0
    return finished.returncode
