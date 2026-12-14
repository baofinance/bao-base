"""
Tests for test_duration — per-test timings from `forge test --json`.

The shape of that JSON depends on the flags: with `--gas-report` forge emits the GAS REPORT (a list
of per-contract objects) INSTEAD of test results, so there are no durations in it at all. The tool
has to say so, because asking for both in one run looks entirely reasonable and the combination
silently answers a different question.
"""

import json
import subprocess

import pytest

from bao_base import log, test_duration


def results_json() -> str:
    """What `forge test --json` emits: suite id -> duration + per-test results."""
    return json.dumps(
        {
            "test/A.t.sol:ATest": {
                "duration": "2s 750ms",
                "test_results": {
                    "test_one()": {"status": "Success", "duration": "2s 500ms"},
                    "test_two()": {"status": "Success", "duration": "250ms"},
                    "test_three()": {"status": "Skipped", "duration": "0ns"},
                    "test_four()": {"status": "Failure", "reason": "assertion failed", "duration": "1ms"},
                },
            }
        }
    )


def gas_report_json() -> str:
    """What `forge test --json --gas-report` emits instead: a LIST of per-contract gas reports."""
    return json.dumps(
        [
            {
                "contract": "src/minter/Minter_v3.sol:Minter_v3",
                "deployment": {"gas": 5432033, "size": 26460},
                "functions": {"PEGGED_TOKEN()": {"calls": 6, "min": 283, "mean": 283, "median": 283, "max": 283}},
            }
        ]
    )


def test_durations_are_read_from_test_results():
    rows, _, _ = test_duration.durations(json.loads(results_json()))
    milliseconds = {test: value for value, _suite, test in rows}
    assert milliseconds["test_one"] == pytest.approx(2500.0)
    assert milliseconds["test_two"] == pytest.approx(250.0)


def test_a_skipped_test_is_not_counted_as_a_failure():
    # "not Success" would report a skip as a failure, sending you looking for a break that never happened.
    _, failures, skipped = test_duration.durations(json.loads(results_json()))
    assert skipped == 1
    assert len(failures) == 1
    assert "test_four" in failures[0] and "assertion failed" in failures[0]


def test_gas_report_output_is_rejected_with_an_explanation():
    # Asking for durations AND a gas report in one run is a reasonable thing to try, so the failure has
    # to name what forge actually returned and what to do about it — not surface as a shape error.
    with pytest.raises(log.Failure) as raised:
        test_duration.durations(json.loads(gas_report_json()))
    message = str(raised.value)
    assert "--gas-report" in message
    assert "duration" in message.lower()


def test_a_run_with_no_results_is_one_error_carrying_forges_output(monkeypatch, capsys):
    # forge prints no JSON when it never runs a test, at a build failure or a bad argument: the command stops with
    # one error, forge's own words its further lines.
    forge = subprocess.CompletedProcess([], 1, stdout="", stderr="Error: Compiler run failed:\nError (1234): bad\n")
    monkeypatch.setattr(test_duration.subprocess, "run", lambda command, **kwargs: forge)

    assert test_duration.main([]) == 1

    error = capsys.readouterr().err.splitlines()
    assert error[0].startswith("ERROR "), error
    assert error[1:] == [
        "      forge test exited 1 and printed no test results:",
        "      Error: Compiler run failed:",
        "      Error (1234): bad",
    ]


def test_a_run_of_no_tests_says_so_and_ends_with_forges_status(monkeypatch, capsys):
    forge = subprocess.CompletedProcess([], 0, stdout="{}", stderr="")
    monkeypatch.setattr(test_duration.subprocess, "run", lambda command, **kwargs: forge)

    assert test_duration.main([]) == 0

    said = capsys.readouterr()
    assert said.out == ""
    assert said.err == "INFO  no tests ran\n"
