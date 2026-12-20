"""Replay what GitHub runs for a repository: the steps of its actions marked `# ci-execute-next-line`.

Without an action named, a run covers every action the repository's own workflows use, which is what GitHub runs for
it: all of bao-base's in bao-base, the one a project has copied in a project. The workflows are the repository's, in
`.github/workflows` of the folder the command is typed in; the actions they name are bao-base's, in
`$BAO_BASE_DIR/.github/actions`, which `run` sets. Every action is read before any step runs. A step replays each
command its `run` marks, and every message names a replayed command by its action, its place in the action and its
step's `id:`, as `test-foundry [10/13] coverage`. A step that marks more than one command names each by its id and
its number in the step: `lint_1`, `lint_2`. A step that replays a command must have an id, and no two replayed commands
of an action may share a name.

A run stops at its first failing step, as GitHub does. With `--keep-going` it carries on past each failing step, and
fails at the end: a run left going while no one watches ends with every failure in it. A step a signal ended fails, and
is named by the signal. Ctrl-C stops a run either way, once the step it reached has ended: the run reports, then ends
by SIGINT.

`tmp/.ci-state` records a run: the action argument it was given, the actions it covers, and each step that passed, by
its action, its name and its command. A run writes the record before its first step and adds each step as it passes.
It removes the record once every step has passed. `--rerun` runs each step the record does not list as passed, in run
order: the steps that failed, the step Ctrl-C stopped and the steps not reached. A step counts as passed only while
its action, name and command match a line of the record, so a step added or changed since the run runs again. With no
run recorded, `--rerun` runs every step. `--keep-going` combines with it.

Each level of a run has a rule of its own across the screen, so a reader scrolling back finds where each part begins
and ends. An action opens with a double rule (`═`) naming its workflows and itself, and ends with one saying what its
steps came to. A step opens with a rule of dashes naming it, and its command follows on a line of its own. The step ends
with a line saying whether it passed, failed or was interrupted, and how long it took. These print as a check's result
does, at every verbosity.

A step prints as it does when run on its own (`logged_run`): on a terminal it gets a pseudo-terminal. Its standard
output and standard error reach this run's standard error, where the run's own messages go. Its whole output, as text,
is kept in `tmp/ci/<action>/<step>.log`, replaced each time the step runs.

A run with a failure ends with a report between heavy rules (`━`), so it does not read as more of the last step's
output. Its first line says how the run ended, and lists the ids of the steps that failed. Then comes each action with
a step that failed or was interrupted: its closing rule again, then each such step, with the last lines it printed and
the file that holds them all. The steps `--rerun` would run follow the report: their count, then each step's id,
grouped by action, in run order. Then comes a summary line counting the steps that failed, passed, were interrupted and
were not run.
"""

import argparse
import itertools
import logging
import os
import re
import signal
import sys
import time
from pathlib import Path

import yaml
from rich.console import Console
from rich.text import Text

from bao_base import log, logged_run, program, summary
from bao_base.checks import THEME

LOGGER = logging.getLogger(__name__)

MARKER = "# ci-execute-next-line"

RERUN = "Run 'yarn CI --rerun' (or -r) to run the {steps} that did not pass: {by_action}."

# how many lines of a failed step's output the report quotes, from its last line that is not blank
QUOTED_LINES = 10

# A workflow reaches an action through a `uses:` naming a folder in the repository. The other kind of `uses:` names a
# published action (actions/checkout@v6), which has no local path.
LOCAL_ACTION = re.compile(r"^(-\s+)?uses:\s*(\.\S+)\s*$")

# `run` is recognised only where a command can start: the start of the line, or after `; `, `then ` or `else `, as in
# the one-line if of the step that locates bao-base. Matched anywhere, the "/run" in a message or a URL would put a
# GitHub-only step into the replay.
RUN_INVOCATION = re.compile(r"(^|; |then |else )(\S*/)?run\s")


def is_replayable(command: str) -> bool:
    """Whether `command` runs locally: a yarn script, or a target of bao-base's `run`, which needs neither node nor a
    package.json entry, so an action can use it before yarn exists. Anything else is a GitHub-only step."""
    return command.startswith("yarn ") or RUN_INVOCATION.search(command) is not None


