"""Tests for the sizes build `run sizes` makes, built by forge_sizes: the forge command it hands forge, and
which of forge's exits fail the run.

The command is built by a function and tested as a value. The entry point is then run from a throwaway working
directory with a stub `forge` first on PATH, which records its arguments, prints a size table and exits as the
test says. Each test names the single behavior it verifies.
"""

import os
import pathlib
import shlex
import subprocess
import sys

from bao_base import forge_sizes

_SIZES = pathlib.Path(sys.executable).parent / "bao-sizes"

# The line forge 1.x prints on standard error, and its exit status 1, when a contract exceeds EIP-170's runtime limit.
_OVER_THE_LIMIT = "Error: some contracts exceed the runtime size limit (EIP-170: 24576 bytes)"

_STUB_FORGE = """#!/usr/bin/env bash
printf '%s\\n' "$@" > "$STUB_FORGE_RECORD"
echo "| Contract | Runtime Size (B) | Initcode Size (B) | Runtime Margin (B) | Initcode Margin (B) |"
printf '%s' "$STUB_FORGE_STDERR" >&2
exit "$STUB_FORGE_STATUS"
"""


def _sizes_run(tmp_path: pathlib.Path, status: int, stderr: str) -> dict:
    """Run bao-sizes with a stub forge on PATH that writes `stderr` to standard error and exits with `status`; the
    run's exit status, what it printed on each stream, and the arguments forge was called with."""
    stub_dir = tmp_path / "stub"
    stub_dir.mkdir()
    stub = stub_dir / "forge"
    stub.write_text(_STUB_FORGE)
    stub.chmod(0o755)
    work = tmp_path / "work"
    work.mkdir()
    record = tmp_path / "argv.txt"
    environ = {
        **os.environ,
        "PATH": f"{stub_dir}{os.pathsep}{os.environ['PATH']}",
        "STUB_FORGE_RECORD": str(record),
        "STUB_FORGE_STATUS": str(status),
        "STUB_FORGE_STDERR": stderr,
    }
    result = subprocess.run(
        [str(_SIZES)], cwd=work, env=environ, capture_output=True, text=True, check=False
    )
    return {
        "status": result.returncode,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "argv": record.read_text().splitlines(),
    }


def test_the_sizes_build_starts_from_empty_folders_of_its_own():
    """The build empties its own artifact and cache folders before compiling, so no artifact of a source since
    moved or deleted reaches the table; the folder it builds into is the one the extract reads."""
    forge = forge_sizes.command({}, [])

    assert forge[:2] == ["forge", "build"]
    assert "--sizes" in forge
    assert "--force" in forge
    assert forge[forge.index("--out") + 1] == "out/_sizes"
    assert forge[forge.index("--cache-path") + 1] == "cache/_sizes"
    assert forge_sizes.BUILD == "out/_sizes"


def test_the_sizes_build_compiles_the_deployable_sources_and_the_size_fakes():
    """The build compiles src, script and test/_sizes, the folders whose contracts the table can show."""
    forge = forge_sizes.command({}, [])

    assert forge[-3:] == ["src", "test/_sizes", "script"]


def test_the_entry_point_hands_forge_the_command(tmp_path):
    """bao-sizes runs forge with the command forge_sizes builds, said first, and forge's table reaches standard
    output."""
    seen = _sizes_run(tmp_path, status=0, stderr="")

    assert seen["argv"] == forge_sizes.command({}, [])[1:]
    assert "| Contract |" in seen["stdout"]
    assert seen["stderr"].splitlines() == [f"INFO  + {shlex.join(forge_sizes.command({}, []))}"]
    assert seen["status"] == 0


def test_a_contract_over_the_size_limit_does_not_fail_the_run(tmp_path):
    """forge exits 1 when a contract exceeds the runtime size limit. That contract is a row of the table, with a
    negative margin, so the run succeeds and forge's error line is still shown, a warning's further line."""
    seen = _sizes_run(tmp_path, status=1, stderr=_OVER_THE_LIMIT + "\n")

    assert seen["status"] == 0
    assert seen["stderr"].splitlines()[1:] == ["WARN  forge build exited 1", f"      {_OVER_THE_LIMIT}"]


def test_any_other_forge_error_fails_the_run(tmp_path):
    """A compile error fails the run with forge's exit status, its error shown as an error's further line."""
    seen = _sizes_run(tmp_path, status=1, stderr="Error: Compiler run failed:\n")

    assert seen["status"] == 1
    error = seen["stderr"].splitlines()[1:]
    assert error[0].startswith("ERROR "), seen["stderr"]
    assert error[1:] == ["      forge build exited 1", "      Error: Compiler run failed:"]


def test_another_error_beside_the_size_limit_fails_the_run(tmp_path):
    """A contract over the size limit does not excuse a second error in the same run."""
    seen = _sizes_run(tmp_path, status=1, stderr=_OVER_THE_LIMIT + "\nError: Compiler run failed:\n")

    assert seen["status"] == 1


def test_verbosity_follows_bao_base_verbosity():
    """BAO_BASE_VERBOSITY=2 gives forge -vv; unset, forge gets -v."""
    assert forge_sizes.command({"BAO_BASE_VERBOSITY": "2"}, [])[2] == "-vv"
    assert forge_sizes.command({}, [])[2] == "-v"


if __name__ == "__main__":
    raise SystemExit("Run this test with pytest or python -m pytest")
