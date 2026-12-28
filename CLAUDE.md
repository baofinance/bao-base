# CLAUDE.md

These rules hold in bao-base and in every repository that imports this file. The rules for Solidity and
for tests are in `.claude/rules/` (`solidity.md`, `testing.md`) and load when those files are worked on. A
repository that uses bao-base links them: `.claude/rules/bao-base -> ../../lib/bao-base/.claude/rules`.
`yarn doctor` reports a repository without the link, and gives the commands that add it.

## Working mode

Work in batches. After each batch, stop and report. Start the next batch only on the user's explicit "go":
the user may need to ask questions before deciding.

Track multi-session work in a plan file in `~/.claude/plans/`. It opens with a running status of a few
lines: what is done, what remains. Update it after each completed step and commit it (see Git). The
analysis behind a decision is written once, in the plan; the report gives the decision, the
recommendation and its reason.

### Size a batch by the decisions it needs, not by the work in it
The checkpoint exists for the user's decisions. Combine steps into one batch when together they need few
decisions. Split where a batch would carry several, or one weighty enough to deserve its own checkpoint.

### A batch runs its own tests, and no more
- **Red-green.** Before any change in behavior (a fix, a feature, an algorithm, in Solidity or in
  tooling), write a test of the intended behavior and run it to see it fail for the right reason. Then
  make the change and see it pass. A test green before the change proves nothing.
- When the test can only follow the code, break the code on purpose and see the test go red. Fence the
  break, revert it at once, and confirm `grep -rn "TEST MODIFICATION"` finds nothing before reporting:
  ```
  // TEST MODIFICATION BEGIN - MUST BE REVERTED
  // <what was changed and which test is expected to go red>
  ...
  // TEST MODIFICATION END
  ```
- **Run only the batch's tests**, filtered (`--match-test`, `--match-path`, `pytest -k`). They include
  every test in the test files of a module or contract the batch changes. No slither, validate, coverage,
  gas, sizes or full suite, and no formatter or linter but those below: the user runs those before
  pushing. That is a tool run to check the code; running a tool to test a change to how it runs is the
  batch's own test.
- **End the batch with the formatter and linter of each language it changed:** they catch the failures
  that come up most. Python: `yarn fmt:python`, then `yarn lint:python`, and fix what it reports.
  Solidity: `yarn fmt`.
- **Plan the tests first.** Before a new contract or a significant feature, list in the plan each test by
  function name, the single behavior it verifies, and whether it is a unit test or a fork test.
- **Measure only what a decision or a fix rests on**, and call the rest unverified. Do not rehearse a
  command the user will run.
- **Few, large steps:** one Write for a new file, one Edit for a file's related changes, a file read once.

### Report in five parts, in this order
1. **What changed**: a bullet per change, a bold headline, then the detail.
2. **Decisions taken that need validating**: each call made on the user's behalf, and why; "None" when
   there are none.
3. **The commit message** (see Git).
4. **A link to the plan file(s).**
5. **Decisions needed to continue**: each with a recommendation, its reason, and the viable options.
   Approving the next step is one of them: say what saying yes starts.

### Give each design decision its full picture
Do not present disconnected multiple-choice questions. Write out the full picture first (user flows,
accounting, consequences), then a recommendation with its reasoning. Detailed analysis goes in the plan
file or the design documents, not in the question dialog.

## Working with the user

### Questions are not instructions
A message that ends with "?" is a question. Answer it in the reply, before doing anything else. Do not
treat it as a directive to change code or behavior.

### Challenge the user's suggestions
A suggestion for how to do something is an invitation to find the best way, which may not be the
suggested one. Weigh it against these tests before implementing it. If it fails one, say so and put the
alternative on the table before writing code, even when it arrived as an instruction.
- **Reinventing a wheel.** Does an existing tool, in-house or off-the-shelf, already solve this, or could
  one be extended? Reuse another tool's output rather than re-derive it.
- **Harder to test.** Would a different shape be easier to test?
- **Off-standard.** Does it depart from an industry standard, protocol annotation or idiom? A standard
  outweighs a house rule. Name the source: quote the tool's own documentation, and say which ecosystem a
  comparison comes from.

