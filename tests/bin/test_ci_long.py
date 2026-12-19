"""
Tests for CI-long - test-long and then CI, into one log, for overnight.

Driven end to end through the stand-in `run` in conftest, which runs the real test-long when asked, so
the hand-over of the log between the two is exercised as it happens in a real run.
"""

import re
import signal


def test_a_test_long_a_signal_ended_ends_ci_long_by_that_signal_before_ci(bao_base):
    # a Ctrl-C ends a run the same way: the night stops there, and whatever started CI-long learns how
    result = bao_base.run_script("CI-long", signal_commands=["test"])
    assert result.returncode == -signal.SIGTERM, result.stderr
    assert bao_base.calls("CI") == []


def test_test_long_runs_first_with_the_arguments_then_CI(bao_base):
    bao_base.run_script("CI-long", "--match-path", "test/A.t.sol")
    commands = [call["argv"][0] for call in bao_base.calls()]
    assert commands == ["test-long", "test", "test", "test", "CI"]
    for call in bao_base.calls("test"):
        assert call["argv"][-2:] == ["--match-path", "test/A.t.sol"]
    # CI carries on past each failing step, so the morning has every failure, not only the first
    assert bao_base.calls("CI")[0]["argv"] == ["CI", "--keep-going"]


def test_run_is_reached_inside_bao_base_where_its_directory_is_dot(bao_base):
    # "./run" must not collapse to a bare "run", which PATH lookup hands to yarn's own `run`
    result = bao_base.run_script("CI-long", in_bao_base=True)
    assert "decoy run on PATH" not in result.stdout
    assert [call["argv"][0] for call in bao_base.calls()] == ["test-long", "test", "test", "test", "CI"]
    assert result.returncode == 0


def test_test_long_and_CI_share_one_new_timestamped_log(bao_base):
    result = bao_base.run_script("CI-long")
    (log_name,) = bao_base.logs()
    assert re.fullmatch(r"CI-long-\d{8}-\d{6}\.log", log_name)
    assert bao_base.calls("test-long")[0]["argv"][1:3] == ["--log-file", f"tmp/{log_name}"]
    log = (bao_base.work / "tmp" / log_name).read_text()
    assert log.index("output of run test --fuzz-seed 1\n") < log.index("output of run CI --keep-going\n")
    assert "output of run CI" in result.stdout
    # the run's own messages are logged, to the console's standard error and to the log
    assert f"INFO  === CI-long logging to tmp/{log_name} ===" in result.stderr.splitlines()
    assert log.splitlines()[0] == f"INFO  === CI-long logging to tmp/{log_name} ==="
    assert log.splitlines()[-1] == "INFO  === CI-long: test-long exit 0, CI exit 0 ==="


def test_test_long_output_is_logged_once(bao_base):
    # test-long writes the shared log itself; CI-long copying its output too would double every line
    bao_base.run_script("CI-long")
    (log_name,) = bao_base.logs()
    log = (bao_base.work / "tmp" / log_name).read_text()
    # whole lines: "--fuzz-seed 1" alone is also the start of any fresh seed beginning with 1
    assert log.splitlines().count("output of run test --fuzz-seed 1") == 1


def test_both_passing_exits_zero(bao_base):
    assert bao_base.run_script("CI-long").returncode == 0


def test_CI_still_runs_when_test_long_fails_and_the_run_fails(bao_base):
    # the morning needs CI's baselines and checks as well as the fuzz failures
    result = bao_base.run_script("CI-long", fail_seeds=["random"])
    assert len(bao_base.calls("CI")) == 1
    assert result.returncode == 1
    # the verdict is an error, the last record on the console and in the log
    assert result.stderr.splitlines()[-2].startswith("ERROR "), result.stderr
    assert result.stderr.splitlines()[-1] == "      CI-long: test-long exit 1, CI exit 0"
    (log_name,) = bao_base.logs()
    assert (bao_base.work / "tmp" / log_name).read_text().splitlines()[
        -1
    ] == "      CI-long: test-long exit 1, CI exit 0"


def test_a_CI_failure_fails_the_run(bao_base):
    result = bao_base.run_script("CI-long", fail_commands=["CI"])
    assert result.returncode == 1
    assert result.stderr.splitlines()[-1] == "      CI-long: test-long exit 0, CI exit 1"
