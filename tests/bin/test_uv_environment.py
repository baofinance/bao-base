"""Tests for the projects whose Python environments `yarn setup` builds and `yarn doctor` checks: bao-base's, every
bao-base tool's, and the repository's own where it has one; for bao-base's uv, which bao-base installs in its own folder
at the version its uv.toml pins; and for the uv `run` hands the tool it starts."""

import json
import os
import sys
from pathlib import Path

import pytest

from bao_base import log, uv_environment

# A stand-in for curl: it records its arguments, then writes a stand-in for uv's installer where `-o` names, or exits
# with the status the test gives it.
_CURL = """#!{python}
import json, sys
with open({record!r}, "a") as record:
    record.write(json.dumps(sys.argv[1:]) + "\\n")
if {exit_code}:
    sys.exit({exit_code})
with open(sys.argv[sys.argv.index("-o") + 1], "w") as installer:
    installer.write({installer!r})
"""

# A stand-in for uv's installer: like the real one, run with UV_UNMANAGED_INSTALL, it puts uv in that folder. Then it
# exits with the status the test gives it.
_INSTALLER = """#!/bin/sh
mkdir -p "$UV_UNMANAGED_INSTALL"
printf 'installed with UV_UNMANAGED_INSTALL=%s\\n' "$UV_UNMANAGED_INSTALL" > "$UV_UNMANAGED_INSTALL/uv"
chmod +x "$UV_UNMANAGED_INSTALL/uv"
exit {exit_code}
"""