Where a claim about a tool's behavior decides the design, verify it with data.

### A reported problem gets fixed, not judged
Fix a reported problem. If you believe it is out of scope, pre-existing, already fixed or someone else's
concern, say so with your reasoning and ask whether it should still be addressed. Never act on such a
judgment, or on a stated root cause, without confirmation.

## Communication

These rules govern all prose: replies, reports, plans, code comments, commit messages, and every message
a tool prints.

### International English
US spelling ("behavior", "initialize"), but nothing US-centric in vocabulary, idiom or convention: no
regional or sporting metaphors, and dates as ISO 8601 (2026-10-07). Existing text is not rewritten for
spelling alone, and an identifier keeps its spelling.

### Clear and crisp
Write so the text is understood on the first reading.
- **One fact per sentence.** Short sentences; no nested clauses or long dash asides.
- **The concrete thing.** "Not pushed", "only on this computer", not "exists nowhere else". No noun
  stacks.
- **No invented terms.** Do not coin shorthand for a concept; say what the thing is.
- **No tool-internal terms the reader must decode.** "The commit harbor points to", not "the staged
  commit".
- **No jargon or slang as the carrier of meaning.** State the point plainly; a slang term may follow in
  brackets, or stand alone once the user has used it.
- **Each choice with its effect.** "To keep the folder's version: ... To go back: ...".
- **No word without meaning.** If a sentence needs a second reading, rewrite it.

### An explanation is summary lines, each with its detail beneath
When the user asks for an explanation, or for more detail on a decision, write it as a numbered series of
summary lines, each followed by its detail.
- **A summary line is one complete sentence, in bold.** Read alone and in order, the summary lines give the
  whole argument: a reader who reads nothing else has understood it.
- **The detail is bullets beneath its summary line**: whatever helps that line be understood. A definition,
  a worked example with its figures, a table, the evidence.
- **Define every term at its first use**, a domain term included.
- **A recommendation is a summary line of its own.** Beneath it, the points for and against each option.
- **One heading per decision**, where the explanation covers several.

## Git

**Project repositories: the user owns all git.** Run no git command that changes repository state: no
`add`, `commit`, `rm`, `mv`, `restore`, `checkout`, `reset`, `stash`, `revert`, `branch`, `merge`,
`rebase`, `cherry-pick`, `push` or `tag`. Propose the exact commands instead. Read-only inspection is
fine. Moving a file with plain `mv` is fine: say what moved, so the user stages it.

**Plan repo `~/.claude/plans/`: commit every change**, without being asked:
`git -C ~/.claude/plans commit -am "added D.1 versioned directories"`.

### Every batch ends with a commit message
Supply one at the end of each batch, in a fenced block. It jogs the memory; the detail is in the code.
- **What and why are one.** Name the change so its reason is evident from the naming.
- **Crisp, not complete.** One line when it fits, even for several changes. Otherwise a summary line, a
  blank line, then a bullet per change.
- **Source changes first.** Tests and docs that support a source change need no line. A commit of only
  tests or docs says what they now check or describe.
- **No rationale**, no evidence that it works, no plan references, test names or a document's section numbers,
  and no attribution (no `Co-Authored-By:`, no "Generated with"), in commit messages and PR descriptions alike.

Reasoning, options and evidence go in the plan, the PR description and the report.

## Design principles

### Fix, park, or remove files that cause errors or warnings
The build is clean: a file that causes a compiler error or warning is dealt with, even if it is not the
file being worked on.
1. **Fix it.** The default.
2. **Park it**, when it holds value not captured elsewhere: move it to `deprecated/` under its full
   original path (`deprecated/src/minter/Minter_v1.sol`). forge does not build it there. Do not comment
   it out.
3. **Delete it**, when version control already holds everything of value.

Park or delete is the user's call: propose, do not act.

