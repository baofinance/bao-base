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
fails at the end: a run left going while no one watches ends with every failure in it. Ctrl-C stops a run either way.

A run that stops part-way, at a failing step or at Ctrl-C, carries on with `--retry` from the step that stopped, or
with `--skip` from the step after it; `--keep-going` combines with either. `tmp/.ci-state` records where it stopped,
from before each step starts until every step of the run has passed. Once a step fails the record stays at it, so a
run that kept going carries on from its first failure.

Each step opens with a rule across the screen: a dash and the step's name, then dashes to the screen's edge. The
command follows on a line of its own. The step ends with a line saying whether it passed, failed or was interrupted,
and how long it took. These print as a check's result does, at every verbosity.

A run ends with a report. Its first line says how the run ended, and lists the ids of the steps that failed. Then come
each step that failed or was interrupted, in run order, the step `--retry` carries on from, and a summary line
counting the steps that failed, passed, were interrupted and were not run.
"""

import argparse
import logging
import os
import re
import subprocess
import time
from pathlib import Path

import yaml
from rich.console import Console

from bao_base import log, summary
from bao_base.checks import THEME

LOGGER = logging.getLogger(__name__)

MARKER = "# ci-execute-next-line"

RESUME = (
    "Run 'yarn CI --retry' (or -r) to carry on from {step}, or 'yarn CI --skip' (or -s) to carry on from the step "
    "after it."
)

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


@log.entry_point
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="CI", description=summary(__doc__))
    parser.add_argument(
        "action", nargs="?", help="one folder of bao-base's .github/actions; without it, each one the workflows use"
    )
    parser.add_argument("-d", "--debug", action="store_true", help="list the steps a run would run, and run none")
    resume = parser.add_mutually_exclusive_group()
    resume.add_argument(
        "-r", "--retry", action="store_true", help="carry on the stopped run from the step that stopped"
    )
    resume.add_argument("-s", "--skip", action="store_true", help="carry on the stopped run from the step after it")
    parser.add_argument(
        "-k", "--keep-going", action="store_true", help="carry on past each failing step; the run fails at the end"
    )
    arguments = parser.parse_args(argv)

    actions_dir = Path(os.environ["BAO_BASE_DIR"]) / ".github" / "actions"
    workflows_dir = Path.cwd() / ".github" / "workflows"
    state_file = Path.cwd() / "tmp" / ".ci-state"
    action_argument = arguments.action
    resuming = arguments.retry or arguments.skip

    # What a stopped run left: the action argument it was given, where it stopped, and the actions it finished. A new
    # run leaves the file alone until it records its own first step, so a run stopped by a mistyped action name or a
    # broken action.yml leaves the stopped run resumable.
    stopped_action = ""
    stopped_step = 0
    completed: list[str] = []
    if resuming:
        if not state_file.is_file():
            invocation = f"yarn CI {action_argument}" if action_argument else "yarn CI"
            LOGGER.error(f"no .ci-state file found — run '{invocation}' first")
            return 1
        text = state_file.read_text()
        record = {words[0]: words[1:] for words in (line.split() for line in text.splitlines()) if words}
        stopped = record.get("stopped", [])
        if len(stopped) != 2 or not stopped[1].isdigit():
            LOGGER.error(f"{state_file} does not record where a run stopped; it holds:\n{text}")
            return 1
        stopped_action, stopped_step = stopped[0], int(stopped[1])
        completed = record.get("completed", [])
        stopped_run = " ".join(record.get("action", []))
        # An action argument says which action to run; --retry and --skip carry on the run that stopped. Naming
        # another run than the one recorded asks for both, and either reading does something nobody asked for.
        if action_argument is not None and action_argument != stopped_run:
            if stopped_run:
                LOGGER.error(
                    f"the run to resume was started as '{stopped_run}', so it cannot be resumed as '{action_argument}'"
                )
            else:
                LOGGER.error(
                    f"the run to resume was started with no action, so it cannot be resumed as '{action_argument}'"
                )
            return 1
        # carrying on covers what the stopped run covered, so a bare --retry needs no argument back
        action_argument = stopped_run or None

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
    if resuming and stopped_action not in actions:
        LOGGER.error(
            f"the run to resume stopped in '{stopped_action}', which this run does not cover\n"
            f"this run covers: {' '.join(actions)}"
        )
        return 1

    # Every action is read before any step runs, so a malformed action.yml stops the run before it has run anything.
    # Each action the run reaches: its name, the workflows that use it, its steps, and the step it starts at.
    reached: list[tuple[str, str, list[tuple[str, str]], int]] = []
    skipped: list[str] = []
    for action, workflows in actions.items():
        if resuming and action in completed:
            continue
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
        # One name stands for one command: in every message, and in the record a resume reads.
        names = [name for name, _ in steps]
        shared = sorted({name for name in names if names.count(name) > 1})
        if shared:
            LOGGER.error(f"{action_yml} names more than one replayed command {', '.join(shared)}")
            return 1

        # Only the action the run stopped in starts part-way; the ones after it have not been reached.
        start = 0
        if resuming and action == stopped_action:
            if stopped_step >= len(steps):
                LOGGER.error(
                    f"the run to resume stopped at step {stopped_step + 1} of {action}, which has {len(steps)}"
                )
                return 1
            start = stopped_step
            if arguments.skip:
                LOGGER.info(f"Skipping {name_of_step(action, start, steps)}: {steps[start][1]}")
                start += 1
            else:
                LOGGER.info(f"Retrying from {name_of_step(action, start, steps)}: {steps[start][1]}")
        reached.append((action, workflows, steps, start))

    # The file is removed at the end only when it records this run: the stopped run this one carries on, or a run
    # that recorded a step of its own.
    records_this_run = resuming
    # What the steps came to: for each step that failed or was interrupted, in run order, its id and its line in the
    # report; and the count passed.
    failures: list[tuple[str, str]] = []
    passed = 0
    interrupted = False
    # the step the file records for a resume to carry on from, which the report names
    resume_from = ""
    # the rule and the closing line of each step, beside the run's other messages
    console = Console(stderr=True, theme=THEME, markup=False, highlight=False, soft_wrap=True)
    for action, workflows, steps, start in reached:
        LOGGER.info(f"=== {workflows} -> {action} ===" if workflows else f"=== {action} ===")
        for index in range(start, len(steps)):
            step_id, command = steps[index]
            step_name = name_of_step(action, index, steps)
            # A rule cuts a title wider than the screen, so the command follows whole, on a line of its own.
            console.rule("- " + step_name, characters="-", style="info", align="left")
            LOGGER.info(f"+ {command}")
            if arguments.debug:
                LOGGER.debug("skipping execution")
                continue
            # The step to resume at is recorded before the step runs. A run stops in three ways, and only a failing
            # step returns here: Ctrl-C stops this process along with the step, and a machine that goes away runs
            # nothing more. With it goes the run it belongs to: the action argument (empty when the workflows chose
            # the actions), so carrying on resumes that run, and the actions finished, so a resume skips them by name.
            # Once a step has failed the record stays at it, the first failure: every step before it passed.
            if not failures:
                state_file.parent.mkdir(parents=True, exist_ok=True)
                state_file.write_text(
                    f"action {action_argument or ''}\nstopped {action} {index}\ncompleted {' '.join(completed)}\n"
                )
                records_this_run = True
                resume_from = step_name
            # The shell GitHub gives a step, in a process of its own: a failing command ends the step, and a cd or an
            # environment change stays in it. BASH_ENV is dropped: --noprofile and --norc do not cover the one
            # startup file a script shell reads.
            started = time.monotonic()
            step = subprocess.Popen(
                ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", command],
                env={name: value for name, value in os.environ.items() if name != "BASH_ENV"},
            )
            try:
                status = step.wait()
            except KeyboardInterrupt:
                # Ctrl-C reaches the step too: the run stops once the step has ended.
                step.wait()
                took = time.monotonic() - started
                console.print(f"{log.FAILED_MARK} {step_name} interrupted after {took:.1f} s", style="failed")
                failures.append((step_id, f"INTERRUPTED at {step_name}: {command}"))
                interrupted = True
                break
            took = time.monotonic() - started
            if status == 0:
                console.print(f"{log.PASSED_MARK} {step_name} passed in {took:.1f} s", style="passed")
                passed += 1
            else:
                console.print(
                    f"{log.FAILED_MARK} {step_name} failed with exit status {status} in {took:.1f} s", style="failed"
                )
                failures.append((step_id, f"FAILED at {step_name}: {command} (exit status {status})"))
                if not arguments.keep_going:
                    break
        if interrupted or (failures and not arguments.keep_going):
            break
        completed.append(action)

    # A --debug run runs no step, so it finishes no run and leaves the file as it found it. A run with a step that
    # failed or was interrupted leaves the file for --retry and --skip.
    if not arguments.debug and records_this_run and not failures:
        state_file.unlink(missing_ok=True)

    if skipped:
        LOGGER.info("\n".join([f"=== commands not executed (add '{MARKER}' above to run) ===", *skipped]))

    # the ids of the steps that failed, in run order: an interrupted step is the last of the failures, and did not fail
    failed = [step_id for step_id, _ in failures[: len(failures) - int(interrupted)]]
    # Each step the run reached, counted by what it came to: passed shows at zero, the others only when they happened.
    counts = {
        "failed": len(failed),
        "passed": passed,
        "interrupted": int(interrupted),
        "not run": sum(len(steps) - start for _, _, steps, start in reached) - passed - len(failures),
    }
    summary_line = "CI: " + ", ".join(
        f"{count} {outcome}" for outcome, count in counts.items() if count > 0 or outcome == "passed"
    )
    if not failures:
        LOGGER.info(summary_line)
        return 0

    # The report opens by saying how the run ended, and which steps failed.
    listed = f"{len(failed)} step{'' if len(failed) == 1 else 's'} failed"
    ids = ", ".join(failed)
    if interrupted:
        opening = f"Ctrl-C stopped the run at {failures[-1][0]}."
        if failed:
            opening += f" {listed} before it: {ids}"
    elif arguments.keep_going:
        opening = f"The run kept going past each failing step (--keep-going). {listed}: {ids}"
    else:
        opening = f"The run stopped at its first failing step; --keep-going (or -k) runs past it. {listed}: {ids}"
    LOGGER.error("\n".join([opening, *(line for _, line in failures), RESUME.format(step=resume_from), summary_line]))
    # 130 is the shell's status for a run Ctrl-C stopped
    return 130 if interrupted else 1