def name_of_step(action: str, index: int, steps: list[tuple[str, str]]) -> str:
    """How every message names the step at `index` of `action`'s `steps`, each an id and a command: the action, the
    step's place in it and its id, as `test-foundry [10/13] coverage`."""
    return f"{action} [{index + 1}/{len(steps)}] {steps[index][0]}"


def key_of(action: str, step: tuple[str, str]) -> str:
    """How the record names a step of `action` that passed, `step` being its name and command: the action and the name,
    then the command, as `test-foundry/coverage yarn coverage`. A step whose name or command changed is another step."""
    return f"{action}/{step[0]} {step[1]}"


def steps_counted(count: int) -> str:
    return f"{count} step{'' if count == 1 else 's'}"


def outcome(failed: int, passed: int, interrupted: int, not_run: int) -> str:
    """What steps came to, as `1 failed, 3 passed, 9 not run`: passed shows at zero, the others only when they
    happened."""
    counts = {"failed": failed, "passed": passed, "interrupted": interrupted, "not run": not_run}
    return ", ".join(f"{count} {name}" for name, count in counts.items() if count > 0 or name == "passed")


@log.entry_point
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="CI", description=summary(__doc__))
    parser.add_argument(
        "action", nargs="?", help="one folder of bao-base's .github/actions; without it, each one the workflows use"
    )
    parser.add_argument("-d", "--debug", action="store_true", help="list the steps a run would run, and run none")
    parser.add_argument(
        "-r",
        "--rerun",
        action="store_true",
        help="run only the steps the recorded run did not pass; with no run recorded, every step",
    )
    parser.add_argument(
        "-k", "--keep-going", action="store_true", help="carry on past each failing step; the run fails at the end"
    )
    arguments = parser.parse_args(argv)

    actions_dir = Path(os.environ["BAO_BASE_DIR"]) / ".github" / "actions"
    workflows_dir = Path.cwd() / ".github" / "workflows"
    state_file = Path.cwd() / "tmp" / ".ci-state"
    action_argument = arguments.action

    # What the recorded run left: the actions it covers, and the key of each step that passed. A new run starts with
    # no step passed. A new run leaves the file alone until it starts its first step, so a run stopped by a mistyped
    # action name or a broken action.yml leaves the recorded run to rerun.
    recorded_actions: list[str] = []
    passed_keys: set[str] = set()
    rerunning = arguments.rerun and state_file.is_file()
    if arguments.rerun and not rerunning:
        LOGGER.info(f"no run is recorded in {state_file}, so every step runs")
    if rerunning:
        text = state_file.read_text()
        recorded: dict[str, str] = {}
        # A line this version does not read is refused, not passed over: a guess at its meaning could leave out a
        # step that did not pass.
        for line in text.splitlines():
            keyword, _, rest = line.partition(" ")
            if keyword == "passed":
                passed_keys.add(rest)
            elif keyword not in ("action", "actions"):
                LOGGER.error(f"{state_file} holds a line this version of bao-CI does not read: {line}")
                return 1
            elif keyword in recorded:
                LOGGER.error(f"{state_file} holds more than one '{keyword}' line")
                return 1
            else:
                recorded[keyword] = rest
        for keyword in ("action", "actions"):
            if keyword not in recorded:
                LOGGER.error(f"{state_file} has no '{keyword}' line; it holds:\n{text}")
                return 1
        recorded_run = recorded["action"]
        # An action argument says which action to run; --rerun reruns the run recorded. Naming another run than the
        # one recorded asks for both, and either reading does something nobody asked for.
        if action_argument is not None and action_argument != recorded_run:
            if recorded_run:
                LOGGER.error(
                    f"the run recorded was started as '{recorded_run}', so it cannot be rerun as '{action_argument}'"
                )
            else:
                LOGGER.error(
                    f"the run recorded was started with no action, so it cannot be rerun as '{action_argument}'"
                )
            return 1
        # a rerun covers what the recorded run covered, so a bare --rerun needs no argument back
        action_argument = recorded_run or None
        recorded_actions = recorded["actions"].split()

    # Each action the run covers, with the workflows that use it, for the run to announce.
    actions: dict[str, str] = {}
    if action_argument is not None:
        actions[action_argument] = ""
    else:
        for workflow in sorted(workflows_dir.glob("*.yml")) + sorted(workflows_dir.glob("*.yaml")):
            # A "latest" workflow is its stable twin with another foundry version, and the replay installs no foundry,
            # so it would repeat the stable workflow's steps.
            if workflow.name.endswith(("latest.yml", "latest.yaml")):
                continue
            for line in workflow.read_text().splitlines():
                match = LOCAL_ACTION.match(line.lstrip())
                if match is None or "/.github/actions/" not in match.group(2):
                    continue
                name = match.group(2).removesuffix("/").rpartition("/")[2]
                # The stable and latest workflows use one action between them, and so may any other pair: an action
                # runs once, announced with each workflow that uses it.
                actions[name] = f"{actions[name]} {workflow.name}" if name in actions else workflow.name
    if not actions:
        LOGGER.error(
            f"no workflow in {workflows_dir} names an action in this repo\n"
            "(workflows whose name ends 'latest.yml' are not among those looked at)"
        )
        return 1
    # The steps of a recorded action that did not pass cannot be run when the run no longer covers it, and a rerun
    # without them would read as the run finished.
    uncovered = [f"'{action}'" for action in recorded_actions if action not in actions]
    if uncovered:
        LOGGER.error(
            f"the run recorded covers {', '.join(uncovered)}, which this run does not cover\n"
            f"this run covers: {' '.join(actions)}"
        )
        return 1

    # Every action is read before any step runs, so a malformed action.yml stops the run before it has run anything.
    # Each action the run covers: its name, the workflows that use it, its steps, and the places of the steps to run.
    reached: list[tuple[str, str, list[tuple[str, str]], list[int]]] = []
    skipped: list[str] = []
    for action, workflows in actions.items():
        action_yml = actions_dir / action / "action.yml"
        if not action_yml.is_file():
            # The valid names are written down nowhere else: they are the folders that hold an action.yml.
            valid = sorted(path.parent.name for path in actions_dir.glob("*/action.yml"))
            listing = f"valid actions: {' '.join(valid)}" if valid else f"no action.yml found under {actions_dir}/"
            LOGGER.error(f"actions file not found: {action_yml}\n{listing}")
            return 1

        # Each command the action replays, with its name: its step's id, numbered when the step marks more than one
        # command. The file is read as YAML, so a step's id is found wherever the step writes it.
        steps: list[tuple[str, str]] = []
        with action_yml.open() as stream:
            document = yaml.safe_load(stream)
        for step in document["runs"]["steps"]:
            replayed: list[str] = []
            marked = False
            # a step that uses a published action has no `run`
            for line in step.get("run", "").splitlines():
                command = line.lstrip()
                if marked:
                    if not command:
                        LOGGER.error(f"blank line after '{MARKER}' in {action_yml}")
                        return 1
                    if not is_replayable(command):
                        LOGGER.error(
                            f"'{MARKER}' not followed by a yarn script or a bao-base 'run' target (got: {command})"
                        )
                        return 1
                    replayed.append(command)
                    marked = False
                elif command == MARKER:
                    marked = True
                elif is_replayable(command):
                    skipped.append(f"{action}: {command}")
            if marked:
                LOGGER.error(f"'{MARKER}' at the end of a step's run in {action_yml}, with no command after it")
                return 1
            if not replayed:
                continue
            if "id" not in step:
                LOGGER.error(f"a step of {action_yml} marked '{MARKER}' has no id, which names it: {replayed[0]}")
                return 1
            names = [step["id"]] if len(replayed) == 1 else [f"{step['id']}_{n}" for n in range(1, len(replayed) + 1)]
            steps.extend(zip(names, replayed))
        # One name stands for one command: in every message, and in the record a rerun reads.
        names = [name for name, _ in steps]
        shared = sorted({name for name in names if names.count(name) > 1})
        if shared:
            LOGGER.error(f"{action_yml} names more than one replayed command {', '.join(shared)}")
            return 1
        reached.append(
            (action, workflows, steps, [i for i, step in enumerate(steps) if key_of(action, step) not in passed_keys])
        )

    # the steps the run is to pass: for a rerun, those the recorded run did not pass; otherwise every step
    to_pass = sum(len(to_run) for _, _, _, to_run in reached)
    if rerunning:
        total = sum(len(steps) for _, _, steps, _ in reached)
        LOGGER.info(f"Rerunning each step that did not pass in the run recorded in {state_file}: {to_pass} of {total}")

    def write_record() -> None:
        """The record of this run, in place of any before it: the run, and each of its steps that has passed."""
        keys = (key_of(action, step) for action, _, steps, _ in reached for step in steps)
        lines = [
            f"action {action_argument}" if action_argument else "action",
            f"actions {' '.join(actions)}",
            *(f"passed {key}" for key in keys if key in passed_keys),
        ]
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text("\n".join(lines) + "\n")

    # The file is removed at the end only when it records this run: the run this one reruns, or a run that recorded a
    # step of its own.
    records_this_run = rerunning
    # What the steps came to: for each step that failed or was interrupted, in run order, its action, its id, its
    # heading in the report and the file holding its output; and the count passed.
    failures: list[tuple[str, str, str, Path]] = []
    passed = 0
    interrupted = False
    # each action's closing rule, which the report shows again for an action with a step that did not pass
    closings: dict[str, Text] = {}
    # the rules, the closing line of each step and the report, beside the run's other messages
    console = Console(stderr=True, theme=THEME, markup=False, highlight=False, soft_wrap=True)
    for action, workflows, steps, to_run in reached:
        # an action whose steps have all passed is not announced: a rerun runs nothing of it
        if not to_run:
            continue
        console.rule(
            f"═══ {workflows} -> {action}" if workflows else f"═══ {action}", characters="═", style="info", align="left"
        )
        first_failure = len(failures)
        passed_before = passed
        for index in to_run:
            step_id, command = steps[index]
            step_name = name_of_step(action, index, steps)
            # A rule cuts a title wider than the screen, so the command follows whole, on a line of its own.
            console.rule("- " + step_name, characters="-", style="info", align="left")
            LOGGER.info(f"+ {command}")
            if arguments.debug:
                LOGGER.debug("skipping execution")
                continue
            # The record is on disk before a step starts, and a step joins it only once it has passed. A run stops in
            # three ways, and only a failing step returns here: Ctrl-C stops this process along with the step, and a
            # machine that goes away runs nothing more. Either way the record lists no step that did not pass.
            write_record()
            records_this_run = True
            # The step's whole output, for the report to quote and name: each run of the step replaces it.
            step_log = Path("tmp") / "ci" / action / f"{step_id}.log"
            step_log.parent.mkdir(parents=True, exist_ok=True)
            step_log.unlink(missing_ok=True)
            started = time.monotonic()
            try:
                # The shell GitHub gives a step, in a process of its own: a failing command ends the step, and a cd or
                # an environment change stays in it. BASH_ENV is dropped: --noprofile and --norc do not cover the one
                # startup file a script shell reads.
                ended = logged_run.run_logged(
                    ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", command],
                    step_log,
                    sys.stderr,
                    env={name: value for name, value in os.environ.items() if name != "BASH_ENV"},
                )
                how = f"exit status {ended.status}"
            except program.Stopped as stopped:
                # a step a signal ended has no exit status
                ended = stopped.ended
                how = f"ended by {stopped.signal.name}"
            took = time.monotonic() - started
            if ended.interrupted:
                # Ctrl-C reaches the step too, and the run stops once the step has ended, however it ended.
                console.print(f"{log.FAILED_MARK} {step_name} interrupted after {took:.1f} s", style="failed")
                failures.append((action, step_id, f"{step_name}: {command} (interrupted)", step_log))
                interrupted = True
                break
            if ended.status == 0:
                console.print(f"{log.PASSED_MARK} {step_name} passed in {took:.1f} s", style="passed")
                passed += 1
                passed_keys.add(key_of(action, steps[index]))
                write_record()
            else:
                ending = f"failed with {how}" if ended.status > 0 else how
                console.print(f"{log.FAILED_MARK} {step_name} {ending} in {took:.1f} s", style="failed")
                failures.append((action, step_id, f"{step_name}: {command} ({how})", step_log))
                if not arguments.keep_going:
                    break
        # What the action's steps came to, counted as the summary line counts the run's. Only the action that ran last
        # can hold the interrupted step.
        action_failures = len(failures) - first_failure
        action_passed = passed - passed_before
        mark, style = (log.FAILED_MARK, "failed") if action_failures else (log.PASSED_MARK, "passed")
        came_to = outcome(
            action_failures - int(interrupted),
            action_passed,
            int(interrupted),
            len(to_run) - action_passed - action_failures,
        )
        closings[action] = Text(f"═══ {mark} {action}: {came_to}", style=style)
        console.rule(closings[action], characters="═", style=style, align="left")
        if interrupted or (failures and not arguments.keep_going):
            break

    # A --debug run runs no step, so it passes none and leaves the file as it found it. A run with a step that failed
    # or was interrupted leaves the file for --rerun.
    if not arguments.debug and records_this_run and not failures:
        state_file.unlink(missing_ok=True)

    if skipped:
        LOGGER.info("\n".join([f"=== commands not executed (add '{MARKER}' above to run) ===", *skipped]))

    # the ids of the steps that failed, in run order: an interrupted step is the last of the failures, and did not fail
    failed = [step_id for _, step_id, _, _ in failures[: len(failures) - int(interrupted)]]
    summary_line = "CI: " + outcome(len(failed), passed, int(interrupted), to_pass - passed - len(failures))
    if not failures:
        LOGGER.info(summary_line)
        return 0

    # The report opens by saying how the run ended, and which steps failed.
    listed = f"{steps_counted(len(failed))} failed"
    ids = ", ".join(failed)
    if interrupted:
        opening = f"Ctrl-C stopped the run at {failures[-1][1]}."
        if failed:
            opening += f" {listed} before it: {ids}"
    elif arguments.keep_going:
        opening = f"The run kept going past each failing step (--keep-going). {listed}: {ids}"
    else:
        opening = f"The run stopped at its first failing step; --keep-going (or -k) runs past it. {listed}: {ids}"
    console.rule(Text("━━━ CI report", style="failed"), characters="━", style="failed", align="left")
    console.print(opening)
    # Each action with a step that did not pass, under its closing rule again: each such step, with the last lines it
    # printed, quoted as printed, and the file that holds them all. A step's failures are in run order, so an action's
    # are together.
    for action, failures_of_action in itertools.groupby(failures, key=lambda failure: failure[0]):
        console.rule(closings[action], characters="═", style="failed", align="left")
        for _, _, heading, step_log in failures_of_action:
            console.print(f"--- {log.FAILED_MARK} {heading}", style="failed")
            lines = step_log.read_text(encoding="utf-8").splitlines()
            while lines and not lines[-1].strip():
                lines.pop()
            for line in lines[-QUOTED_LINES:]:
                console.print(f"    │ {line}".rstrip(), style="failed.detail")
            if lines:
                console.print(f"    the whole output: {step_log}", style="failed.detail")
            else:
                console.print("    the step printed nothing", style="failed.detail")
    console.rule(characters="━", style="failed")
    # The steps --rerun would run, each action's ids together, in run order: each step not passed, in the run recorded
    # or in this one. An action whose steps have all passed is not named.
    not_passed = [
        (action, [step[0] for step in steps if key_of(action, step) not in passed_keys])
        for action, _, steps, _ in reached
    ]
    by_action = "; ".join(f"{action} {', '.join(ids)}" for action, ids in not_passed if ids)
    console.print(RERUN.format(steps=steps_counted(sum(len(ids) for _, ids in not_passed)), by_action=by_action))
    LOGGER.error(summary_line)
    if interrupted:
        # whatever started the run learns that Ctrl-C stopped it, as a shell script stops at a Ctrl-C (bao_base.program)
        program.end_by(signal.SIGINT)
    return 1
