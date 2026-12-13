"""Tests for bao_base_run: a command through bao-base's runner, as a person types it from the folder they are in."""

import os

from bao_base import bao_base_run


# The runner's path from here, then the arguments, each quoted as the shell needs: from another folder the path climbs
# to the runner; from the runner's own folder it is `./run`, which the shell runs where a bare `run` it would look up.
def test_typed_is_the_runner_from_here_then_the_arguments_quoted(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert bao_base_run.typed(["verify-batch", "a b.json", "--block", "5"]) == (
        f"{os.path.relpath(bao_base_run.RUN, tmp_path)} verify-batch 'a b.json' --block 5"
    )

    monkeypatch.chdir(bao_base_run.RUN.parent)
    assert bao_base_run.typed(["run-batch", "x.json"]) == f".{os.sep}run run-batch x.json"
