"""bao_base.yarn_release: the yarn version bao-base pins, in packageManager in its package.json, and the yarn that runs
in a folder, as `yarn --version` there says it."""

import json
import os
import shutil
from pathlib import Path

import pytest
from environment_commands import called, environment_command

from bao_base import log, yarn_release


def a_bao_base(folder: Path, package_manager: str | None) -> Path:
    """A folder with a package.json whose packageManager is `package_manager`, or with none where that is None."""
    folder.mkdir()
    fields = {"name": "bao-base"} if package_manager is None else {"packageManager": package_manager}
    (folder / "package.json").write_text(json.dumps(fields))
    return folder


def test_the_pinned_yarn_is_the_version_package_manager_names(tmp_path):
    # packageManager names yarn and one version, `yarn@<version>`, as `yarn set version` writes it.
    bao_base = a_bao_base(tmp_path / "bao-base", "yarn@4.14.1")

    assert yarn_release.pinned(bao_base) == "4.14.1"


@pytest.mark.parametrize("package_manager", ["yarn@^4", "yarn@4.14", "pnpm@9.0.0", "yarn@4.14.1+sha224.0123abcd"])
def test_a_package_manager_that_is_not_one_yarn_version_is_refused(tmp_path, package_manager):
    # bao-base runs one yarn release, the one `yarn set version` installs: a range, another package manager, or a
    # version with more after it names no release to install.
    bao_base = a_bao_base(tmp_path / "bao-base", package_manager)

    with pytest.raises(log.Failure) as refused:
        yarn_release.pinned(bao_base)

    assert str(refused.value) == (
        f"packageManager in {bao_base / 'package.json'} is {package_manager}, not one yarn version "
        "(yarn@<version>): bao-base runs the one release it names."
    )


def test_a_package_json_without_a_package_manager_is_refused(tmp_path):
    # Without packageManager there is no yarn version for `yarn lock` to install, or for `yarn setup` to compare with.
    bao_base = a_bao_base(tmp_path / "bao-base", None)

    with pytest.raises(log.Failure) as refused:
        yarn_release.pinned(bao_base)

    assert (
        str(refused.value)
        == f"{bao_base / 'package.json'} names no packageManager, so there is no yarn version to run."
    )


def test_the_running_yarn_is_what_yarn_version_says_in_the_folder(tmp_path, monkeypatch):
    # yarn runs the release the yarnPath of the folder's .yarnrc.yml names, whatever packageManager says: the version
    # is asked of yarn, in that folder.
    stand_ins = tmp_path / "stand-ins"
    environment_command(stand_ins, "yarn", "print('4.9.1')")
    monkeypatch.setenv("PATH", f"{stand_ins / 'bin'}{os.pathsep}{os.environ['PATH']}")

    assert yarn_release.running(tmp_path) == "4.9.1"
    assert called(stand_ins) == [("yarn", ["--version"], str(tmp_path))]


def test_a_yarn_version_that_fails_stops_the_run_with_what_it_said(tmp_path, monkeypatch):
    # A yarn that cannot say its version, such as one whose yarnPath names a release that is not there, stops the run,
    # with yarn's status and what it said.
    stand_ins = tmp_path / "stand-ins"
    environment_command(stand_ins, "yarn", "print('Internal Error: no release'); sys.exit(7)")
    monkeypatch.setenv("PATH", f"{stand_ins / 'bin'}{os.pathsep}{os.environ['PATH']}")

    with pytest.raises(log.Failure) as stopped:
        yarn_release.running(tmp_path)

    assert str(stopped.value) == f"yarn --version exited 7 in {tmp_path}\nInternal Error: no release"


def test_running_names_install_node_where_there_is_no_yarn(tmp_path, monkeypatch):
    # With no yarn on the PATH there is no yarn to ask its version: the run stops, saying so, and naming what installs
    # yarn's launcher, bao-base's bin/install-node, and in which Node.
    elsewhere = [entry for entry in os.environ["PATH"].split(os.pathsep) if shutil.which("yarn", path=entry) is None]
    monkeypatch.setenv("PATH", os.pathsep.join(elsewhere))

    with pytest.raises(log.Failure) as stopped:
        yarn_release.running(tmp_path)

    assert str(stopped.value) == (
        "There is no yarn on the PATH. bao-base's bin/install-node installs yarn's launcher in the Node bao-base's "
        ".nvmrc pins, so yarn is on the PATH wherever that Node is."
    )


def test_a_yarn_other_than_the_pinned_one_is_refused_with_both_versions_and_yarn_lock(tmp_path):
    # The refusal names the folder, the yarn that runs there, the version packageManager names, and the command that
    # installs that release: `yarn lock`, in bao-base. A repository that uses bao-base runs bao-base's release through
    # links, so the release moves in bao-base.
    bao_base = a_bao_base(tmp_path / "bao-base", "yarn@4.14.1")

    refusal = yarn_release.refused(bao_base, tmp_path, "4.9.1", "4.14.1")

    assert str(refusal) == (
        f"yarn 4.9.1 runs in {tmp_path}, and packageManager in {bao_base / 'package.json'} names yarn@4.14.1. "
        "yarn lock, typed in bao-base, installs that release."
    )