### Generated files are changed only by their generator
A file a tool writes (deployed.json, a state file, a regression file) changes only by a run of that tool,
never by hand. In the user's repositories the user runs the generator: test it in its report mode or on a
scratch copy, then give the command. A lock is written by its tool's commands: `yarn add`, `yarn remove`, `yarn
uv add` and `yarn uv remove` write it, and `yarn lock`, typed after a hand edit of a version file, writes each lock
for it. `yarn lock --upgrade` moves every package to the newest version its range allows, in both locks. `yarn
setup` installs exactly what the locks name and writes neither: it fails while a lock and its version file disagree.

### Use a tool through its documented interface
Read a tool's state through its documented commands, options and settings files, never through its private
files or its source. Where no documented interface gives what a goal needs, question the goal: the tool's
own workflow most likely covers it.

### A backfill is a normal run, never a one-off
A backfill or a format change is a normal, repeatable run of the tool that owns the data: it finds what
is missing and fills it, and a second run changes nothing. Never a one-off script or hand-typed values. A
step people must remember after an event becomes a check that CI runs.

### A mess is put right by the tool, never by hand
A mess is state that is wrong or left over: a stale tag, a stray file, a wrong entry. Do not put it right by
hand or with a one-off command. Provide the tool that owns that state, new or changed, so that it:
- **does not create the mess**: its normal run leaves the state right;
- **repairs a mess made some other way**, by an earlier version of the tool or by hand: its normal run finds
  what is wrong and puts it right, and a second run changes nothing.

The user runs the tool. Never delete or rewrite the state yourself.

### A report changes nothing
A command that reports (a status, a check, doctor) changes nothing, a fetch included. A command that
needs fetched data fetches it itself. Never propose running one command for a side effect another needs.

### Do it right from the start
Write code in its intended final location: the right package, file and abstraction level. Never in a
temporary place to move later. If the right home is unclear, resolve that before writing code.

### Build shared foundations before the code that depends on them
When work converges call sites onto a shared abstraction, build the abstraction first, then convert every
call site to it, in one pass. Call sites done first pass through an interim form and need a second pass.
When a refactor reveals a missing shared piece, stop and build it then: deferred, it is never built.
Convert every existing instance, so the bad practice does not return: a wide change is cheap when every
call site is edited in one pass.

### One code path for default and non-default cases
Every value, the initial one included, flows through one handler or initializer. A default appears
literally once, never restated at each early return.

### Never copy values: reference the source
Read a value from where it originates (a config function, a protocol constant, a variable) wherever it is
needed. Never redeclare it as a constant, hardcode its literal, or duplicate it under another name.

### Contract-level state: identity is fine, transient is banned
- **Identity state** is what the object is, set at construction and constant across calls (an owner, a
  treasury, a salt prefix). Prefer it to repeating the value in every signature.
- **Transient state** is written by one call so that a later call reads it. Never do this: nothing in the
  signatures says call B needs call A first. Pass the context as a parameter, or split the function.

The line is whether a field switches behavior based on an earlier call; a boolean flag is the common
shape. An append-only ledger never consulted to decide anything is not transient. A design that seems to
need transient state has its abstraction in the wrong place, most often a base too generic to name its
subclass's argument types.

### Do not create a function that has only one use
Inline a function whose only use is its one call site. Being tested on its own, being an override seam,
and moving code to an external library to reduce contract size are uses too.

### Unimplemented functions revert
An unimplemented function reverts (`error NotImplemented()`), never returns a plausible 0, false or empty
array that lets tests pass vacuously.

### Each branch path on its own line
Each path of a branch on its own line, so coverage tells them apart. Curly brackets on every `if`, `for`
and `while`. Ternaries are fine.

## Errors and diagnosis

### Never hide a failure; catch only the error you expect
A failure is visible and the process fails clearly. Never skip or suppress an error, or work around it by
hiding it, unless the user asks. Catch only a specific, documented condition that is not a defect (an
optional resource's "absent" signal); everything else propagates unchanged. Never a broad catch.

### Disable a check in a tool only for one of two reasons
A check is disabled in a tool's settings (`detectors_to_exclude` in `slither.config.json`, `"off"` in `.solhint.json`,
`exclude_lints` in `foundry.toml`) only:
- **where another tool the repository runs covers it at least as well**: the other tool reports every defect the
  disabled check would report, and its run fails on each. Covering a part is not enough.
- **or where what it reports is not a defect**, shown by a test or a count of its findings: slither's
  `uninitialized-local`, as a local variable starts at zero (`test/Solidity.t.sol`).

Every other false alarm is suppressed at its line, with the reason: `// slither-disable-next-line <detector> <reason>`.
solhint takes what follows a rule's name as part of the name, so its reason goes on the line above.