def project(folder: Path) -> Path:
    """`folder`, made a uv project: it holds a pyproject.toml. Returns it."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "pyproject.toml").write_text('[project]\nname = "scratch"\nversion = "0"\n')
    return folder


def pinning(folder: Path, required: str | None) -> Path:
    """`folder`, a bao-base whose uv.toml holds `required-version = "<required>"`, or no required-version when it is
    None. Returns it."""
    folder.mkdir(parents=True, exist_ok=True)
    setting = "" if required is None else f'required-version = "{required}"\n'
    (folder / "uv.toml").write_text(f"# a comment\n{setting}")
    return folder


def curl_on_the_path(tmp_path: Path, monkeypatch, exit_code: int = 0, installer_exit_code: int = 0) -> Path:
    """Puts the stand-in for curl first on the PATH, with the stand-in installer it writes. Returns its record."""
    folder = tmp_path / "curl-stand-in"
    folder.mkdir()
    record = folder / "calls.jsonl"
    curl = folder / "curl"
    curl.write_text(
        _CURL.format(
            python=sys.executable,
            record=str(record),
            exit_code=exit_code,
            installer=_INSTALLER.format(exit_code=installer_exit_code),
        )
    )
    curl.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    return record


def curl_calls(record: Path) -> list[list[str]]:
    """The arguments of each call of the stand-in for curl; none when it was not called."""
    if not record.exists():
        return []
    return [json.loads(line) for line in record.read_text().splitlines()]


def test_the_projects_are_bao_bases_and_the_repositorys_own(tmp_path):
    # A repository whose top folder has a pyproject.toml has a Python environment of its own. bao-base's comes first:
    # its tools run the steps that follow.
    bao_base = project(tmp_path / "repository" / "lib" / "bao-base")
    top = project(tmp_path / "repository")

    assert uv_environment.projects(top, bao_base) == [bao_base, top]


def test_a_repository_without_a_pyproject_has_bao_bases_alone(tmp_path):
    # No pyproject.toml in the top folder: the repository has no Python environment of its own.
    bao_base = project(tmp_path / "repository" / "lib" / "bao-base")
    top = tmp_path / "repository"

    assert uv_environment.projects(top, bao_base) == [bao_base]


def test_bao_base_is_one_project_by_any_path(tmp_path):
    # Typed in bao-base itself, the repository is bao-base: one project, however each path reaches it.
    bao_base = project(tmp_path / "bao-base")
    link = tmp_path / "link"
    link.symlink_to(bao_base)

    assert uv_environment.projects(link, bao_base) == [bao_base]
    assert uv_environment.projects(bao_base, link) == [link]


def test_bao_bases_uv_is_installed_at_the_pinned_version_where_missing(tmp_path, monkeypatch):
    # bao-base's uv is the version required-version in its uv.toml names, in its folder's .uv/<version>. Where it is
    # missing, uv's installer for that version, downloaded from its versioned address, puts it there, unmanaged
    # (UV_UNMANAGED_INSTALL): no shell profile is changed and no install receipt written. Nothing else is left in .uv.
    bao_base = pinning(tmp_path / "bao-base", "==0.0.2")
    downloads = curl_on_the_path(tmp_path, monkeypatch)

    uv = uv_environment.uv(bao_base)

    assert uv == bao_base / ".uv" / "0.0.2" / "uv"
    assert uv.read_text().startswith("installed with UV_UNMANAGED_INSTALL=/"), uv.read_text()
    assert [call[-1] for call in curl_calls(downloads)] == ["https://astral.sh/uv/0.0.2/install.sh"]
    assert sorted(entry.name for entry in (bao_base / ".uv").iterdir()) == ["0.0.2"]


def test_bao_bases_uv_at_the_pin_is_used_as_it_is(tmp_path, monkeypatch):
    # A uv already in .uv/<version> is bao-base's uv: nothing is downloaded.
    bao_base = pinning(tmp_path / "bao-base", "==0.0.2")
    there = bao_base / ".uv" / "0.0.2" / "uv"
    there.parent.mkdir(parents=True)
    there.write_text("already there\n")
    downloads = curl_on_the_path(tmp_path, monkeypatch)

    assert uv_environment.uv(bao_base) == there
    assert curl_calls(downloads) == []
    assert there.read_text() == "already there\n"


def test_a_new_pin_removes_the_other_versions_uv(tmp_path, monkeypatch):
    # The pin moved: the uv of the version it named before is removed once the new one is installed.
    bao_base = pinning(tmp_path / "bao-base", "==0.0.2")
    (bao_base / ".uv" / "0.0.1").mkdir(parents=True)
    (bao_base / ".uv" / "0.0.1" / "uv").write_text("the version pinned before\n")
    curl_on_the_path(tmp_path, monkeypatch)

    uv_environment.uv(bao_base)

    assert sorted(entry.name for entry in (bao_base / ".uv").iterdir()) == ["0.0.2"]


@pytest.mark.parametrize("required", [">=0.13", "==0.13.*", "0.13.15"])
def test_a_uv_pin_that_is_not_one_version_is_refused(tmp_path, monkeypatch, required):
    # bao-base installs the one version required-version names: a range, or a version without `==`, is refused, with
    # the value read, and nothing is downloaded.
    bao_base = pinning(tmp_path / "bao-base", required)
    downloads = curl_on_the_path(tmp_path, monkeypatch)

    with pytest.raises(log.Failure) as refused:
        uv_environment.uv(bao_base)

    assert str(refused.value) == (
        f"required-version in {bao_base / 'uv.toml'} is {required}, not one version (==<version>): "
        "bao-base installs the one version it names."
    )
    assert curl_calls(downloads) == []


def test_a_uv_toml_without_a_pin_is_refused(tmp_path, monkeypatch):
    # With no required-version, there is no version to install.
    bao_base = pinning(tmp_path / "bao-base", None)
    curl_on_the_path(tmp_path, monkeypatch)

    with pytest.raises(log.Failure) as refused:
        uv_environment.uv(bao_base)

    assert (
        str(refused.value) == f"{bao_base / 'uv.toml'} names no required-version, so there is no uv version to install."
    )


def test_a_download_that_fails_is_reported_and_installs_nothing(tmp_path, monkeypatch):
    # curl could not download the installer: its status and the address are reported, and .uv holds nothing.
    bao_base = pinning(tmp_path / "bao-base", "==0.0.2")
    curl_on_the_path(tmp_path, monkeypatch, exit_code=22)

    with pytest.raises(log.Failure) as failed:
        uv_environment.uv(bao_base)

    assert str(failed.value) == "curl exited 22 downloading uv's installer from https://astral.sh/uv/0.0.2/install.sh"
    assert list((bao_base / ".uv").iterdir()) == []


def test_an_installer_that_fails_is_reported_and_installs_nothing(tmp_path, monkeypatch):
    # The installer failed, though it had written a uv: its status is reported, and .uv holds nothing.
    bao_base = pinning(tmp_path / "bao-base", "==0.0.2")
    curl_on_the_path(tmp_path, monkeypatch, installer_exit_code=1)

    with pytest.raises(log.Failure) as failed:
        uv_environment.uv(bao_base)

    assert str(failed.value) == "uv's installer, from https://astral.sh/uv/0.0.2/install.sh, exited 1"
    assert list((bao_base / ".uv").iterdir()) == []


def test_the_uv_run_hands_on_is_the_one_in_UV(monkeypatch):
    # `run` hands the tool it starts bao-base's uv in UV, as `uv run` hands its own.
    monkeypatch.setenv("UV", "/a/uv")

    assert uv_environment.handed("uv sync --locked") == "/a/uv"


def test_no_UV_is_reported_with_the_command_it_was_for(monkeypatch):
    # A tool started otherwise than through `run` has no UV: the failure names the command it was to run, and what
    # sets UV.
    monkeypatch.delenv("UV", raising=False)

    with pytest.raises(log.Failure) as failed:
        uv_environment.handed("uv sync --locked")

    assert str(failed.value) == (
        "UV is not set, so there is no uv to run `uv sync --locked` with. `run` sets it for the tool it starts."
    )
