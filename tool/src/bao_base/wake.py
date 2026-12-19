"""`yarn wake`: Wake, from the repository's own environment, with the arguments as typed: `run wake detect all src`.

The repository's pyproject.toml names eth-wake, and `yarn setup` builds the repository's environment from its lock with
`uv sync --locked`, so the Wake that runs is the version the lock records. This starts that environment's `wake` by
its path, as `run` starts a tool: with what `uv run` gives a program (bao_base.uv_environment), and ending as Wake
ended, with its exit code or by the signal that ended it (bao_base.program). A `wake` elsewhere on the PATH, such as
one installed for the whole computer, is never run: nothing records its version. Where the environment holds no
`wake`, this stops and names the path. It installs nothing.

The repository is the folder it is run in, as yarn runs a script in the folder of its package.json.
"""

import sys
from pathlib import Path

from bao_base import log, program, uv_environment


@log.entry_point
def main(arguments: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if arguments is None else arguments
    environment = uv_environment.folder(Path.cwd())
    wake = environment / "bin" / "wake"
    if not wake.exists():
        raise log.Failure(
            f"there is no {wake}: `yarn setup` builds the repository's environment from its uv.lock, and Wake is in it "
            "when the lock names eth-wake"
        )
    return program.run([wake, *arguments], env=uv_environment.given_to_a_program(environment))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