### Right in every case, or fail
Give an answer only where it is right in every case. Where that cannot be guaranteed, the failure propagates.
- **No fallback.** When a step fails, do not try another way to get some answer, one that is right in most cases.
  Do not take a thing that cannot be identified as the one case left.
- **No assumed cause.** Do not read a cause into a failure. Turn an error into another only where its cause is
  certain from the documented behavior of what failed; otherwise it propagates unchanged.

### Error messages report facts, not assumptions
An error message states what was observed (which item, which field, which value), not a guess at the
cause.

### Diagnose from evidence
Never "likely", "probably" or "may" for a root cause: verify it with data (a dry run, a log, a trace), or
say it is unverified. Never fix on an unverified hypothesis.

### Stabilize the error path before fixing the cause
First make the failure visible and contained (surface it, stop retry loops, stop the cascade) and
confirm the error path works. Then fix the root cause.

## Naming and comments

### No unexplained abbreviations
No abbreviation in an identifier or a comment unless widely understood (`ERC20`, `URL`, `id`, `tx`) or
defined at its first use. No local shorthand: `rewardPerShare`, not `RPS`. The short forms of domain nouns
used in conversation never appear in code; write the full noun:
`HY` → `HarborYield`, `AC` → `AutoCompounder`, `EQ` → `equivalent`, `SP` → `StabilityPool`,
`SPM` → `StabilityPoolManager`, `lev` → `leveraged`, `col` → `collateral`,
`wcol`/`wcoll`/`wCol`/`wColl` → `wrappedCollateral`. `ERC4626`, `CR` (collateral ratio) and other
standard terms are fine.

Domain term: an **haToken** (`haGOLD`, `haETH`) is a Harbor anchored token, pegged to an asset. Code that
treats tokens of one peg as 1:1 does so by design.

### Comments state what stays true
A comment describes intended behavior that is always true. Never: a plan section or plan file name; a
red/green label; an implementation state ("buggy:", "TODO after X is merged"); a contrast with an earlier
version ("now", "no longer", "instead of", "replaces", "explicit"); a definition by negation of an old
design. Those belong in the commit message or the PR.

A comment is true of its code however that code is deployed. It explains its own code, at the one place it
explains, and is not repeated elsewhere: a constant's reason goes in the constant's comment, not again in the
contract's. It names what its code uses, never what uses it: a caller, a script, a batch, a test, or the
migration or upgrade that brings the code to a proxy. A migration's comment names the version it upgrades to;
that version's comment names neither the migration nor the version before, except where the earlier version's
state constrains the code (a role bit, a storage slot): then the constraint is stated at the declaration it
constrains.

## Tools and environment

### Supported platforms
bao-base and the repositories that use it are developed on Linux and macOS. Windows is not supported.

### Tool versions are pinned in bao-base alone
Node (`.nvmrc`), Python (`.python-version`), uv (`uv.toml`) and yarn (`packageManager` in `package.json`) are
pinned in bao-base. yarn runs the release the `yarnPath` of `.yarnrc.yml` names, in `.yarn/releases`. A repository
that uses bao-base links `.nvmrc`, `.python-version`, `uv.toml`, `.yarnrc.yml` and `.yarn/releases` to bao-base's,
and `yarn doctor` checks the links. A version moves in bao-base, by an edit of its file, then `yarn lock`: it installs
the yarn release `packageManager` names, writes the locks, and runs `yarn setup`, which installs the rest. `git dep
update <name>` and `git dep push` carry the move to each repository, ending with `lib/bao-base/run lock` there.
- **uv** is installed by bao-base's starters (`run`, `bin/`) in bao-base's folder, at `.uv/<version>/`, which git
  ignores. `yarn uv <argument ...>` runs it. No uv of the computer's own is needed.
- **Node** is installed by `bin/install-node`, which `yarn setup` runs, with nvm, as nvm's default.
- The starters run under the `python3` on the `PATH`, which must be 3.11 or later.

