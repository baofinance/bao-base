"""Tests for bao-CI, which replays what GitHub runs — in sections, each headed by what it covers.

This first one is how an unrecognised action name is reported. The action name is bao-CI's only
positional argument, and the set of valid values is not written down anywhere a caller can see: it is
whichever directories under .github/actions/ contain an action.yml. Naming the file that was not
found tells you the guess was wrong but not what to guess instead, so the message has to enumerate
the actions that do exist.

The expected names are read from the filesystem here rather than hardcoded, so adding an action
does not make this test stale.
"""

import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

BAO_BASE = Path(__file__).resolve().parents[2]
RUN = BAO_BASE / "run"
CI = Path(sys.executable).parent / "bao-CI"
ACTIONS_DIR = BAO_BASE / ".github" / "actions"


def valid_action_names():
    return sorted(path.parent.name for path in ACTIONS_DIR.glob("*/action.yml"))


def run_ci(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([str(RUN), "CI", *args], cwd=BAO_BASE, capture_output=True, text=True)


def run_ci_against(base_dir: Path, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    """bao-CI against a substitute BAO_BASE_DIR, so the actions it finds can be controlled.

    Invoked directly rather than through `run`, which would supply the real BAO_BASE_DIR.

    cwd is the calling repo, which is where the workflows naming those actions are read from, and it
    defaults to the same fixture. The two are separate arguments because in a consumer they are
    separate directories: the workflows are the repo's, the actions are bao-base's.
    """
    return subprocess.run(
        [str(CI), *args],
        cwd=str(cwd or base_dir),
        env={**os.environ, "BAO_BASE_DIR": str(base_dir)},
        capture_output=True,
        text=True,
    )


def test_there_is_at_least_one_action_to_report():
    # the rest of the file is vacuous if the actions directory is empty
    assert valid_action_names()


def test_unknown_action_lists_every_valid_action():
    result = run_ci("does-not-exist")
    output = result.stdout + result.stderr
    for name in valid_action_names():
        assert name in output, f"{name} missing from:\n{output}"


def test_unknown_action_fails():
    result = run_ci("does-not-exist")
    assert result.returncode != 0


def test_unknown_action_still_names_what_was_looked_for():
    # the listing supplements the original diagnosis, it does not replace it
    result = run_ci("does-not-exist")
    assert "does-not-exist" in (result.stdout + result.stderr)


def test_a_single_valid_action_is_listed(tmp_path):
    (tmp_path / ".github" / "actions" / "only-one").mkdir(parents=True)
    (tmp_path / ".github" / "actions" / "only-one" / "action.yml").write_text("runs:\n")
    result = run_ci_against(tmp_path, "does-not-exist")
    assert "only-one" in result.stderr
    assert result.returncode != 0


def test_no_actions_at_all_says_so_rather_than_listing_nothing(tmp_path):
    # an empty listing after "valid actions:" would read as though none of the names were valid,
    # when the real fact is that the directory holds no action.yml
    (tmp_path / ".github" / "actions").mkdir(parents=True)
    result = run_ci_against(tmp_path, "does-not-exist")
    assert "no action.yml found" in result.stderr
    assert "valid actions:" not in result.stderr
    assert result.returncode != 0


@pytest.mark.parametrize("action", valid_action_names())
def test_each_action_of_bao_base_is_accepted(action):
    # guards the other direction: the listing must not fire for a name that does resolve, and each of bao-base's
    # action files reads, every replayed step with the id that names it. --debug reads the action and prints the steps
    # instead of executing them.
    result = run_ci(action, "--debug")
    assert result.returncode == 0, result.stdout + result.stderr


# ── which commands bao-CI will replay ─────────────────────────────────────────────────────────────
# The action reaches bao-base two ways: through a repo's yarn scripts, and directly through
# bao-base's own `run`, which needs neither node nor a package.json entry so CI can use it before
# yarn exists. Both must replay locally — a step that only ever runs on GitHub is one you discover
# in a pull request rather than before pushing.


def _action_with_steps(base_dir, body, name="an-action"):
    """An actions directory holding one action whose action.yml contains `body`."""
    action_dir = base_dir / ".github" / "actions" / name
    action_dir.mkdir(parents=True)
    (action_dir / "action.yml").write_text(body)
    return name


def test_marked_run_command_is_executed(tmp_path):
    name = _action_with_steps(
        tmp_path,
        'runs:\n  steps:\n    - run: |\n        # ci-execute-next-line\n        "$BAO_BASE_DIR"/run some-target\n'
        "      id: some-target\n",
    )
    result = run_ci_against(tmp_path, name, "--debug")
    assert result.returncode == 0
    assert '"$BAO_BASE_DIR"/run some-target' in result.stderr


def test_marked_yarn_command_is_still_executed(tmp_path):
    # the original form has to keep working — this is an extension, not a replacement
    name = _action_with_steps(
        tmp_path, "runs:\n  steps:\n    - run: |\n        # ci-execute-next-line\n        yarn test\n      id: test\n"
    )
    result = run_ci_against(tmp_path, name, "--debug")
    assert result.returncode == 0
    assert "yarn test" in result.stderr


def test_marked_command_that_is_neither_is_rejected(tmp_path):
    # the guard still has to fire: the marker means "replay this locally", and a step bao-CI cannot
    # replay would be silently absent from every local run while appearing to be covered.
    name = _action_with_steps(
        tmp_path, "runs:\n  steps:\n    - run: |\n        # ci-execute-next-line\n        brew install bash\n"
    )
    result = run_ci_against(tmp_path, name, "--debug")
    assert result.returncode != 0
    assert "brew install bash" in result.stderr


def test_unmarked_run_command_is_listed_as_not_executed(tmp_path):
    # an unmarked command is reported so it can be adopted, exactly as unmarked yarn commands are
    name = _action_with_steps(tmp_path, "runs:\n  steps:\n    - run: |\n        ./lib/bao-base/run some-target\n")
    result = run_ci_against(tmp_path, name, "--debug")
    assert result.returncode == 0
    assert "not executed" in result.stderr
    assert "./lib/bao-base/run some-target" in result.stderr


def test_marked_inline_if_choosing_between_run_paths_is_executed(tmp_path):
    # The shape the action actually uses. bao-base is lib/bao-base in a consumer and the repo itself
    # in bao-base, and `uses:` takes no expressions, so the step picks between them inline — which
    # puts the invocation after `then` and after `else` rather than at the start of the line.
    command = "if [[ -d lib/bao-base ]]; then lib/bao-base/run workflow_copy; else ./run workflow_copy; fi"
    name = _action_with_steps(
        tmp_path,
        f"runs:\n  steps:\n    - run: |\n        # ci-execute-next-line\n        {command}\n      id: workflow-copy\n",
    )
    result = run_ci_against(tmp_path, name, "--debug")
    assert result.returncode == 0
    assert command in result.stderr


def test_a_run_inside_a_longer_command_is_not_mistaken_for_one(tmp_path):
    # the match is anchored at the start of the command: a word ending in "/run" elsewhere in a
    # shell line is not an invocation of bao-base's run, and treating it as one would put a
    # GitHub-only step into the local replay, where it would fail for reasons no one could place.
    name = _action_with_steps(tmp_path, "runs:\n  steps:\n    - run: |\n        echo do not /run this\n")
    result = run_ci_against(tmp_path, name, "--debug")
    assert result.returncode == 0
    assert "do not /run this" not in result.stderr


# ── how a replayed command is executed ────────────────────────────────────────────────────────────
# GitHub runs every step as `bash --noprofile --norc -eo pipefail`, so a failing command aborts the
# rest of that step. Local replay has to match, or `yarn CI` reports success for a step CI will fail.
# These are the only tests here that actually execute a marked command rather than parsing it.


def execute_ci_against(base_dir, *args, stub_bin):
    """bao-CI actually executing, rather than parsing under --debug. cwd is the fixture directory so
    the .ci-state file it writes as it runs lands there and not in the repo."""
    return subprocess.run(
        [str(CI), *args],
        cwd=base_dir,
        env={
            **os.environ,
            "BAO_BASE_DIR": str(base_dir),
            "PATH": f"{stub_bin}{os.pathsep}{os.environ['PATH']}",
        },
        capture_output=True,
        text=True,
    )


# Whether the tail of a compound command ran is probed through the filesystem, not through stdout:
# bao-CI announces each step by echoing the command itself, so any marker word in the command is in
# the output before the command has run at all.


def test_a_marked_command_stops_at_the_first_failure(tmp_path, recording_stub):
    # The command below fails at `yarn` and then touches a file. If the tail still runs, the
    # compound's exit status becomes the touch's — zero — and a failing step is reported as a
    # passing one, which is the worst outcome available to a CI replay.
    name = _action_with_steps(
        tmp_path,
        "runs:\n  steps:\n    - run: |\n        # ci-execute-next-line\n        yarn thing; touch tail-ran\n"
        "      id: thing\n",
    )
    yarn = recording_stub("yarn", exit_code=3)
    result = execute_ci_against(tmp_path, name, stub_bin=yarn.folder)
    assert yarn.calls() == [["thing"]], "the marked command did not run at all"
    assert not (tmp_path / "tail-ran").exists()
    assert result.returncode != 0


def test_a_marked_command_that_succeeds_runs_to_the_end(tmp_path, recording_stub):
    # The other direction: aborting on failure must not turn into aborting on everything.
    name = _action_with_steps(
        tmp_path,
        "runs:\n  steps:\n    - run: |\n        # ci-execute-next-line\n        yarn thing; touch tail-ran\n"
        "      id: thing\n",
    )
    yarn = recording_stub("yarn")
    result = execute_ci_against(tmp_path, name, stub_bin=yarn.folder)
    assert yarn.calls() == [["thing"]]
    assert (tmp_path / "tail-ran").exists()
    assert result.returncode == 0


# ── what the record holds, and what --rerun runs ──────────────────────────────────────────────────
# The record lists each step that passed, and --rerun runs every step it does not list. A run stops for three reasons:
# a step failed, someone pressed Ctrl-C, or the machine went away. Only the first can run any code as it stops, so the
# record is on disk from the run's first step, and a step joins it only once it has passed.

TWO_STEPS_THE_SECOND_BLOCKING = (
    "runs:\n"
    "  steps:\n"
    "    - run: |\n"
    "        # ci-execute-next-line\n"
    "        yarn quick\n"
    "      id: quick\n"
    "    - run: |\n"
    "        # ci-execute-next-line\n"
    "        yarn blocks\n"
    "      id: blocks\n"
)


def _state_file(base_dir):
    """The single record of a run. One file rather than one per action: a run covers several actions, and --rerun
    runs the steps of each that did not pass."""
    return base_dir / "tmp" / ".ci-state"


def _record(base_dir):
    """The record's lines: the action argument the run was given (none when the workflows chose its actions), the
    actions it covers, then a line for each step that passed."""
    return _state_file(base_dir).read_text().splitlines()


def _stub_yarn_that_blocks_on(directory, blocking_argument):
    """A `yarn` on PATH that prints a line and then hangs when given `blocking_argument`, so a test can interrupt bao-CI
    while a step is genuinely mid-flight. It announces the start through a file rather than stdout
    because the test has to wait for that moment, and bao-CI's own pipes are read only on exit.

    No child process runs between the file appearing and the hang. A bash script waiting for a child
    when Ctrl-C arrives carries on if that child then exits normally, so a `touch` finishing as the
    signal landed left the stub asleep for the full minute. The line and the file are made by bash itself, and `exec`
    replaces the script with `sleep`, so Ctrl-C ends whichever of the two is running."""
    directory.mkdir(exist_ok=True)
    stub = directory / "yarn"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f'if [[ "$1" == "{blocking_argument}" ]]; then\n'
        '  echo "STUB-YARN-BLOCKS $1"\n'
        "  : >step-running\n"
        "  exec sleep 60\n"
        "fi\n"
        'echo "STUB-YARN-RAN $1"\n'
    )
    stub.chmod(0o755)
    return directory


def interrupt_ci_during_the_blocking_step(base_dir, *args, stub_bin):
    """Run bao-CI and Ctrl-C it while the blocking step runs.

    Ctrl-C reaches every process in the terminal's foreground process group — the step's shell and
    bao-CI alike — so the signal goes to the group, not to bao-CI's pid; signalling the pid alone
    would exercise a path no keypress produces. start_new_session puts the run in a group of its own
    so pytest is not signalled along with it. bao-CI alone decides when the run ends: there is no time limit.
    """
    process = subprocess.Popen(
        [str(CI), *args],
        cwd=base_dir,
        env={
            **os.environ,
            "BAO_BASE_DIR": str(base_dir),
            "PATH": f"{stub_bin}{os.pathsep}{os.environ['PATH']}",
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    while not (base_dir / "step-running").exists():
        assert process.poll() is None, "bao-CI exited before reaching the blocking step"
        time.sleep(0.05)
    os.killpg(process.pid, signal.SIGINT)
    stdout, stderr = process.communicate()
    return subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)


def test_an_interrupted_step_is_not_recorded_as_passed(tmp_path):
    # Ctrl-C kills bao-CI along with the step, so nothing it could run as it exits would record anything, and a power
    # cut would not even allow that much: the record holds the step that passed before it, and nothing of it.
    name = _action_with_steps(tmp_path, TWO_STEPS_THE_SECOND_BLOCKING)
    stub = _stub_yarn_that_blocks_on(tmp_path / "stub", "blocks")
    interrupt_ci_during_the_blocking_step(tmp_path, name, stub_bin=stub)
    assert _record(tmp_path) == [f"action {name}", f"actions {name}", f"passed {name}/quick yarn quick"]


# --rerun has a long and a short spelling, and both are exercised here: a short form that parsed but set nothing would
# fall through to running every step, which looks enough like working to go unnoticed.


@pytest.mark.parametrize("flag", ["--rerun", "-r"])
def test_rerun_after_an_interrupt_runs_the_interrupted_step(tmp_path, recording_stub, flag):
    name = _action_with_steps(tmp_path, TWO_STEPS_THE_SECOND_BLOCKING)
    stub = _stub_yarn_that_blocks_on(tmp_path / "stub", "blocks")
    interrupt_ci_during_the_blocking_step(tmp_path, name, stub_bin=stub)

    # the same argument no longer hangs, so the step can finish
    result = execute_ci_against(tmp_path, name, flag, stub_bin=recording_stub("yarn").folder)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"- {name} [2/2] blocks " in result.stderr
    assert f"{name} [1/2]" not in result.stderr, "the step that had already passed was run again"


# ── what a stopped run tells you to do next ───────────────────────────────────────────────────────
# A run that stopped part-way can be rerun, but only if the person watching knows it. Both places a run can stop offer
# --rerun in both its spellings: the short form appears nowhere else, so a hint that gave only the long one would leave
# it undiscoverable in the one situation that involves repeated typing.


def _assert_names_both_spellings_of_rerun(text):
    """Each spelling of --rerun is offered, each as a flag in its own right.

    Matched on a boundary rather than as a substring: "-r" occurs inside "--rerun", so a plain containment check would
    report the short form as present in a hint that never mentions it.
    """
    for flag in ("--rerun", "-r"):
        pattern = rf"(?<![-\w]){re.escape(flag)}(?![\w-])"
        assert re.search(pattern, text), f"{flag} is not offered in:\n{text}"


def test_an_interrupt_says_which_step_it_stopped_at(tmp_path):
    name = _action_with_steps(tmp_path, TWO_STEPS_THE_SECOND_BLOCKING)
    stub = _stub_yarn_that_blocks_on(tmp_path / "stub", "blocks")
    result = interrupt_ci_during_the_blocking_step(tmp_path, name, stub_bin=stub)
    assert f"--- ✗ {name} [2/2] blocks: yarn blocks (interrupted)" in result.stderr


def test_an_interrupt_names_both_spellings_of_rerun(tmp_path):
    name = _action_with_steps(tmp_path, TWO_STEPS_THE_SECOND_BLOCKING)
    stub = _stub_yarn_that_blocks_on(tmp_path / "stub", "blocks")
    result = interrupt_ci_during_the_blocking_step(tmp_path, name, stub_bin=stub)
    _assert_names_both_spellings_of_rerun(result.stderr)


def test_a_failed_step_names_both_spellings_of_rerun(tmp_path, recording_stub):
    # the other place a run stops; the two reports are the same offer and must not drift apart
    name = _action_with_steps(
        tmp_path, "runs:\n  steps:\n    - run: |\n        # ci-execute-next-line\n        yarn thing\n      id: thing\n"
    )
    result = execute_ci_against(tmp_path, name, stub_bin=recording_stub("yarn", exit_code=3).folder)
    assert result.returncode != 0
    _assert_names_both_spellings_of_rerun(result.stderr)


def test_an_interrupt_before_any_step_starts_reports_nothing_to_resume(tmp_path):
    # No run clears the state file as it starts, so after a stopped run one is on disk from the very
    # first line of the next. Reporting a stopping point from its mere presence would name a step this
    # run never reached, on a run that stopped before it had started anything.
    name = _action_with_steps(tmp_path, TWO_STEPS_THE_SECOND_BLOCKING)
    stub = _stub_yarn_that_blocks_on(tmp_path / "stub", "blocks")
    interrupt_ci_during_the_blocking_step(tmp_path, name, stub_bin=stub)

    process = subprocess.Popen(
        [str(CI), name, "--rerun", "--debug"],
        cwd=tmp_path,
        env={**os.environ, "BAO_BASE_DIR": str(tmp_path)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    os.killpg(process.pid, signal.SIGINT)
    _, stderr = process.communicate(timeout=30)
    assert "CI report" not in stderr


def test_a_successful_run_leaves_no_state_file(tmp_path, recording_stub):
    # The other direction: a record kept for the whole run must still be cleared by the end of it. A run that passed
    # leaves nothing to rerun.
    name = _action_with_steps(
        tmp_path, "runs:\n  steps:\n    - run: |\n        # ci-execute-next-line\n        yarn thing\n      id: thing\n"
    )
    result = execute_ci_against(tmp_path, name, stub_bin=recording_stub("yarn").folder)
    assert result.returncode == 0
    assert not _state_file(tmp_path).exists()


# ── how each step is marked off ───────────────────────────────────────────────────────────────────
# A step's own output can run to thousands of lines. Each step opens with a rule across the screen that names it, and
# ends with a line saying how it ended and how long it took, so it is plain where one step ends and the next begins.

TWO_STEPS = (
    "runs:\n"
    "  steps:\n"
    "    - run: |\n"
    "        # ci-execute-next-line\n"
    "        yarn first\n"
    "      id: one\n"
    "    - run: |\n"
    "        # ci-execute-next-line\n"
    "        yarn second\n"
    "      id: two\n"
)
# what each step's stub writes, on the standard error CI writes its own lines on, so the order of the two is kept
STEP_OUTPUT = "the step's output"


def test_each_step_opens_with_a_rule_naming_it_then_its_command(tmp_path, recording_stub):
    # The rule is a dash, the action, the step's place in it and the step's id, then dashes on to the screen's edge.
    # The command follows whole, on a line of its own: a rule cuts a title wider than the screen.
    name = _action_with_steps(tmp_path, TWO_STEPS)
    yarn = recording_stub("yarn", stderr=f"{STEP_OUTPUT}\n")

    result = execute_ci_against(tmp_path, name, stub_bin=yarn.folder)

    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stderr.splitlines()
    for step, step_id, command in ((1, "one", "yarn first"), (2, "two", "yarn second")):
        title = f"- {name} [{step}/2] {step_id} "
        rule = next((index for index, line in enumerate(lines) if line.startswith(f"{title}-")), None)
        assert rule is not None, result.stderr
        assert lines[rule].removeprefix(title).strip("-") == "", lines[rule]
        assert lines[rule + 1 : rule + 3] == [f"INFO  + {command}", STEP_OUTPUT], result.stderr


def test_each_step_ends_with_a_line_saying_it_passed_and_how_long_it_took(tmp_path, recording_stub):
    name = _action_with_steps(tmp_path, TWO_STEPS)
    yarn = recording_stub("yarn", stderr=f"{STEP_OUTPUT}\n")

    result = execute_ci_against(tmp_path, name, stub_bin=yarn.folder)

    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stderr.splitlines()
    for step, step_id in ((1, "one"), (2, "two")):
        title = f"✓ {name} [{step}/2] {step_id} "
        closing = next((index for index, line in enumerate(lines) if line.startswith(title)), None)
        assert closing is not None, result.stderr
        assert re.fullmatch(rf"✓ {name} \[{step}/2\] {step_id} passed in \d+\.\d s", lines[closing]), lines[closing]
        assert lines[closing - 1] == STEP_OUTPUT, result.stderr


def test_a_failed_step_ends_with_a_line_saying_so_before_its_actions_closing_rule(tmp_path, recording_stub):
    name = _action_with_steps(tmp_path, TWO_STEPS)
    yarn = recording_stub("yarn", exit_code=3, stderr=f"{STEP_OUTPUT}\n")

    result = execute_ci_against(tmp_path, name, stub_bin=yarn.folder)

    assert result.returncode == 1, result.stdout + result.stderr
    lines = result.stderr.splitlines()
    closing = next((index for index, line in enumerate(lines) if line.startswith(f"✗ {name} [1/2] one ")), None)
    assert closing is not None, result.stderr
    assert re.fullmatch(rf"✗ {name} \[1/2\] one failed with exit status 3 in \d+\.\d s", lines[closing]), lines[closing]
    assert lines[closing - 1] == STEP_OUTPUT, result.stderr
    assert re.fullmatch(rf"═══ ✗ {name}: 1 failed, 0 passed, 1 not run ═+", lines[closing + 1]), result.stderr


def test_a_step_a_signal_ended_fails_named_by_the_signal_and_keep_going_runs_past_it(tmp_path):
    # A step a signal ended with no Ctrl-C typed (the kernel's SIGKILL when memory runs out) is a failing step, as on
    # GitHub. It has no exit status: its line and the report name the signal. --keep-going runs on past it. The step's
    # shell runs its one command in its own place, so the stub's own end is the step's.
    name = _action_with_steps(tmp_path, TWO_STEPS)
    stub = tmp_path / "stub"
    stub.mkdir()
    (stub / "yarn").write_text('#!/usr/bin/env bash\nif [[ "$1" == first ]]; then\n  kill -TERM $$\nfi\n')
    (stub / "yarn").chmod(0o755)

    result = execute_ci_against(tmp_path, name, "--keep-going", stub_bin=stub)

    assert result.returncode == 1, result.stdout + result.stderr
    lines = result.stderr.splitlines()
    assert any(re.fullmatch(rf"✗ {name} \[1/2\] one ended by SIGTERM in \d+\.\d s", line) for line in lines), lines
    assert f"--- ✗ {name} [1/2] one: yarn first (ended by SIGTERM)" in lines, result.stderr
    assert any(re.fullmatch(rf"═══ ✗ {name}: 1 failed, 1 passed ═+", line) for line in lines), result.stderr


def test_an_interrupted_step_ends_with_a_line_saying_so_before_its_actions_closing_rule(tmp_path):
    name = _action_with_steps(tmp_path, TWO_STEPS_THE_SECOND_BLOCKING)
    stub = _stub_yarn_that_blocks_on(tmp_path / "stub", "blocks")

    result = interrupt_ci_during_the_blocking_step(tmp_path, name, stub_bin=stub)

    lines = result.stderr.splitlines()
    closing = next((index for index, line in enumerate(lines) if line.startswith(f"✗ {name} [2/2] blocks ")), None)
    assert closing is not None, result.stderr
    assert re.fullmatch(rf"✗ {name} \[2/2\] blocks interrupted after \d+\.\d s", lines[closing]), lines[closing]
    assert re.fullmatch(rf"═══ ✗ {name}: 1 passed, 1 interrupted ═+", lines[closing + 1]), result.stderr


# ── how each part of a run is set apart ───────────────────────────────────────────────────────────
# A run left going is read once it has ended, and a step's output can run to thousands of lines. Each level of a run
# has a rule of its own across the screen: `-` for a step, `═` for an action, and `━` for the report a run with a
# failure ends with. So the report does not read as more of the last step's output, and a reader scrolling back finds
# where each action begins and ends. The report quotes each failed step's last lines; the step's whole output is kept
# in a file of its own.

FIFTEEN_LINES = "".join(f"line {number}\n" for number in range(1, 16))
ONE_STEP = "runs:\n  steps:\n    - run: |\n        # ci-execute-next-line\n        yarn thing\n      id: thing\n"


def _report(result):
    """The lines of the report a run with a failure ends with: those between its opening rule, `━━━ CI report`, and
    its closing rule."""
    lines = result.stderr.splitlines()
    start = next(index for index, line in enumerate(lines) if re.fullmatch("━━━ CI report ━+", line))
    end = next(index for index in range(start + 1, len(lines)) if re.fullmatch("━+", lines[index]))
    return lines[start + 1 : end]


def _a_failing_step_that_prints(base_dir, recording_stub, output):
    """A run of one action, `an-action`, whose one step, `thing`, prints `output` and fails."""
    name = _action_with_steps(base_dir, ONE_STEP)
    return execute_ci_against(base_dir, name, stub_bin=recording_stub("yarn", exit_code=3, stderr=output).folder)


def _quoted(result):
    """The lines of its output the report quotes for a step, without the mark before each."""
    return [line.removeprefix("    │").removeprefix(" ") for line in _report(result) if line.startswith("    │")]


def _execute_ci_on_a_terminal(terminal, base_dir, *args, stub_bin, interrupt_once=None):
    """bao-CI on `terminal`, as it runs when typed at a terminal: its exit status and what the terminal received. With
    `interrupt_once`, a path: Ctrl-C reaches bao-CI's process group once a file is there, as in
    `interrupt_ci_during_the_blocking_step`."""
    return terminal.run(
        [str(CI), *args],
        base_dir,
        {**os.environ, "BAO_BASE_DIR": str(base_dir), "PATH": f"{stub_bin}{os.pathsep}{os.environ['PATH']}"},
        interrupt_once=interrupt_once,
    )


def test_each_action_opens_with_a_double_rule_naming_its_workflow_and_itself(tmp_path):
    _two_actions_from_workflows(tmp_path)
    result = execute_ci_against(tmp_path, stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stderr.splitlines()
    for workflow, action in (("CI-first.yml", "first"), ("CI-second.yml", "second")):
        step = next(index for index, line in enumerate(lines) if line.startswith(f"- {action} [1/2] "))
        assert re.fullmatch(rf"═══ {workflow} -> {action} ═+", lines[step - 1]), result.stderr


def test_an_action_whose_steps_passed_ends_with_a_double_rule_saying_so(tmp_path):
    _two_actions_from_workflows(tmp_path)
    result = execute_ci_against(tmp_path, stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stderr.splitlines()
    for action in ("first", "second"):
        closing = next(index for index, line in enumerate(lines) if line.startswith(f"✓ {action} [2/2] "))
        assert re.fullmatch(rf"═══ ✓ {action}: 2 passed ═+", lines[closing + 1]), result.stderr


@pytest.mark.parametrize(
    ("arguments", "last_step", "outcome"),
    [(["-k"], "✓ first [2/2] ", "1 failed, 1 passed"), ([], "✗ first [1/2] ", "1 failed, 0 passed, 1 not run")],
    ids=["kept-going", "stopped"],
)
def test_an_action_with_a_failed_step_ends_with_a_double_rule_counting_what_its_steps_came_to(
    tmp_path, arguments, last_step, outcome
):
    # counted as the summary line counts the run: a run that stops in an action does not run the rest of its steps
    _two_actions_from_workflows(tmp_path)
    result = execute_ci_against(tmp_path, *arguments, stub_bin=_stub_yarn_logging(tmp_path / "stub", "first-one"))
    lines = result.stderr.splitlines()
    closing = next(index for index, line in enumerate(lines) if line.startswith(last_step))
    assert re.fullmatch(rf"═══ ✗ first: {outcome} ═+", lines[closing + 1]), result.stderr


def test_the_report_follows_the_last_actions_rule_between_heavy_rules_of_its_own(tmp_path):
    # the hint and the summary line follow it
    _two_actions_from_workflows(tmp_path)
    result = execute_ci_against(tmp_path, "-k", stub_bin=_stub_yarn_logging(tmp_path / "stub", "first-two"))
    lines = result.stderr.splitlines()
    opening = next(index for index, line in enumerate(lines) if re.fullmatch("━━━ CI report ━+", line))
    closing = next(index for index in range(opening + 1, len(lines)) if re.fullmatch("━+", lines[index]))
    assert re.fullmatch("═══ ✓ second: 2 passed ═+", lines[opening - 1]), result.stderr
    assert (
        lines[closing + 1] == "Run 'yarn CI --rerun' (or -r) to run the 1 step that did not pass: first first-two."
    ), result.stderr
    assert lines[-1] == "      CI: 1 failed, 3 passed", result.stderr


def test_the_report_groups_each_failed_step_under_its_actions_rule(tmp_path):
    _two_actions_from_workflows(tmp_path)
    result = execute_ci_against(
        tmp_path, "-k", stub_bin=_stub_yarn_logging(tmp_path / "stub", "first-two", "second-one")
    )
    headings = [re.sub(" ═+$", "", line) for line in _report(result) if line.startswith(("═══ ", "--- "))]
    assert headings == [
        "═══ ✗ first: 1 failed, 1 passed",
        "--- ✗ first [2/2] first-two: yarn first-two (exit status 3)",
        "═══ ✗ second: 1 failed, 1 passed",
        "--- ✗ second [1/2] second-one: yarn second-one (exit status 3)",
    ], result.stderr


def test_the_report_quotes_the_last_ten_lines_of_a_failed_step(tmp_path, recording_stub):
    result = _a_failing_step_that_prints(tmp_path, recording_stub, FIFTEEN_LINES)
    assert _quoted(result) == [f"line {number}" for number in range(6, 16)], result.stderr


def test_the_report_quotes_every_line_of_a_step_that_printed_fewer_up_to_its_last_that_is_not_blank(
    tmp_path, recording_stub
):
    result = _a_failing_step_that_prints(tmp_path, recording_stub, "line 1\n\nline 3\n\n\n")
    assert _quoted(result) == ["line 1", "", "line 3"], result.stderr


def test_the_report_quotes_a_line_without_its_terminal_codes_and_a_rewritten_line_as_its_last_rewrite(
    tmp_path, recording_stub
):
    # a coloured line, a progress line rewritten with carriage returns, and a line ended as a terminal ends it
    output = "\x1b[1;31mred\x1b[0m text\nprogress 1\rprogress 2\rdone\nended by a terminal\r\n"
    result = _a_failing_step_that_prints(tmp_path, recording_stub, output)
    assert _quoted(result) == ["red text", "done", "ended by a terminal"], result.stderr


def test_the_report_names_the_file_holding_a_failed_steps_whole_output(tmp_path, recording_stub):
    result = _a_failing_step_that_prints(tmp_path, recording_stub, FIFTEEN_LINES)
    assert "    the whole output: tmp/ci/an-action/thing.log" in _report(result), result.stderr


def test_the_report_says_when_a_failed_step_printed_nothing(tmp_path, recording_stub):
    result = _a_failing_step_that_prints(tmp_path, recording_stub, "")
    report = _report(result)
    assert "    the step printed nothing" in report, result.stderr
    assert not [line for line in report if line.startswith(("    │", "    the whole output"))], result.stderr


def test_the_report_quotes_the_last_lines_of_an_interrupted_step(tmp_path):
    name = _action_with_steps(tmp_path, TWO_STEPS_THE_SECOND_BLOCKING)
    stub = _stub_yarn_that_blocks_on(tmp_path / "stub", "blocks")
    result = interrupt_ci_during_the_blocking_step(tmp_path, name, stub_bin=stub)
    report = _report(result)
    step = report.index(f"--- ✗ {name} [2/2] blocks: yarn blocks (interrupted)")
    assert report[step + 1] == "    │ STUB-YARN-BLOCKS blocks", result.stderr


def test_each_steps_whole_output_is_kept_in_a_file_of_its_own(tmp_path, recording_stub):
    name = _action_with_steps(tmp_path, TWO_STEPS)
    result = execute_ci_against(tmp_path, name, stub_bin=recording_stub("yarn", stderr=FIFTEEN_LINES).folder)
    assert result.returncode == 0, result.stdout + result.stderr
    for step_id in ("one", "two"):
        assert (tmp_path / "tmp" / "ci" / name / f"{step_id}.log").read_text() == FIFTEEN_LINES


def test_a_step_run_again_replaces_its_file(tmp_path, recording_stub):
    name = _action_with_steps(tmp_path, TWO_STEPS)
    stub = recording_stub("yarn", stderr=FIFTEEN_LINES).folder
    execute_ci_against(tmp_path, name, stub_bin=stub)
    result = execute_ci_against(tmp_path, name, stub_bin=stub)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "tmp" / "ci" / name / "one.log").read_text() == FIFTEEN_LINES


def test_a_steps_standard_output_and_error_reach_cis_standard_error_in_the_order_printed(tmp_path):
    # one stream, as GitHub's log of a step is, beside bao-CI's own messages
    stub = tmp_path / "stub" / "yarn"
    stub.parent.mkdir()
    stub.write_text("#!/usr/bin/env bash\necho 'out 1'\necho 'err 2' >&2\necho 'out 3'\n")
    stub.chmod(0o755)
    name = _action_with_steps(tmp_path, ONE_STEP)
    result = execute_ci_against(tmp_path, name, stub_bin=stub.parent)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == ""
    assert "out 1\nerr 2\nout 3\n" in result.stderr


def test_a_step_writes_to_a_terminal_when_ci_writes_to_one(tmp_path, recording_stub, terminal):
    # so it prints its colours and progress lines, as it does run on its own
    name = _action_with_steps(tmp_path, ONE_STEP)
    yarn = recording_stub("yarn", reports_its_terminal=True)
    status, received = _execute_ci_on_a_terminal(terminal, tmp_path, name, stub_bin=yarn.folder)
    assert status == 0, received
    assert "stdout is a terminal: True" in received
    assert "stderr is a terminal: True" in received


def test_a_step_writes_to_no_terminal_when_ci_writes_to_none(tmp_path, recording_stub):
    # a run whose output goes to a file or a pipe gives its steps none either
    name = _action_with_steps(tmp_path, ONE_STEP)
    yarn = recording_stub("yarn", reports_its_terminal=True)
    result = execute_ci_against(tmp_path, name, stub_bin=yarn.folder)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "stdout is a terminal: False" in result.stderr
    assert "stderr is a terminal: False" in result.stderr


def test_a_step_on_a_terminal_gets_the_width_of_cis_terminal(tmp_path, recording_stub, terminal):
    name = _action_with_steps(tmp_path, ONE_STEP)
    yarn = recording_stub("yarn", reports_its_terminal=True)
    status, received = _execute_ci_on_a_terminal(terminal, tmp_path, name, stub_bin=yarn.folder)
    assert status == 0, received
    assert f"columns: {terminal.columns}" in received


def test_ctrl_c_on_a_terminal_stops_the_step_and_the_run(tmp_path, terminal):
    # the step stays in bao-CI's process group, so Ctrl-C reaches both, with a pseudo-terminal between them as without
    name = _action_with_steps(tmp_path, TWO_STEPS_THE_SECOND_BLOCKING)
    stub = _stub_yarn_that_blocks_on(tmp_path / "stub", "blocks")
    status, received = _execute_ci_on_a_terminal(
        terminal, tmp_path, name, stub_bin=stub, interrupt_once=tmp_path / "step-running"
    )
    # the run reports the Ctrl-C, then ends by it, so whatever started it learns how it ended
    assert status == -signal.SIGINT, received
    assert f"{name} [2/2] blocks interrupted after" in received


# ── which actions a run covers ────────────────────────────────────────────────────────────────────
# GitHub runs every workflow the repo has, so a local replay that runs one action passes while the
# rest was never tried. The list is derived from the CALLING repo's .github/workflows — each workflow
# names the action it uses — so a repo replays the jobs it actually has and no others. Workflows
# ending "latest.yml" are left out: they differ from their stable twin only in the foundry version,
# which the local replay never installs, so running one would repeat the other step for step.


def _workflow(base_dir, filename, action_path):
    """A workflow file whose job reaches `action_path`, alongside the checkout step every real
    workflow starts with."""
    workflows = base_dir / ".github" / "workflows"
    workflows.mkdir(parents=True, exist_ok=True)
    (workflows / filename).write_text(
        "name: a workflow\n"
        "on:\n"
        "  push:\n"
        "jobs:\n"
        "  a_job:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - name: Checkout repository with submodules\n"
        "        uses: actions/checkout@v6\n"
        "      - name: Run Bao-base CI actions\n"
        f"        uses: {action_path}\n"
    )
    return workflows / filename


def _action_announcing_itself(base_dir, name):
    """An action whose one marked command names the action, so the output of a run says which actions
    it covered and in what order."""
    return _action_with_steps(
        base_dir,
        f"runs:\n  steps:\n    - run: |\n        # ci-execute-next-line\n        yarn {name}\n      id: {name}\n",
        name,
    )


def test_every_workflows_action_is_run(tmp_path):
    _action_announcing_itself(tmp_path, "first")
    _action_announcing_itself(tmp_path, "second")
    _workflow(tmp_path, "CI-first.yml", "./.github/actions/first")
    _workflow(tmp_path, "CI-second.yml", "./.github/actions/second")

    result = run_ci_against(tmp_path, "--debug")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "yarn first" in result.stderr
    assert "yarn second" in result.stderr


def test_actions_run_in_workflow_filename_order(tmp_path):
    # the order is derived from the filenames, so it is the same on every machine — the fixture
    # writes them in the opposite order to prove the glob is what sorts them
    _action_announcing_itself(tmp_path, "beta")
    _action_announcing_itself(tmp_path, "alpha")
    _workflow(tmp_path, "2-beta.yml", "./.github/actions/beta")
    _workflow(tmp_path, "1-alpha.yml", "./.github/actions/alpha")

    result = run_ci_against(tmp_path, "--debug")
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stderr.index("yarn alpha") < result.stderr.index("yarn beta")


def test_a_latest_workflow_is_excluded(tmp_path):
    _action_announcing_itself(tmp_path, "stable-action")
    _action_announcing_itself(tmp_path, "nightly-action")
    _workflow(tmp_path, "CI-thing-stable.yml", "./.github/actions/stable-action")
    _workflow(tmp_path, "CI-thing-latest.yml", "./.github/actions/nightly-action")

    result = run_ci_against(tmp_path, "--debug")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "yarn stable-action" in result.stderr
    assert "yarn nightly-action" not in result.stderr


def test_each_action_is_announced_with_the_workflow_that_named_it(tmp_path):
    # a run covers several workflows and the longest takes tens of minutes, so what is under way is
    # named the way GitHub names it — by the workflow file, not only by the action it reaches
    _action_announcing_itself(tmp_path, "an-action")
    _workflow(tmp_path, "CI-a-workflow.yml", "./.github/actions/an-action")

    result = run_ci_against(tmp_path, "--debug")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "CI-a-workflow.yml" in result.stderr
    assert result.stderr.index("CI-a-workflow.yml") < result.stderr.index("yarn an-action")


def test_an_action_named_as_the_argument_is_announced_without_a_workflow(tmp_path):
    # it was not reached through one, and naming the workflow that happens to mention it would say
    # this run covers that workflow when it does not
    _action_announcing_itself(tmp_path, "an-action")
    _workflow(tmp_path, "CI-a-workflow.yml", "./.github/actions/an-action")

    result = run_ci_against(tmp_path, "an-action", "--debug")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "CI-a-workflow.yml" not in result.stderr


def test_two_workflows_naming_one_action_run_it_once(tmp_path):
    # the stable and latest workflows use the same action, and so may any other pair — replaying its
    # steps twice would double the longest part of a run for nothing
    _action_announcing_itself(tmp_path, "shared")
    _workflow(tmp_path, "CI-one.yml", "./.github/actions/shared")
    _workflow(tmp_path, "CI-two.yml", "./.github/actions/shared")

    result = run_ci_against(tmp_path, "--debug")
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stderr.count("yarn shared") == 1


def test_a_consumer_spelling_of_the_action_path_is_recognised(tmp_path):
    # A consumer's workflow is a copy of bao-base's with one difference: the action is under
    # lib/bao-base rather than at the repo root. So the two directories are genuinely separate there
    # — the workflows are the consumer's, the actions are bao-base's — and both spellings of the path
    # name the same action.
    consumer = tmp_path / "consumer"
    bao_base = tmp_path / "consumer" / "lib" / "bao-base"
    bao_base.mkdir(parents=True)
    _action_announcing_itself(bao_base, "an-action-under-bao-base")
    _workflow(consumer, "CI-stable.yml", "./lib/bao-base/.github/actions/an-action-under-bao-base")

    result = run_ci_against(bao_base, "--debug", cwd=consumer)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "yarn an-action-under-bao-base" in result.stderr


def test_a_published_action_reference_is_not_taken_for_a_local_one(tmp_path):
    # every workflow starts by using actions/checkout, which is a published action and not a
    # directory in this repo — taking it for one would look for an action named "checkout@v6"
    _action_announcing_itself(tmp_path, "local-action")
    _workflow(tmp_path, "CI-thing.yml", "./.github/actions/local-action")

    result = run_ci_against(tmp_path, "--debug")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "checkout" not in result.stdout + result.stderr


def test_no_workflows_is_an_error_naming_where_it_looked(tmp_path):
    # a repo with no workflows has nothing for CI to replay, and saying so beats exiting zero on a
    # run that did nothing
    _action_announcing_itself(tmp_path, "an-action")

    result = run_ci_against(tmp_path, "--debug")
    assert result.returncode != 0
    assert ".github/workflows" in result.stderr


def test_workflows_that_name_no_local_action_is_an_error_naming_where_it_looked(tmp_path):
    # the other way to end up with nothing to run: workflow files exist, but none of them reaches an
    # action in this repo. Silently doing nothing would read as a clean run.
    _action_announcing_itself(tmp_path, "an-action")
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "CI-thing.yml").write_text(
        "jobs:\n  a_job:\n    steps:\n      - uses: actions/checkout@v6\n"
    )

    result = run_ci_against(tmp_path, "--debug")
    assert result.returncode != 0
    assert ".github/workflows" in result.stderr


def test_an_action_argument_replaces_the_derived_list(tmp_path):
    # the argument is how you run one action on its own, so it has to override the derivation rather
    # than add to it
    _action_announcing_itself(tmp_path, "derived")
    _action_announcing_itself(tmp_path, "given")
    _workflow(tmp_path, "CI-derived.yml", "./.github/actions/derived")

    result = run_ci_against(tmp_path, "given", "--debug")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "yarn given" in result.stderr
    assert "yarn derived" not in result.stderr


# ── rerunning a run that covers several actions ───────────────────────────────────────────────────
# The record names each step that passed by its action as well as its name and command: a run covers several actions,
# and --rerun runs the steps of each that did not pass. A step is found by its name and command, not its place, so a
# change to an action file between a run and its rerun leaves each step either found or run again.


def _stub_yarn_logging(directory, *failing_arguments, blocking_argument=None):
    """A `yarn` on PATH that records each invocation in ran.log, fails on each of `failing_arguments`, and hangs on
    `blocking_argument` as `_stub_yarn_that_blocks_on`'s stub does, so a test can interrupt a run after a failure.

    The log is how a test tells which steps ran: bao-CI logs each command before running it, so a
    command's presence in the output says only that it was announced.
    """
    directory.mkdir(exist_ok=True)
    stub = directory / "yarn"
    lines = ["#!/usr/bin/env bash", 'echo "$1" >>ran.log']
    if blocking_argument is not None:
        lines += [f'if [[ "$1" == "{blocking_argument}" ]]; then', "  : >step-running", "  exec sleep 60", "fi"]
    for argument in failing_arguments:
        lines += [f'if [[ "$1" == "{argument}" ]]; then', "  exit 3", "fi"]
    stub.write_text("\n".join(lines) + "\n")
    stub.chmod(0o755)
    return directory


def _two_actions_from_workflows(base_dir):
    """Two actions of two steps each, reached through one workflow apiece."""
    for name in ("first", "second"):
        _action_with_steps(
            base_dir,
            "runs:\n"
            "  steps:\n"
            "    - run: |\n"
            "        # ci-execute-next-line\n"
            f"        yarn {name}-one\n"
            f"      id: {name}-one\n"
            "    - run: |\n"
            "        # ci-execute-next-line\n"
            f"        yarn {name}-two\n"
            f"      id: {name}-two\n",
            name,
        )
        _workflow(base_dir, f"CI-{name}.yml", f"./.github/actions/{name}")


def _rewrite_action(base_dir, name, *steps):
    """Replace action `name`'s file with a marked step for each (id, command) of `steps`, in order: the change a
    rerun meets when the action file changed after the run it reruns."""
    (base_dir / ".github" / "actions" / name / "action.yml").write_text(
        "runs:\n  steps:\n"
        + "".join(
            f"    - run: |\n        # ci-execute-next-line\n        {command}\n      id: {step_id}\n"
            for step_id, command in steps
        )
    )


def _ran(base_dir):
    """The arguments the logging stub was run with, in order; the log is removed, ready for the next run."""
    ran = (base_dir / "ran.log").read_text().split()
    (base_dir / "ran.log").unlink()
    return ran


def test_the_record_lists_each_step_that_passed_with_its_command(tmp_path):
    # with -k, so a step passes after a failure too: each is named by its action and its name, then its command
    _two_actions_from_workflows(tmp_path)
    execute_ci_against(tmp_path, "-k", stub_bin=_stub_yarn_logging(tmp_path / "stub", "first-two", "second-one"))
    assert _record(tmp_path)[2:] == [
        "passed first/first-one yarn first-one",
        "passed second/second-two yarn second-two",
    ]


def test_a_step_that_passed_before_is_not_passed_while_it_runs_again(tmp_path):
    # A new run starts with no step passed: Ctrl-C during first-one, which passed in the run before, leaves no line
    # saying it passed. A line carried over from the run before would let a later --rerun skip a step that never
    # finished.
    _two_actions_from_workflows(tmp_path)
    execute_ci_against(tmp_path, stub_bin=_stub_yarn_logging(tmp_path / "stub", "first-two"))
    assert "passed first/first-one yarn first-one" in _record(tmp_path)

    interrupt_ci_during_the_blocking_step(
        tmp_path, stub_bin=_stub_yarn_logging(tmp_path / "stub", blocking_argument="first-one")
    )
    assert _record(tmp_path) == ["action", "actions first second"]


def test_a_failure_records_the_run_it_belongs_to(tmp_path):
    # the argument the run was given, so a rerun covers that run, and the actions it covers; a record with no argument
    # is the run that named no action and derived its own
    _two_actions_from_workflows(tmp_path)
    execute_ci_against(tmp_path, stub_bin=_stub_yarn_logging(tmp_path / "stub", "first-one"))
    assert _record(tmp_path)[:2] == ["action", "actions first second"]

    execute_ci_against(tmp_path, "first", stub_bin=_stub_yarn_logging(tmp_path / "stub", "first-one"))
    assert _record(tmp_path)[:2] == ["action first", "actions first"]


def test_rerun_after_a_stopped_run_runs_the_failure_and_the_steps_not_reached(tmp_path):
    # three actions, so there is both a step left in the failing action and a whole action after it. Without -k the
    # steps that did not pass are the failure and every step after it.
    _two_actions_from_workflows(tmp_path)
    _action_announcing_itself(tmp_path, "third")
    _workflow(tmp_path, "CI-third.yml", "./.github/actions/third")

    execute_ci_against(tmp_path, stub_bin=_stub_yarn_logging(tmp_path / "stub", "first-two"))
    (tmp_path / "ran.log").unlink()

    result = execute_ci_against(tmp_path, "--rerun", stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "ran.log").read_text().split() == ["first-two", "second-one", "second-two", "third"]


def test_rerun_with_no_run_recorded_runs_every_step(tmp_path):
    # forge's rule for its --rerun: with no failure recorded, a regular run
    _two_actions_from_workflows(tmp_path)
    result = execute_ci_against(tmp_path, "--rerun", stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "ran.log").read_text().split() == ["first-one", "first-two", "second-one", "second-two"]


def test_rerun_that_fails_again_records_only_what_still_did_not_pass(tmp_path):
    # first-two is fixed before the first rerun and second-one is not, so the second rerun runs second-one alone
    _two_actions_from_workflows(tmp_path)
    execute_ci_against(tmp_path, "-k", stub_bin=_stub_yarn_logging(tmp_path / "stub", "first-two", "second-one"))
    execute_ci_against(tmp_path, "-r", "-k", stub_bin=_stub_yarn_logging(tmp_path / "stub", "second-one"))
    (tmp_path / "ran.log").unlink()

    result = execute_ci_against(tmp_path, "-r", stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "ran.log").read_text().split() == ["second-one"]


def test_rerun_that_passes_leaves_no_state_file(tmp_path):
    _two_actions_from_workflows(tmp_path)
    execute_ci_against(tmp_path, "-k", stub_bin=_stub_yarn_logging(tmp_path / "stub", "first-two"))
    result = execute_ci_against(tmp_path, "-r", stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert not _state_file(tmp_path).exists()


def test_rerun_runs_a_step_added_since_the_run(tmp_path):
    # a step with no record of passing has not passed: the added step runs, at its place in the file
    _two_actions_from_workflows(tmp_path)
    execute_ci_against(tmp_path, "-k", stub_bin=_stub_yarn_logging(tmp_path / "stub", "first-two"))
    _ran(tmp_path)
    _rewrite_action(
        tmp_path,
        "first",
        ("first-new", "yarn first-new"),
        ("first-one", "yarn first-one"),
        ("first-two", "yarn first-two"),
    )
    result = execute_ci_against(tmp_path, "-r", stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert _ran(tmp_path) == ["first-new", "first-two"]


def test_rerun_runs_a_step_whose_command_changed_since_the_run(tmp_path):
    # the command that passed is not the one in the file, so the step has not passed
    _two_actions_from_workflows(tmp_path)
    execute_ci_against(tmp_path, "-k", stub_bin=_stub_yarn_logging(tmp_path / "stub", "second-one"))
    _ran(tmp_path)
    _rewrite_action(tmp_path, "first", ("first-one", "yarn first-one-changed"), ("first-two", "yarn first-two"))
    result = execute_ci_against(tmp_path, "-r", stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert _ran(tmp_path) == ["first-one-changed", "second-one"]


def test_rerun_keeps_the_record_of_steps_moved_since_the_run(tmp_path):
    # each step is found by its name and command, not its place: the moved step that passed does not run again
    _two_actions_from_workflows(tmp_path)
    execute_ci_against(tmp_path, "-k", stub_bin=_stub_yarn_logging(tmp_path / "stub", "first-one"))
    _ran(tmp_path)
    _rewrite_action(tmp_path, "first", ("first-two", "yarn first-two"), ("first-one", "yarn first-one"))
    result = execute_ci_against(tmp_path, "-r", stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert _ran(tmp_path) == ["first-one"]


@pytest.mark.parametrize(
    ("record", "observed"),
    [("action\nstopped first 1\ncompleted\n", "stopped first 1"), ("action\n", "no 'actions' line")],
    ids=["unknown-line", "no-actions"],
)
def test_a_record_this_version_cannot_read_is_refused(tmp_path, record, observed):
    # a record of an earlier version of bao-CI, or one edited by hand: a guess at its meaning could leave out a step
    # that did not pass. No step runs.
    _two_actions_from_workflows(tmp_path)
    _state_file(tmp_path).parent.mkdir()
    _state_file(tmp_path).write_text(record)
    result = execute_ci_against(tmp_path, "-r", stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode != 0
    assert observed in result.stderr
    assert not (tmp_path / "ran.log").exists()


def test_a_bare_rerun_reruns_the_run_recorded(tmp_path):
    # the run recorded named one action, so its rerun is that action and no others, without having to name it again
    _two_actions_from_workflows(tmp_path)
    execute_ci_against(tmp_path, "first", stub_bin=_stub_yarn_logging(tmp_path / "stub", "first-two"))
    (tmp_path / "ran.log").unlink()

    result = execute_ci_against(tmp_path, "--rerun", stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "ran.log").read_text().split() == ["first-two"]


def test_rerunning_as_an_action_the_recorded_run_was_not_is_an_error(tmp_path):
    # An action argument says which action to run, and --rerun says to rerun the run recorded. Naming a different run
    # than the one on disk asks for both at once, and either reading of it does something nobody asked for.
    _two_actions_from_workflows(tmp_path)
    execute_ci_against(tmp_path, stub_bin=_stub_yarn_logging(tmp_path / "stub", "second-one"))
    (tmp_path / "ran.log").unlink()

    result = execute_ci_against(tmp_path, "first", "--rerun", stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode != 0
    assert "first" in result.stderr
    assert not (tmp_path / "ran.log").exists(), "a contradicted rerun ran a step anyway"


def test_rerun_of_a_run_whose_action_is_no_longer_covered_is_refused(tmp_path):
    # the actions can change between a run and its rerun: a workflow removed, or one that no longer names that action.
    # The steps of it that did not pass cannot be run, and a rerun without them would read as the run finished.
    _two_actions_from_workflows(tmp_path)
    execute_ci_against(tmp_path, stub_bin=_stub_yarn_logging(tmp_path / "stub", "second-one"))
    (tmp_path / ".github" / "workflows" / "CI-second.yml").unlink()
    (tmp_path / "ran.log").unlink()

    result = execute_ci_against(tmp_path, "--rerun", stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode != 0
    assert "'second'" in result.stderr
    assert not (tmp_path / "ran.log").exists()


def test_a_looped_run_that_passes_leaves_no_state_file(tmp_path):
    # the record is cleared at the end of the LAST action, not the first: one left behind would hold a run that had
    # finished
    _two_actions_from_workflows(tmp_path)
    result = execute_ci_against(tmp_path, stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "ran.log").read_text().split() == ["first-one", "first-two", "second-one", "second-two"]
    assert not _state_file(tmp_path).exists()


# ── when a new run replaces the record of a stopped one ───────────────────────────────────────────
# The record is the only way to rerun what a stopped run did not pass, so a new run replaces it only when the new run
# starts a step. A run that ends before then leaves the stopped run's record as it was. That covers a run stopped by
# an error in its arguments, its workflows or its action.yml, a run with no step to replay, and a --debug run, which
# executes nothing.


def _a_stopped_run(base_dir):
    """Two actions reached through workflows, and a run of them that failed in the second, so a state
    file is on disk. Returns the file's text, for a test to compare with after the run under test."""
    _two_actions_from_workflows(base_dir)
    execute_ci_against(base_dir, stub_bin=_stub_yarn_logging(base_dir / "stub", "second-one"))
    return _state_file(base_dir).read_text()


def _given_an_action_that_does_not_exist(base_dir):
    return ["does-not-exist"]


def _with_no_workflow_naming_an_action(base_dir):
    for workflow in (base_dir / ".github" / "workflows").iterdir():
        workflow.unlink()
    return []


def _given_an_action_whose_marked_command_cannot_be_replayed(base_dir):
    return [
        _action_with_steps(
            base_dir,
            "runs:\n  steps:\n    - run: |\n        # ci-execute-next-line\n        brew install bash\n",
            "unreplayable",
        )
    ]


@pytest.mark.parametrize(
    ("arguments_for", "error"),
    [
        (_given_an_action_that_does_not_exist, "actions file not found"),
        (_with_no_workflow_naming_an_action, "no workflow in"),
        (_given_an_action_whose_marked_command_cannot_be_replayed, "not followed by a yarn script"),
    ],
    ids=["unknown-action", "no-workflow", "unreplayable-command"],
)
def test_a_run_that_stops_before_its_first_step_leaves_the_stopped_run_resumable(tmp_path, arguments_for, error):
    # One case for each place a run can stop before it starts a step: the list of actions, finding an
    # action's file, and reading it. A mistyped action name is the common one, and it should cost a
    # second attempt, not the stopped run's place.
    stopped = _a_stopped_run(tmp_path)
    arguments = arguments_for(tmp_path)
    result = execute_ci_against(tmp_path, *arguments, stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode != 0
    assert error in result.stderr, result.stderr
    assert _state_file(tmp_path).read_text() == stopped


def test_a_run_with_no_step_to_replay_leaves_the_stopped_run_resumable(tmp_path):
    # an action whose steps are all GitHub-only has nothing to run locally, so the run starts nothing
    stopped = _a_stopped_run(tmp_path)
    name = _action_with_steps(tmp_path, "runs:\n  steps:\n    - uses: actions/setup-node@v4\n", "nothing-to-replay")
    result = execute_ci_against(tmp_path, name, stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert _state_file(tmp_path).read_text() == stopped


@pytest.mark.parametrize("arguments", [["--debug"], ["--rerun", "--debug"]], ids=["new-run", "rerun"])
def test_a_debug_run_leaves_the_stopped_run_resumable(tmp_path, arguments):
    # --debug lists the steps a run would execute and executes none of them. So it neither starts a
    # run of its own nor finishes the one that stopped, whether it previews a new run or the rerun.
    stopped = _a_stopped_run(tmp_path)
    result = run_ci_against(tmp_path, *arguments)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _state_file(tmp_path).read_text() == stopped


def test_a_new_run_replaces_the_stopped_runs_state_when_it_starts_a_step(tmp_path):
    # The other direction: a new run that starts a step is a run of its own, and a rerun reruns it, not the run
    # before. Compared line for line, so a record added to the stopped run's rather than replacing it fails here: the
    # stopped run's record lists first-one and first-two as passed.
    _a_stopped_run(tmp_path)
    execute_ci_against(tmp_path, "first", stub_bin=_stub_yarn_logging(tmp_path / "stub", "first-one"))
    assert _record(tmp_path) == ["action first", "actions first"]


# ── --keep-going: a run that carries on past each failing step ────────────────────────────────────
# A run left going while no one watches is worth most when it ends with every failure in it, not only the first. With
# --keep-going a failing step does not stop the run. The run still fails, and it ends with every failed step listed.
# --rerun then runs the steps that failed, and no others.


@pytest.mark.parametrize("flag", ["--keep-going", "-k"])
def test_keep_going_runs_every_step_after_a_failure(tmp_path, flag):
    # the failure is in the first action, so the steps after it are in that action and in the next
    _two_actions_from_workflows(tmp_path)
    result = execute_ci_against(tmp_path, flag, stub_bin=_stub_yarn_logging(tmp_path / "stub", "first-one"))
    assert result.returncode == 1, result.stdout + result.stderr
    assert (tmp_path / "ran.log").read_text().split() == ["first-one", "first-two", "second-one", "second-two"]


def test_keep_going_lists_every_failed_step_in_run_order(tmp_path):
    # the steps scroll away while the run goes on, so its end names each failed step again: the action, the step's
    # place, the command and its exit status. The stub is told the failures in the other order to the run's.
    _two_actions_from_workflows(tmp_path)
    stub = _stub_yarn_logging(tmp_path / "stub", "second-one", "first-two")
    result = execute_ci_against(tmp_path, "-k", stub_bin=stub)
    first = result.stderr.index("--- ✗ first [2/2] first-two: yarn first-two (exit status 3)")
    second = result.stderr.index("--- ✗ second [1/2] second-one: yarn second-one (exit status 3)")
    assert first < second, result.stderr


def test_a_passing_run_ends_with_a_summary_line(tmp_path):
    _two_actions_from_workflows(tmp_path)
    result = execute_ci_against(tmp_path, stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stderr.splitlines()[-1] == "INFO  CI: 4 passed"


def test_a_keep_going_run_ends_with_a_summary_line_counting_failed_and_passed(tmp_path):
    _two_actions_from_workflows(tmp_path)
    stub = _stub_yarn_logging(tmp_path / "stub", "first-one", "second-two")
    result = execute_ci_against(tmp_path, "-k", stub_bin=stub)
    assert result.stderr.splitlines()[-1] == "      CI: 2 failed, 2 passed"


def test_a_stopped_run_ends_with_a_summary_line_counting_the_steps_not_run(tmp_path):
    # without --keep-going the run stops at its first failure; the passed count shows even at zero
    _two_actions_from_workflows(tmp_path)
    result = execute_ci_against(tmp_path, stub_bin=_stub_yarn_logging(tmp_path / "stub", "first-one"))
    assert result.stderr.splitlines()[-1] == "      CI: 1 failed, 0 passed, 3 not run"


@pytest.mark.parametrize("flag", ["--rerun", "-r"])
def test_rerun_runs_only_the_steps_that_did_not_pass(tmp_path, flag):
    # after a run that kept going, those are the steps that failed: the passed one between them does not run again
    _two_actions_from_workflows(tmp_path)
    execute_ci_against(tmp_path, "-k", stub_bin=_stub_yarn_logging(tmp_path / "stub", "first-two", "second-two"))
    (tmp_path / "ran.log").unlink()

    result = execute_ci_against(tmp_path, flag, stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "ran.log").read_text().split() == ["first-two", "second-two"]


def test_rerun_with_keep_going_runs_past_each_failure_again(tmp_path):
    # --rerun says which steps run and -k what a failure does: both failures run again, and the first does not stop it
    _two_actions_from_workflows(tmp_path)
    failing = _stub_yarn_logging(tmp_path / "stub", "first-two", "second-one")
    execute_ci_against(tmp_path, "-k", stub_bin=failing)
    (tmp_path / "ran.log").unlink()

    result = execute_ci_against(tmp_path, "-r", "-k", stub_bin=failing)
    assert result.returncode == 1, result.stdout + result.stderr
    assert (tmp_path / "ran.log").read_text().split() == ["first-two", "second-one"]


@pytest.mark.parametrize(
    ("arguments", "did_not_pass"),
    [
        (["-k"], "2 steps that did not pass: first first-two; second second-one"),
        ([], "3 steps that did not pass: first first-two; second second-one, second-two"),
    ],
    ids=["kept-going", "stopped"],
)
def test_the_hint_names_rerun_and_the_steps_that_did_not_pass_grouped_by_action(tmp_path, arguments, did_not_pass):
    # first-two and second-one fail. A run that kept going did not pass those two; a run that stopped at first-two did
    # not pass it and the two steps it did not reach, the second action's among them though it never started. The hint
    # counts them, then names each by its id, after its action, in run order.
    _two_actions_from_workflows(tmp_path)
    stub = _stub_yarn_logging(tmp_path / "stub", "first-two", "second-one")
    result = execute_ci_against(tmp_path, *arguments, stub_bin=stub)
    assert f"Run 'yarn CI --rerun' (or -r) to run the {did_not_pass}." in result.stderr.splitlines(), result.stderr


def test_the_hint_after_a_rerun_names_the_steps_the_record_does_not_list_as_passed(tmp_path):
    # The run keeps going past first-two and second-one, so the record lists first-one and second-two as passed. The
    # rerun stops at first-two: neither it nor second-one, which the rerun did not reach, has passed. The steps the
    # record lists as passed are not named, though the rerun did not run them.
    _two_actions_from_workflows(tmp_path)
    stub = _stub_yarn_logging(tmp_path / "stub", "first-two", "second-one")
    execute_ci_against(tmp_path, "-k", stub_bin=stub)
    result = execute_ci_against(tmp_path, "-r", stub_bin=stub)
    assert (
        "Run 'yarn CI --rerun' (or -r) to run the 2 steps that did not pass: first first-two; second second-one."
        in result.stderr.splitlines()
    ), result.stderr


def test_rerun_after_an_interrupt_runs_the_failures_the_interrupted_step_and_the_steps_not_reached(tmp_path):
    # with -k: first-one fails, first-two passes, Ctrl-C stops second-one, and second-two is not reached
    _two_actions_from_workflows(tmp_path)
    stub = _stub_yarn_logging(tmp_path / "stub", "first-one", blocking_argument="second-one")
    interrupt_ci_during_the_blocking_step(tmp_path, "-k", stub_bin=stub)
    (tmp_path / "ran.log").unlink()

    result = execute_ci_against(tmp_path, "-r", stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "ran.log").read_text().split() == ["first-one", "second-one", "second-two"]


def test_an_interrupt_after_a_failure_reports_the_failure_and_the_interrupted_step(tmp_path):
    _two_actions_from_workflows(tmp_path)
    stub = _stub_yarn_logging(tmp_path / "stub", "first-one", blocking_argument="second-one")
    result = interrupt_ci_during_the_blocking_step(tmp_path, "-k", stub_bin=stub)
    assert result.returncode == -signal.SIGINT, result.stdout + result.stderr
    failure = result.stderr.index("--- ✗ first [1/2] first-one: yarn first-one (exit status 3)")
    interrupt = result.stderr.index("--- ✗ second [1/2] second-one: yarn second-one (interrupted)")
    assert failure < interrupt, result.stderr


def test_a_keep_going_run_that_passes_leaves_no_state_file(tmp_path):
    _two_actions_from_workflows(tmp_path)
    result = execute_ci_against(tmp_path, "-k", stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert not _state_file(tmp_path).exists()


def test_an_action_that_cannot_be_read_stops_the_run_before_any_step(tmp_path):
    # every action is read before any step runs: a malformed action at the end of a run left going would otherwise
    # stop it hours in, after the actions before it
    _two_actions_from_workflows(tmp_path)
    _action_with_steps(
        tmp_path, "runs:\n  steps:\n    - run: |\n        # ci-execute-next-line\n        brew install bash\n", "third"
    )
    _workflow(tmp_path, "CI-third.yml", "./.github/actions/third")
    result = execute_ci_against(tmp_path, stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode != 0
    assert "brew install bash" in result.stderr
    assert not (tmp_path / "ran.log").exists(), "a step ran before the malformed action was read"


# ── how a step is named, and how a run's report opens ─────────────────────────────────────────────
# Every message names a step one way: its action, its place in the action, and its id, as `test-foundry [10/13]
# coverage`. A replayed step needs an id for that, and has one command. The report a run ends with opens by saying how
# the run ended, and lists the steps that failed by id.


def test_a_marked_step_without_an_id_is_rejected(tmp_path):
    # the step is in the second of two actions, and no step runs: every action is read before any step runs
    _action_announcing_itself(tmp_path, "first")
    _workflow(tmp_path, "CI-first.yml", "./.github/actions/first")
    _action_with_steps(
        tmp_path, "runs:\n  steps:\n    - run: |\n        # ci-execute-next-line\n        yarn no-id\n", "second"
    )
    _workflow(tmp_path, "CI-second.yml", "./.github/actions/second")
    result = execute_ci_against(tmp_path, stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode != 0
    assert f"a step of {tmp_path / '.github' / 'actions' / 'second' / 'action.yml'} " in result.stderr
    assert "has no id, which names it: yarn no-id" in result.stderr
    assert not (tmp_path / "ran.log").exists(), "a step ran before the action without an id was read"


def test_each_marked_command_of_a_step_is_named_by_the_steps_id_and_its_place_in_the_step(tmp_path):
    # a step that marks two commands names each by its id and a number, so every message tells them apart
    name = _action_with_steps(
        tmp_path,
        "runs:\n"
        "  steps:\n"
        "    - run: |\n"
        "        # ci-execute-next-line\n"
        "        yarn once\n"
        "        # ci-execute-next-line\n"
        "        yarn twice\n"
        "      id: both\n",
    )
    result = execute_ci_against(tmp_path, name, stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "ran.log").read_text().split() == ["once", "twice"]
    lines = result.stderr.splitlines()
    for step, step_name, command in ((1, "both_1", "yarn once"), (2, "both_2", "yarn twice")):
        rule = next(index for index, line in enumerate(lines) if line.startswith(f"- {name} [{step}/2] {step_name} -"))
        assert lines[rule + 1] == f"INFO  + {command}", result.stderr


def test_two_replayed_commands_of_an_action_with_one_name_are_rejected(tmp_path):
    # GitHub keeps a job's ids unique, but a numbered name can equal another step's id; one name would then stand for
    # two commands. No step runs: every action is read before any step runs.
    name = _action_with_steps(
        tmp_path,
        "runs:\n"
        "  steps:\n"
        "    - run: |\n"
        "        # ci-execute-next-line\n"
        "        yarn once\n"
        "        # ci-execute-next-line\n"
        "        yarn twice\n"
        "      id: both\n"
        "    - run: |\n"
        "        # ci-execute-next-line\n"
        "        yarn again\n"
        "      id: both_1\n",
    )
    result = execute_ci_against(tmp_path, name, stub_bin=_stub_yarn_logging(tmp_path / "stub"))
    assert result.returncode != 0
    action_yml = tmp_path / ".github" / "actions" / name / "action.yml"
    assert f"{action_yml} names more than one replayed command both_1" in result.stderr
    assert not (tmp_path / "ran.log").exists()


def test_the_report_of_a_keep_going_run_opens_by_naming_the_mode_and_each_failed_step(tmp_path):
    _two_actions_from_workflows(tmp_path)
    stub = _stub_yarn_logging(tmp_path / "stub", "second-one", "first-two")
    result = execute_ci_against(tmp_path, "-k", stub_bin=stub)
    assert _report(result)[0] == (
        "The run kept going past each failing step (--keep-going). 2 steps failed: first-two, second-one"
    )


def test_the_report_of_a_stopped_run_opens_by_saying_it_stopped_at_its_first_failure(tmp_path):
    _two_actions_from_workflows(tmp_path)
    result = execute_ci_against(tmp_path, stub_bin=_stub_yarn_logging(tmp_path / "stub", "first-one"))
    assert _report(result)[0] == (
        "The run stopped at its first failing step; --keep-going (or -k) runs past it. 1 step failed: first-one"
    )


def test_the_report_of_an_interrupted_run_opens_by_naming_the_step_ctrl_c_stopped(tmp_path):
    name = _action_with_steps(tmp_path, TWO_STEPS_THE_SECOND_BLOCKING)
    stub = _stub_yarn_that_blocks_on(tmp_path / "stub", "blocks")
    result = interrupt_ci_during_the_blocking_step(tmp_path, name, stub_bin=stub)
    assert _report(result)[0] == "Ctrl-C stopped the run at blocks."


def test_the_report_of_an_interrupted_run_opens_by_naming_the_steps_that_failed_before_it(tmp_path):
    _two_actions_from_workflows(tmp_path)
    stub = _stub_yarn_logging(tmp_path / "stub", "first-one", blocking_argument="second-one")
    result = interrupt_ci_during_the_blocking_step(tmp_path, "-k", stub_bin=stub)
    assert _report(result)[0] == "Ctrl-C stopped the run at second-one. 1 step failed before it: first-one"
