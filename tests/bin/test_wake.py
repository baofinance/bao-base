"""Tests for `run wake`: Wake from the repository's own environment, which `yarn setup` builds from the repository's
lock, started as `run` starts a tool."""

import os

from environment_commands import environment_calls, environment_command

from bao_base import wake


def test_wake_runs_the_repositorys_own_wake_with_the_arguments_as_typed(tmp_path, monkeypatch, recording_stub):
    # The wake that runs is the repository environment's, the version its lock records, given what `uv run` gives a
    # program: the environment in VIRTUAL_ENV, and its commands first on the PATH. A wake elsewhere on the PATH, such
    # as one installed for the whole computer, is not run.
    repository = tmp_path.resolve()
    elsewhere = recording_stub("wake")
    environment = repository / ".venv"
    environment_command(environment, "wake")
    monkeypatch.chdir(repository)
    monkeypatch.setenv("PATH", elsewhere.environ["PATH"])
    monkeypatch.delenv("UV_PROJECT_ENVIRONMENT", raising=False)

    status = wake.main(["detect", "all", "src"])

    assert status == 0
    [call] = environment_calls(environment)
    assert call["arguments"] == ["detect", "all", "src"]
    assert call["environment"]["VIRTUAL_ENV"] == str(environment)
    assert call["environment"]["PATH"] == f"{environment / 'bin'}{os.pathsep}{elsewhere.environ['PATH']}"
    assert elsewhere.calls() == []


def test_a_wake_only_elsewhere_on_the_path_is_not_run(tmp_path, monkeypatch, recording_stub, capsys):
    # With no wake in the repository's environment, the tool stops and names the path it looked for. It does not run
    # a wake from elsewhere on the PATH, whose version nothing records.
    repository = tmp_path.resolve()
    elsewhere = recording_stub("wake")
    monkeypatch.chdir(repository)
    monkeypatch.setenv("PATH", elsewhere.environ["PATH"])
    monkeypatch.delenv("UV_PROJECT_ENVIRONMENT", raising=False)

    status = wake.main(["detect", "all"])

    assert status == 1
    assert str(repository / ".venv" / "bin" / "wake") in capsys.readouterr().err
    assert elsewhere.calls() == []


def test_wakes_exit_status_is_the_tools(tmp_path, monkeypatch):
    # Wake's findings end it with a status of its own, which reaches the caller unchanged.
    repository = tmp_path.resolve()
    environment_command(repository / ".venv", "wake", body="sys.exit(3)")
    monkeypatch.chdir(repository)
    monkeypatch.delenv("UV_PROJECT_ENVIRONMENT", raising=False)

    assert wake.main(["detect", "all"]) == 3


def test_a_relative_project_environment_is_found_in_the_repository(tmp_path, monkeypatch):
    # uv reads an environment that UV_PROJECT_ENVIRONMENT names by a relative path from the project's folder, which is
    # the repository the tool runs in.
    repository = tmp_path.resolve()
    environment = repository / "elsewhere-environment"
    environment_command(environment, "wake")
    monkeypatch.chdir(repository)
    monkeypatch.setenv("UV_PROJECT_ENVIRONMENT", "elsewhere-environment")

    status = wake.main(["detect", "all"])

    assert status == 0
    assert [call["arguments"] for call in environment_calls(environment)] == [["detect", "all"]]