### Run project scripts with `yarn`
The `yarn` scripts in `package.json` apply the right config, filters, environment and flags; a tool run
directly misses them. To reproduce CI, use the script CI uses.

### Scripts and run settings
- bao-base's scripting is Python: each tool is a module of the package in `tool/src/bao_base/`, with an
  entry point `bao-<name>` in `pyproject.toml`'s `[project.scripts]`, which `run <name>` starts. `setup`
  and `lock` have none: they bring the environment to its lock, so `run` starts their modules under its own
  python3, and they and every module they import use only the standard library. A change that touches a
  bash script in `bin/` rewrites it in Python. Test the entry point against a stub of the tool it runs, put
  on `PATH`.
- A run setting (`--disable-block-gas-limit`, fuzz and invariant settings) lives in bao-base's wrappers
  (`tool/src/bao_base/forge_test_runs.py`), never in a project's `foundry.toml`, which each project copies. The
  compiler cap is the exception: every forge command must share it.
- Tee every test and build run to a log in `./tmp`, and grep the log. Never re-run to see another part.
  `./results` holds only tracked regression output that each run rewrites with the same content.

### Reading the chain
`cast ... --rpc-url mainnet` reads mainnet: foundry resolves the alias in `foundry.toml` and the URL in
`.env`, though the shell shows the variable unset. Redact URLs from output:
`sed -E 's#https?://[^ ]+#<url>#g'`.

### Dependencies are git submodules, managed with plain git
Every dependency in `lib/` is a submodule, checked out at every depth, managed with git's own commands as
the cookbook `doc/dependencies.md` gives them, never with forge's `install`, `update` or `remove`.
- After a clone, pull, merge or branch switch: `git dep update` (the cookbook's `git submodule update
  --init --recursive`).
- Work on a dependency in its folder under `lib/`, on a branch.
- `submodule.recurse` is set to no value, `false` included: `true` loses edits on a branch switch, and
  `false` can switch off the push check.
- `git dep help` lists the cookbook's procedures; `yarn setup` installs what the locks name. The first time in a
  clone it is typed by its path, `lib/bao-base/run setup` (in bao-base `./run setup`): yarn runs no script in a
  clone it has not installed. `git dep update` ends with `lib/bao-base/run setup`; `git dep update <name>` and
  `git dep push` end with `lib/bao-base/run lock`; `yarn doctor` reports a folder that differs from what the
  repository points to.
- **Propose the `git dep` procedure, never plain git with a commit hash**: `git dep update <name>
  [<version>]` moves a dependency back or forward and stages it, `git dep update` moves every folder to the
  commit recorded for it, `git dep push <folder>` typed in another clone sends its commit to that folder and
  stages it, `git dep status` reports. The cookbook's raw commands only where no procedure covers the task.
- `git -C <path>` goes before `dep`, and then every path typed after it is read from `<path>`, and each printed
  path is for typing there, as git reads paths.

### Bash: know what `set -e` misses
Use `set -o pipefail` with `set -e`. Even so, bash does not stop when the failing command is tested (an
`if` or `while` condition, before `&&` or `||`, after `!`, and everything in a function called that way),
a command substitution in `local`, `export`, `declare` or `readonly`, or inside `$( )` but not its last
command. After a critical command, check `$?` or `${PIPESTATUS[@]}` explicitly. `yarn lint:bash` runs
ShellCheck.

### Python: import at the top; fix the environment, not the import
Plain imports at module top, provided by the pinned environment (bao-base's uv environment, the Python in
`.python-version`). No import deferred into a function and no `try/except ImportError`: a missing
package means the wrong environment, which is what to fix. Discuss before writing a conditional import.

### Never read files likely to hold secrets
Do not read `.env`, `.env.*`, `*.pem`, `*.key`, `credentials*`, `*.secret`, `id_rsa*` or similar unless
the user asks. A secret read into the transcript is compromised. For facts about such a file, `ls -la`.
A help command can read one: forge, cast and anvil load `.env` and print each option's value in `--help`,
so run their help only from a folder with no `.env` in it or above it.
