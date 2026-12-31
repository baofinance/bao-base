# Deployment System Design

## Purpose

- Deterministic contract addresses across chains using CREATE3 via the BaoFactory singleton.
- One deploy code path for production scripts and forge tests — context gates select persistence and
  execution behaviour, so tests exercise the same code production runs.
- Owner actions on live (multisig-owned) systems captured as Safe transaction batches.
- Incremental deployments with state preserved as JSON.

## Cross-Chain Determinism

### Why CREATE3 and Nick's Factory?

**CREATE3** provides bytecode-independent deterministic addresses depending only on deployer and salt.
This enables predicting every address before deployment, eliminating order dependencies and enabling
circular references (a contract can bake another's address in as an immutable before that contract exists).

**Nick's Factory** (`0x4e59b44847b379578588920cA78FbF26c0B4956C`) deploys the BaoFactory deterministically
via CREATE2, giving it the same address on every chain. While deployed on 100+ chains, new chains may
require manual deployment — see
[deployment instructions](https://github.com/Arachnid/deterministic-deployment-proxy#usage).

### The BaoFactory Singleton

All CREATE3 deployment goes through one **BaoFactory** proxy at a fixed, predictable address
(deployed via Nick's Factory; see `bao-factory`'s `BaoFactoryDeployment`). It is multisig-owned; the owner
registers **operators** for a limited duration (`setOperator(operator, duration)`), and only a current
operator can deploy through the factory. `predictAddress(saltHash)` gives the CREATE3 address for any salt
without deploying.

**Result**: identical salt + the (identical) factory address ⇒ identical contract addresses on every chain,
and across independent deploy runs on one chain.

**The CREATE3 proxy.** For each contract, the factory first creates a proxy of 8 bytes with CREATE2, from the salt,
and the proxy creates the contract. forge lists that proxy among the contracts a run created, under the label
`<salt> (CREATE3 proxy)`, which `_predictAddressFromFullSalt` gives it beside the contract's own label, `<salt>`. The
proxy has no source. So on a live broadcast, where forge verifies each contract it created, forge warns of each proxy:
"We haven't found any matching bytecode for the following contracts". There is nothing to verify.

## Salt Structure

A full salt string is `<saltPrefix>::<key>`:

- **Salt prefix** — the system-wide namespace (e.g. `harbor_v1`), set exactly once per deploy run by the
  run's entrypoint (`_setSaltPrefix` is write-once; a second set reverts `SaltPrefixAlreadySet`, and
  predicting before any set reverts `SaltPrefixNotSet`). One `FactoryDeployer` instance is one deploy run.
- **Key** — the contract-specific path, built only with `SaltString.key(...)` (e.g.
  `ETH::fxUSD::minter`). Never concatenate salt strings by hand.

Separately-deployed systems (e.g. harbor, harbor-yield, harbor-swap, price aggregators) interconnect by
sharing the salt prefix: each run predicts the others' addresses with `_predictAddress` and can reference
them — even while still codeless — exactly as it references its own not-yet-deployed contracts.

## The Deployer Stack

- **`FactoryDeployer`** — address prediction (`_predictAddress`), proxy deployment + recording
  (`_deployProxyAndRecord`), deployment-state persistence, and end-of-run
  ownership transfer (`_transferAllOwnerships`).
- **`Deployer`** (extends FactoryDeployer) — Safe batch queuing (`queue`/`flush`), execution of the queued
  transactions under forge test (`_executeQueued`), and the `build()`/`run()` template for single-batch
  scripts.
- **`DeploymentState`** (library) — JSON state files: `load` an existing run's state, `fresh` for a run
  starting from nothing, `save` (atomic write, creating the file's folder). The state file paths come from
  `DEPLOY_STATE_FILE_READ` / `DEPLOY_STATE_FILE_WRITE`, and the batch folder from `SAFE_BATCH_DIR`, else
  `DEPLOY_STATE_DIR`'s `batch`, each read through a `virtual` function that a test overrides instead of setting the
  variable. run-script points the script at a `.pending` state file and a `batch.pending` folder. A run that succeeds
  moves its batches into `batch/`, and a broadcast promotes its state file. So does a run whose forge fails once every
  transaction its record names is mined with success, as when verifying on the explorer fails: it deployed, and it
  still fails. Any other failed run leaves both where they are, for debugging, so none of its batches is taken as a
  deploy. A run whose batches the script's newest save in `batch/` stands for saves none again: the save makes the
  same calls, file for file, and the node holds no execution of it (`script_deploy.saved_already`). So a script run
  again before its batches are executed adds no file.
  A deploy the node holds whose run's batches are in `batch.pending`, as when the run was interrupted after its
  broadcast, stops verify-script and run-and-verify, naming the moves that keep them. A live broadcast that deployed
  then writes `<salt>.state.md` beside the state file: what the explorer holds verified of each contract the state
  file holds (`etherscan-report`, which also runs alone). A report the explorer refuses fails the run, the deploy
  kept. run-script runs the script with
  forge's gas plus what memory up to forge's memory limit costs, so the memory limit bounds the run's memory. A state
  file records the
  implementations, the external libraries they link, and the proxies, each with the commit the run deployed
  from (`DEPLOY_SOURCE_COMMIT`, which run-script sets from a clean tree). Each proxy has its `salt`, and so has each
  implementation BaoFactory created (`_deployContractAndRecord`): with the file's `baoFactory` it gives the contract's
  address. An implementation a deploy created without the factory has none. A deploy records an implementation's
  proxy key, address and time; `save` takes its source, its contract and the libraries it links from its code
  and the build's artifact (`ArtifactCodeLib`), and records each library the same way. A proxy's
  `implementationHistory` lists the implementations it has run, the first the one it was created on; `save` refuses a proxy
  running an implementation with no entry. Each implementation and library entry, and each history item, carries a
  `label` worked out at each save (`JsonSerializer.labels`): the contract and the proxy's key for an implementation
  for one proxy (`Minter_v1(ETH::fxUSD::minter)`), the month for a shared one or a library (`Config_v1(2025-12)`),
  then the month, the day and an address prefix where needed to tell entries of one contract apart. The parser
  reads every schema the serializer has written; the serializer writes only the newest (schema 2).
  `verify-audit --write` completes the files of earlier deploys (`tool/src/bao_base/state_findings.py`): each implementation's
  source and libraries from the record, each library it links, each proxy's later implementations from its
  `Upgraded` events on Etherscan, an entry for each implementation a proxy runs that has none, and an
  implementation's salt where another state file here or in a dependency records it; all written through
  `script/deployment/StateFileUpdate.s.sol`. The check fails on a file it would change. A contract a
  dependency deployed, such as bao-base's pauser, is proved by the dependency's own record (`deployed.json` in its
  checkout): its entry takes the facts from there, in this repository's paths, and the recovery does not look for
  it. An implementation no record proves takes its source from Etherscan's verified source.

### The record and the tags follow `deployments/`

The record (`deployed.json`) holds the contracts the state files in `deployments/` name, and each lists the state
files that name its address. The tool reads nothing under `deprecated/`, and no history of a state file from git.

- **The check fails while the record and the state files differ.** It names each recorded contract no state file
  names, and each that lists other state files than name it. `verify-audit --push` pushes nothing until they agree.
- **`verify-audit --write` brings the record into step**, after it has completed the state files. It lists for each
  contract the files that name it, and drops each contract none names, saying which. Each contract keeps the commit
  that built it.
- **A deployment leaves the record when its state file is deleted, or moved out of `deployments/`.** A contract
  leaves it when its entry is removed from a state file. `verify-audit --write` removes the deploy's label in the
  run that drops it. To bring one back, restore its entry in its state file, in `deployed.json` and in
  `deployed-labels.toml` from git, then run `verify-audit --write`.
- **The deployment tags are the default branch's.** Every branch shares the tags, and each branch has its own
  record. The record at the tip of origin's default branch says what the tags are. So the tool makes, corrects,
  deletes, pushes and judges a deployment tag only where that branch is checked out and holds origin's tip of it. In
  any other checkout `verify-audit --write` writes the record and the labels file, `verify-audit --push` pushes the
  branch, the check judges no deployment tag, and each says why. Once the branch is merged, on the default branch,
  `verify-audit --pull --write` and then `verify-audit --push` make and delete the tags, and change no file. Until
  they have run, the check there fails. `doc/deployed-source-baselines.md` gives the steps.
- **A temporary tag keeps a deployed commit until its deployment tag is made.** A branch can be rewritten, squashed
  or deleted before then. So off the default branch `verify-audit --write` makes `deploy-pending/<commit>` on each
  deployed commit that no deployment tag of origin's is on, and `verify-audit --push` sends it with the branch. The
  check there fails on a deployed commit that has no deployment tag on it and no temporary tag here. Once a
  deployment tag is on the commit, `verify-audit --write` deletes the temporary tag here and `verify-audit --push`
  deletes it on origin.
- **A state file renamed in its folder is a new file.** Its contracts list it, so the record derives a tag under its
  name for each deploy, on the commit and with the time of the tag under the old name. `verify-audit --write` gives
  the new tag's label the old one's words and removes the old label. On the default branch it makes the new tag and
  deletes the old one, and `verify-audit --push` sends the new tag and deletes the old one on origin in one push, so
  origin holds the commit throughout.
- **A tag named by its commit is an earlier name of the deploy's tag.** Its name is `deploy/<chain>/<file>@<commit>`,
  with the commit's first 10 characters. Where the record holds no contract of its state file, as after the file is
  renamed, the record's tag on that commit for a state file of the same folder replaces it, in the way of a renamed
  file's tag above. Where the record derives several there, which one it stands for cannot be told, so it is judged
  as the tag of a deploy the record does not hold. Where it derives none, the tag is a person's.
- **Where a second state file names a recorded contract, each file has its tag on the commit.** The new tag needs
  a label a person writes.
- **A tag of a deploy the record does not hold is deleted.** It is named as the tool names one
  (`deploy/<chain>/<file>@<time>`), the record derives no tag of that name, and none in its place. Its state file
  is gone from `deployments/`, or names its contracts no more. On the default branch the check fails on it,
  `verify-audit --write` deletes it here, with its label where one is left, and `verify-audit --push` deletes it on
  origin, in its one push. The tool deletes
  it only where that loses nothing: every copy is the tool's own, lightweight or annotated with the tool's last
  line, and origin holds its commit by a branch or by a tag that stays. Any other is kept and listed, with the
  reason and the commands that delete it, and the run fails. A tag under any other name is a person's: the tool
  deletes it only as an earlier name of a tag the record derives, and otherwise leaves it alone under a state file
  the record holds no contract of.

### A contract several deployments use

A deployed contract is recorded once, by the repository whose build deployed it. A repository that uses it reads
that record through the dependency it holds in `lib/`.

| Kept | What it is | Where, for a contract several deployments use |
| --- | --- | --- |
| State file entry | the contracts one deployment's proxies use | every state file whose proxies use it, in any repository |
| Record entry (`deployed.json`) | the proof of which commit built its code | once, in the repository whose build deployed it |
| Tag | holds that commit on origin, under a name people read | one for each state file and commit, in the repository of the record entry |

- A repository whose proxies run another's contract, as harbor's run bao-base's pauser, takes the proof from the
  record in its checkout of that repository. It copies nothing into its own record and makes no tag. No file and no
  check of it names a tag of the other repository, so a tag renamed or deleted there changes nothing here.
- **The repository that built a contract cannot see the proxies of a repository that uses it.** It drops the
  contract from its record when its own state files stop naming it. The repository that uses it learns when it next
  moves its dependency: its check fails, since a contract its state file names has no proof. The repair is in the
  repository that built it: restore the entry in its state file, and `verify-audit --write` records and tags again.
  The commit is still on origin, since the tool deletes a tag only where origin holds its commit without it. So a
  contract other repositories use stays named by a state file of the repository that built it, as bao-base's
  `deployments/mainnet/harbor_v1.state.json` names the pausers.
- **A repository that uses a contract sees the other's record as its checkout holds it.** A contract just deployed
  there is proved here once the dependency is at a commit that records it.

## Deploy-Run Lifecycle

The five rules every deploy script follows are stated on `Deployer` itself
(`script/deployment/Deployer.sol`, contract header). In short: direct calls configure only what this run
deployed (temporary ownership); everything on a live system is queued; `_executeQueued()` marks a
synchronization point; batch construction reads only script-time state; each `flush()` is one Safe batch.

The three worked flows:

1. **First deploy of a system** (e.g. harbor's `deployHarborForPeg`, harbor-swap's `Deploy_Swap`): deploy
   contracts, configure them with **direct calls** while the deployer holds temporary ownership, then
   `_transferAllOwnerships()`. Little or nothing is queued.
2. **Deploying against a live system** (e.g. harbor-yield's `deployHarborYieldForPeg`, which grants roles
   on harbor's multisig-owned contracts): configure own contracts directly, **queue** every action on the
   live system, and call `_executeQueued()` at each point where later logic depends on those actions —
   a script run saves the batches for the multisig to execute in order; tests execute them inline at the
   same points. A later batch may be *constructed* only from state that exists at script time.
3. **Maintenance script on a live system** (e.g. harbor's `UpdateVolatility_*`, `Pause_*`): everything is a
   Safe transaction — override `build()` to queue, and the inherited `run(salt)` saves it. A script that takes
   arguments (harbor's `Pause_Pegs_mainnet`, the pegs to pause) declares `run(string salt, string[] arguments)`:
   run-script calls it with the words the command line gives after `--`, and forge refuses, by name, a script that
   does not declare it.

A script run saves its batches and executes none of them, on mainnet and on a local node alike. A broadcast ends by
naming the `verify-script` command that checks its deploy, then each batch, in the order saved. On mainnet the signers
execute each in the Safe app. On a local node
`run-batch <file> --salt <salt> --network <net> --local` stands in for them, as the run's last lines print it: it sends
each call as the batch's signer and mines the batch into one block, applied whole or not at all, as a Safe
transaction is. It prints the batch's block, its transactions, and the `verify-batch` command that checks it at
that block. Without `--local` it sends nothing: on the network the Safe's signers execute the batch. A local run and
run-batch each first have the node stamp each new block 1 second after the last (`anvil_fork.stamp_blocks_apart`):
anvil stamps with the wall clock and a fork gets no price feed updates, so a node left between runs would otherwise find
each feed past its heartbeat.

## Checking a Deploy and a Batch

`verify-script <script path> --salt <salt> --network <net> [--local] [--block <n>]` and `verify-batch <batch file>
[--salt <salt>] --network <net> [--local] [--block <n>]` run the checks of a deploy and of a batch, read on the node
they ran on: the contracts named after the script, `<Script>_Deploy` and `<Script>_Batch`, `<Script>` the script's
file name without `.s.sol`, wherever `script/verify/` holds them, failing when none ran. The five commands share one
command line (`tool/src/bao_base/command_line.py`): a script by its path; `--salt`, `--network` and `--local` on
each, `--salt` a check of the salt a batch file names; `-v` as forge's verbosity; after `--`, forge's other arguments
for verify-script and verify-batch, and the script's arguments for run-script and run-and-verify, where a first word
that starts with `-` makes them forge's, naming the script's entry point; any other argument refused before anything
runs. They name for the check, in the environment, the node, the
listing of the node's state files, and the batch file: for verify-script the last the deploy's run saved, for
verify-batch the one given. Each names the block checked, the one `--block` gives, or else its subject's:
verify-script the deploy's, the block of its last transaction, as a batch may have run after it; verify-batch the
first block after the deploy's that makes the batch's calls, searched as run-and-verify searches it. verify-script
first finds the deploy the node holds, as run-and-verify finds it (`tool/src/bao_base/script_deploy.py`, below), and
stops when there is none; it names the deploy's transactions (`transactions.tsv`, none for a deploy that sent none),
which a check may replay. verify-batch first finds the batch's execution in block n: on a node, the block's
transactions making the file's calls in order from
one sender; on a network, the Safe's `execTransaction` of them through MultiSend, or of a batch of one directly.
It names the block; writes the `Transfer` and `RolesUpdated` logs of that execution to `transfers.tsv` and
`role-updates.tsv`; and names their parties (`parties.tsv`) and the execution's transactions (`transactions.tsv`),
which the check replays. The listing, forge's results and the checks' readings go in one folder, `--out <folder>`,
by default `tmp/verify/<check>/`.
The output of each goes to the terminal only, as `run-script`'s and `run-batch`'s does.

`run-and-verify <script path> --salt <salt> --network <net> [--local] [--broadcast] [--account <name>] [-v...]
[-- <the script's arguments>]` runs the four in one command, on the local node with `--local`: the deploy; its check
at the deploy's block; then each batch the deploy saved, in order, and its check at the block it landed in. On the
local node run-batch
executes each batch; on a network the Safe's signers do, so the command stops at the first batch the network does not
hold, naming the command to run again once they have. Nothing is sent without `--broadcast`: the deploy is a dry run,
and the command stops after it. `-v` goes to the deploy and both checks; what follows `--` goes to the deploy alone,
as run-script takes it. Each step's section is headed by the command that
does it alone, whole, as it is typed from the folder the run is in; a batch on a network, which no command executes,
by its file. A failed deploy or batch stops it; a failed check does not, so one run leaves both received files to
review; a check that ran no test does, as it read nothing. It ends with each step's result, the step named as its
section is headed, and fails when any step did; a local
run ends with the command that does the same on the network. What the node holds already is not run again, read from
the node: the deploy, when it holds a
receipt of each transaction of one of forge's records of the script's broadcasts, every record read, as a local run's
and a network run's share the chain's folder; a batch, when a block after the deploy's holds its execution, searched
only in the blocks where the batch's signer acts, found by bisection on its transaction count on the local node and on
its Safe's nonce on a network. A script forge holds no record of, neither a broadcast nor a dry run, sends no
transaction. It is run each time, as a run changes nothing on the node: it builds what is left to do, and saves no
batch the node's batch folder holds already, unexecuted. Its deploy is its newest save of batches, the run's or, when
the run saved none, the one before, at the block stamped with the time they were built at (their
`createdAt`), found by bisection on block timestamps. So a second run after approving the received files, or after the
signers executed a batch, runs what is left.

Their checks read, and run nothing: the deploy and the batch are on the node already. A check is
`<Script>_Deploy is NodeCheck, <the repo's blocks contract>`, or `<Script>_Batch` (`script/snap/NodeCheck.sol`). Its
test calls `checkTheDeploy(check, restoredFrom, comparedWith)`, which reads the node at the block verify-script names,
the one the deploy left the node at (`selectTheDeployBlock`), or
`checkTheBatch(check, restoredFrom, comparedWith)`, which reads it just after the batch's execution
(`selectAfterTheBatch`): forked at the transaction that follows the execution in its block, which verify-batch names,
or at its block when the execution ends it. Each reads mainnet at a block of the fork-block registry it compares with
(`DeploymentCheckLib.checkAt`), `comparedWith`: the state the deploy found, or the state the batch found. A batch on
contracts users act on, which no registered block holds as the batch found them, is checked by
`checkTheBatchAgainstTheNodeBefore(check, restoredFrom)`: it compares with the node just before the execution,
forked at the execution's first transaction (`forkBeforeTheTransactions`), the block's earlier transactions applied. A
deploy on such contracts is checked by `checkTheDeployWroteNoListedProxy(check, restoredFrom)`, with no comparison: its
transactions, replayed in order on one fork just before the first, whatever blocks they span, write no slot of a proxy
the listing names. It fits a deploy of implementations only. The code check reads the implementation each proxy ran at
`restoredFrom`. It leaves out each implementation the check names in `_comparedByAnotherCheck()`: another repository's
deployment, which the check of its own deploy compares with the build that made it.

- **What it reads.** At both blocks, the views and the storage by layout of the proxies under the check's prefix,
  at the check's addresses, those the proxies' views return at either block, and the parties of the execution's
  transfers and role updates. A proxy whose type differs between the blocks is read by both types' layouts at
  both: a field only one layout has reads the same at both while nothing writes its slot. A label both define
  alike is read once; one they define differently is read by each, its type after it in brackets. A type the build
  lacks (a pauser no longer in the source) has no view and no layout: its proxy is read for its account facts and
  implementation, and by the other block's layout. Each slot the execution wrote that no layout names is read by
  its slot, so an entry of a mapping at an address no reading names is seen when the execution writes it.
  `DeploymentSnapLib` makes the reads; `snap` writes one at any block to a file.
- **The replay.** verify-batch's check replays the execution's transactions on the node from just before the
  execution, recording the slots they wrote and the ether they moved; each slot must hold just after the execution
  what the replay left in it, or the check stops. `checkTheDeployWroteNoListedProxy` replays the deploy's the same
  way, and stops on each slot of a listed proxy they wrote.
- **The approval.** No expected value is computed in code. The runner (`tool/src/bao_base/check_approval.py`) writes the changes
  between the two points, an entry a line per reading whose value differs, with its value at each (`(absent)` where
  a point has none), and the execution's transfers, role updates and ether, every address written as its name. A view
  that reverts is written as the error of the check's build (`out/_verify`) its selector names, its static arguments
  decoded; other revert data stays in hex. A view whose answer the listing reads raw, a struct or an array, is decoded
  by its outputs in that build, with eth-abi, and written an entry a field, named by its path after the reading:
  `config().redeemPeggedIncentiveConfig.incentiveRatios[0]`, a dynamic array by its `.length` and its elements. An
  answer that does not decode as the build's outputs stays in hex. An address the approved file does not name is
  proposed one, marked `# proposed`. An implementation a proxy the check reads runs is named by its type and the
  keys of the proxies the check reads running it, `*` in each field where they differ: `CheckPool(GOLD::*::pool)`,
  written to `implementations.tsv`. So its name does not depend on the proxies outside the check that run it, as a
  state file's label does. Else a state file's name (a proxy's key, an implementation's label), else the check's own
  (`PointCheck.named`, written to `names.tsv`), `address(0)` for the zero address, else `address(` and its first four
  hex digits `)`, a digit more while that name is taken. It compares the changes with the file a reviewer approved,
  `<Check>.<folder>.approved.toml` beside the check: a TOML array for each section, `names`, `rules`, `state`, then
  one for each kind of execution line the check reads (a batch's `transfers`, `roles` and `ether`; a deploy's none).
  Every entry is a row of values on a line of its own, ending with a comma, so a line copied whole in a diff tool is a
  whole entry. A value is in single quotes, a literal string, which takes a backslash as written. A whole number of
  10,000 or more is written as forge and cast print it, `8711264274495421 [8.711e15]`, the short form alone where it
  holds every figure, `1e18`; a rule matches that form. The comparison reads
  the values: notes (`#`), blank lines, spacing and the kind of quote take no part. Each section's opening line is
  followed by a note naming its columns, written afresh each run, and set apart from the section before by a blank
  line. A rule in the approved file's `rules` section, `['<contract>', '<reading>', '<before>', '<after>', <count>]`,
  takes the changes its four patterns match: Python regular expressions, each matching the whole field as written,
  the four one expression, so a pattern can refer to a group an earlier one captures (`\1`), the first matching rule
  taking a change. The changes a rule takes are left out of the comparison; the rule's count of them is compared in
  their place, and they are listed in the check folder's `ruled.tsv`. Rules take changes, not the execution. A file
  that is not TOML is refused with the line and column where the parser stopped; a line in the wrong form, quoted,
  with how its entry is written. Each is printed `<file>:<line>: <problem>`, which VS Code's terminal opens at the
  line. So is a rule that takes no change because its text is not escaped, `fee()` for `fee\(\)`, after the diff, with
  the fields to write and the number of changes the rule then takes. A difference fails the command, prints the unified
  diff, and leaves
  `<Check>.<folder>.received.toml` beside the approved file for the reviewer's diff tool; git ignores it, which
  `yarn doctor` checks. With no approved file the command leaves the received file, even when the check read no
  change, to approve by moving it to the approved file's name: nothing writes an approved file. On the local node,
  where a check's first file is approved, the check then waits for that approval and does not fail; on a network it
  fails, as the network's check compares with the file approved on the local node. Its `rules`
  section then proposes a rule, marked `# proposed`, for each set of two or more changes that differ only in a part of
  the contract's name (the market in `BTC::fxUSD::minter`) or in an address the reading names, as a rule written by
  hand: each field escaped only where re treats a character as special, the varying text `.*`, and where it occurs
  again, captured `(.*)` where it first occurs and referred to as `\1` after; the reviewer keeps, edits or deletes
  each. Against an approved file nothing is proposed: a deleted proposal's changes come back as lines. A role update is
  seen by its `RolesUpdated` log: a holder's
  roles are kept where no storage layout names them (BaoRoles' assembly).
- **The code, in both checks.** Each implementation the batch file installs (`upgradeToAndCall`) is the build's
  code of the type the listing names it by (`DeployedCodeLib`): compared exactly, but for the immutables, the
  libraries' addresses and the metadata. A source changed since the deploy in any other way fails the check. Each
  library the code links is compared the same way, at the address the code holds for it, and so is each library a
  library links; each place that holds a library's address holds the same one. Every code is asked of the node
  (`eth_getCode`): before any test runs, forge places the build's copy of each library at the address its
  deterministic deployer gives it, the address the deploy places the library at, and a fork holds that copy
  there, whatever the node holds. A library the deploy did not place fails the check. An implementation the batch
  installs only into proxies that each ran it at the block the code check reads, on mainnet, is not compared: it
  restores code its proxy ran, whatever today's build makes of its source. One that goes into any other proxy is
  compared.

The readings at both points and the block checked are written to the check's folder, and the check ends on the
state it checked, for the test to read more there. A test that reads the node itself selects that state first:
`selectTheDeployBlock()` or `selectAfterTheBatch()`.

## Context Gates: Production vs Test

The same code runs in both contexts; three gated points differ:

| Gate                       | Script run (forge script)                         | Forge test                          |
| -------------------------- | ------------------------------------------------- | ----------------------------------- |
| `_shouldPersistState()`    | write/read JSON state files                       | in-memory state only                |
| `_shouldWriteBatchFiles()` | write Safe batch JSONs for the multisig           | no files                            |
| `_executeQueued()`         | executes nothing: each batch is for its signer    | always executes, pranked as owner() |

The first two gates are virtual functions defaulting on the forge execution context, so a test exercising
the persistence or batch-file path itself can force them on. It writes under `results/`, where git shows any
change in what is written. Git cannot show a write that did not happen, so the test also checks that its own
run wrote the file.

`_executeQueued()` drains what it executes — each queued transaction executes exactly once no matter how
many synchronization points a run has, mirroring the multisig executing each saved batch once. A queued
transaction whose target has no code at execution time reverts (`CallTargetHasNoCode`) rather than letting
the call silently succeed.

## Proxy Deployment and Ownership

- **`_deployProxyAndRecord`** — deploys OpenZeppelin's `ERC1967Proxy` via the factory, initialized in the
  transaction that deploys it; for contracts taking an explicit deployer/owner in `initialize` (the
  HarborOwnable pattern). It leaves no initializer open, and refuses by name:
  - empty initialization data (`ProxyInitializationDataEmpty`);
  - a proxy whose initializer did not run (`ProxyNotInitialized`);
  - an implementation that can itself be initialized (`ImplementationInitializersNotDisabled`);
  - an implementation whose initializer is guarded by neither OpenZeppelin's `Initializable` nor a bao-base
    ownership mixin (`ImplementationInitializationGuardNotFound`).

  The initialization may upgrade the proxy, in the same call, to the implementation it runs from then on. The
  proxy's record then lists both, and both are checked as above.
- The deployer is the temporary owner during the run; `_transferAllOwnerships()` hands every recorded
  proxy to the configured owner (the multisig) at the end.

## Constructor vs Initialize

- **Constructor parameters** (become immutables): for values that are the same in every proxy of the type. One
  implementation then serves them all; changing such a value is a proxy upgrade.
- **Initialize parameters**: for a proxy's own values that stay fixed, above all the addresses of related
  contracts at predictable CREATE3 addresses. `initialize` checks them and writes them once to the proxy's
  storage, and no setter changes them.
- **Setter parameters**: for values that change at runtime. If an update function exists for a value, set it via
  that function rather than duplicating it in `initialize`.

## Testing

- Framework unit tests: `test/deployment/FactoryDeployer.t.sol`, `test/deployment/Deployer.t.sol`,
  `test/deployment/DeploymentState.t.sol` (bao-base), plus the factory's own suite in `bao-factory`.
- Test-side helpers: `test/BaoFactoryTestLib.sol` (`ensureBaoFactory()` — deploys/upgrades the singleton
  factory on a fresh chain or fork and registers the **caller** as operator, so composable deploy
  harnesses self-register). It registers through `script/deployment/BaoFactoryForkLib.sol`
  (`registerOperator(factory, operator)`), which a check calls to register the deploy run it holds.
- Consuming repos compose per-run harness instances (their own `FactoryDeployer` state, prefix set once by
  their deploy) to mirror production's separate deploy runs; see harbor-yield's
  `test/deployment/ComposedScenario.sol`.

## Rejected Alternatives

- **Timeout-based deployer revocation**: fragile deployment-duration assumptions can strand upgrades;
  operators have explicit durations set by the multisig instead.
- **Single-step ERC1967Proxy deployment for BaoOwnable contracts**: CREATE3 makes `msg.sender = proxy`,
  which breaks BaoOwnable's use of `msg.sender` for ownership. The stub adds one step per proxy but keeps
  compatibility; HarborOwnable-style contracts avoid the stub entirely by taking an explicit owner.
- **Safe Singleton Factory**: Nick's Factory exists on more chains.
- **Same-nonce EOA deployment**: a single out-of-order transaction on any chain breaks determinism.
- **Environment auto-detection by chain id**: hidden behaviour; the context gates are explicit functions
  defaulting on the forge execution context, overridable where a test needs the other path.
- **Separate test/production deploy code**: drift between paths is exactly what the context gates exist to
  prevent — tests run the production code with only persistence/execution gated.
