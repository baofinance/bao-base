---
paths:
  - "test/**"
  - "tests/**"
  - "script/verify/**"
  - "**/*.t.sol"
---

# Tests and checks

Red-green and the batch's test scope are in CLAUDE.md, "A batch runs its own tests, and no more".

## `test/` is permanent; `script/verify/` is temporary
- **`test/` holds the tests that stay.** `yarn test` and CI run every one, so each is deterministic: a fork
  PINNED to a block belongs here; anything reading the chain's head, live prices or balances does not.
- **`script/verify/` holds the checks of a script's deploy and batch** (`<Script>_Deploy`,
  `<Script>_Batch`), run by hand on the node they ran on, and retired to `deprecated/script/verify/` once
  performed. Run them through `lib/bao-base/run verify-script` and `verify-batch`: a plain
  `forge test --match-path` there runs nothing and exits 0.
- A test imports `script/` as it imports `src/`, check code included (solidity.md). It retires when what
  it tests has shipped (below), never because of what it imports.

Upgrade testing has two halves:
- **`test/` proves the MECHANICS**: the proxy accepts the new implementation, ownership survives, the
  contract is callable. Two inputs are right, as both are reproducible: a synthetic previous-version fixture,
  and a fork pinned at a block where the version deployed runs. The fork holds the state the upgrade will
  meet; there the test runs the upgrade through its batch's builder, as the signers will execute it.
- **`script/verify/` checks the actual deploy and batch** where they ran.
- `test/` tests the PENDING upgrade only: from the version deployed to the version in source. Read the
  version deployed on chain (`cast implementation <proxy> --rpc-url mainnet`): a state file's proxy entry
  names the implementation its deploy installed, not a later upgrade's. Delete a test of an upgrade that
  has shipped, or retarget it to the next.
- Call a pre-upgrade proxy through its old concrete type when the new interface changed a return to a
  dynamic type: Solidity decodes the return even when it is discarded, and reverts on the old empty one.

## A batch is checked wherever it runs
- **The script builds the batch and holds no logic.** The `.s.sol` names its inputs and calls a builder
  in `script/src/`. Tests call the same builder.
- **The end state is asserted once, with the batch's checks in `script/verify/`**, reached through one
  virtual seam (harbor's `_afterTheBatch`, `_upgraded`). The check selects the node just after the batch's
  execution (`selectAfterTheBatch`). The test in `test/` imports the same assertions and executes the batch on a
  fork at a pinned block. A check of what the batch is built from (a refusal, a derived amount) reads the state
  before it, in a contract of its own.
- **A check reads, and runs nothing**: it never deploys, builds or executes the action. It replays the mined
  transactions only to discover the storage slots they changed, to map each to an expected change; a write that
  maps to none is an error, approved or disapproved like any other difference. bao-base's `NodeCheck` reads
  the node and a reference. The reference is mainnet at a registered block: the deploy's check at the state the
  deploy found, the batch's before the activity began. A batch on contracts users act on takes as its reference
  the node just before its execution (`checkTheBatchAgainstTheNodeBefore`); a deploy on them is checked by its own
  transactions, replayed, writing no listed proxy (`checkTheDeployWroteNoListedProxy`). `DeploymentCheckLib.checkAt`
  reads the proxies under a prefix at both, views and storage by layout, and each slot the execution wrote. The
  runner compares the changes between the two, with the execution's transfers, role updates and
  ether, every address named, with the file a reviewer approved, `<Check>.<folder>.approved.toml` beside the
  check (`tool/src/bao_base/check_approval.py`): no expected value is computed in code. The file's rules take the changes their
  patterns match, and only their counts are compared; a fact that needs logic is a forge test's, which the rule's note
  names. Both checks compare each implementation
  installed and each library linked with the build's (`DeployedCodeLib`), except an implementation that restores
  what each proxy it goes into ran at the registered block the check names for a restore, and one the check names
  as another repository's deployment (`_comparedByAnotherCheck`), which the check of its own deploy compares with the
  build that made it: `HarborPauser_v1`, at `harborPauser()`, in a check of a pause.
- **Four commands, the same on a local node and on mainnet, `--local` the difference** (harbor's
  `script/verify/README.md` gives the steps): `run-script <script path> ... --broadcast` deploys and saves the
  batch, executing nothing; `verify-script <script path>` checks the deploy at its block, the block of its last
  transaction; the signers execute the batch (`run-batch <file>` on a local node); `verify-batch <file>` checks it at
  the block that executes it. `--block <n>` names another block. Each takes `--salt <salt> --network <net>
  [--local]` and `-v` as forge's verbosity. After `--` a check takes forge's other arguments, and `run-script` the
  script's arguments, which the script takes as `run(string salt, string[] arguments)`. `run-and-verify <script path>`
  runs the four in one command, `--local` the same difference, the script's arguments after `--`, not again what the
  node holds, but for a script that sends no transaction, which it runs each time; on mainnet it stops at each
  batch the signers have not executed. A check that runs no test stops it. Output goes in `--out`, by default `tmp/verify/<check>/`; tee each command's
  output.

## Tests verify intended behavior
A test verifies what the code is supposed to do. Open each test with a comment saying which behavior.
If the intent is unclear, ask: the specification is not in the code. Work from the source and the
existing tests, never from the coverage report; consult coverage only afterwards, as a check that nothing
was overlooked. Expected values come from a source the code under test does not use: config constants, a
formula recomputed in the test, never the code's own output fed back.

## Security tests: `test/security/`, one file per issue
An attack is tested when it is identified, with the design, never after the build. `yarn test` runs these
tests with the rest; `yarn test --mp "test/security/*"` runs them alone.
- **An issue** is a named way to take value or control that spans more than one call or more than one actor,
  or a published class of incident. A single refused call (a function only the owner may call) stays with
  its contract's tests.
- **One file per issue**, `test/security/<Issue>.t.sol`, contract `<Issue>Test`. The same issue in two
  repositories takes the repository's noun in its name (`HarborUninitializedProxyTakeover`).
- **The file opens with the description**, in three parts. THE ISSUE: what the attacker does, what it gains,
  who pays, and the source (an incident, a section of a spec, an audit finding). THE DEFENSE: what closes or
  bounds it, and where that is in the code. THE TESTS: what each group shows.
- **A test asserts closed or bounded.** Closed: the attack is refused, or gains nothing. Bounded: it gains no
  more than a bound the test computes from settings.
- **Reproduce the attack as a control.** Where the attack can be carried out on an unprotected form, the file
  does so, with the same attacking code that then fails against the protected form. A refusal proves little
  until the attack is seen to work.
- **Attacking contracts live in `test/security/attackers/`**, shared with the repositories that import this
  one. A contract written to be vulnerable is declared in its issue's file.
- **A defense not built yet has its test written first**, red until the step that builds the defense. The
  plan lists it as red.

## Assertions
- **Every `expectRevert` asserts a specific error**, with every argument that can be known:
  `abi.encodeWithSelector(Err.selector, args...)`; the selector alone only for runtime-derived arguments.
  Never a bare `vm.expectRevert()`.
- **Work out the expected error from the code**: the function, its modifiers, the libraries it inherits
  (a Solady `onlyOwner` reverts `Unauthorized()`; `SafeERC20` bubbles the token's revert). Never copy it
  off a trace.
- **Exercise every loop at 0, 1 and N ≥ 2 iterations.** Add a mode to the mock if a second iteration
  needs one.
- **Prefer `assertEq`.** Where approximation is genuinely required, derive the tolerance from the maximum
  possible error, state the derivation in a comment, and use `assertApproxEqAbs`, or
  `BaoTest.assertApprox(actual, expected, absTolerance, relTolerance)` where both bounds matter. Never a
  blanket percentage.
- **Pin a derived tolerance with `BaoTest.assertDiscriminates(actual, expected, tolerance, wrongValue,
  memo)`** when a plausible bug gives a concrete adjacent value (the ceiling where the code floors). Only
  meaningful when `|wrongValue − expected| > tolerance ≥ |actual − expected|`; otherwise use a one-sided
  invariant (`assertLe(Σparts, whole)`, `assertConserved`).

## Mocks
- **A mock matches the real dependency in both directions.** No validation the real one lacks (the call
  would revert in the mock and hide the gap), its permissiveness kept (a Solady token's silent transfer
  to zero), no function it lacks, and calls it does not handle answered as it answers them. Build the
  mock from the real ABI, verified against the deployed contract: a Curve crypto pool takes
  `exchange(uint256,...)` and its fallback swallows the `int128` form, which a mock built from the
  caller's assumption hid. Do model the behavior modes the code exercises (a partial fill, accruing yield).
- **A mock of a UUPS contract is deployable as an implementation**: `Initializable`,
  `_disableInitializers()` in its constructor, and an `initialize(...)` with the production signature, so
  the deploy script places it with `_deployProxyAndRecord`.

## Tests build their setup with the deploy scripts
Tests use the deploy scripts' contracts, upstream ones too (harbor-yield takes the Minter, StabilityPool
and StabilityPoolManager from harbor's `deployForPeg`). Compose one deploy harness per stack when
independent deploy instances are needed; inherit when one is enough.

A `setUp` holds only:
1. **Calls to the real deploy functions, in order**, after `_ensureBaoFactory()` and making the test
   contract the operator.
2. **Mocks at the deploy's own seams.** A contract this repo deploys: override its
   `deploy*Implementation`. A separate deployment reached by predicted address (oracles, the Swapper):
   `vm.etch` the mock at the address its pure getter returns (`_swapperAddress()`), inline, after the
   deploy chain has run. `vm.etch` copies code, not storage: set the mock's state with its setters or
   `initialize`.
3. **Minimal test-actor glue**: funding, roles, `_predictAddress` handles.

Anything else is reproduced deploy plumbing, and a defect: no hand-made `_deployProxyAndRecord`, beacon
or `DeploymentTypes.State`; no single-use `_installMock*At()` wrapper (a shared `installContractAt` is
fine); no `vm.mockCall` to stand in for an address (only to force one method's return in one test); no
test-only logic in a deploy script. Keep composition primitives public, so an outside layer (Python) can
drive them.

## Tests run in parallel
Forge runs tests in parallel in one process; a test must not change what another reads.
- Never create and then remove a file or directory in a test.
- Never `vm.setEnv`: read a variable through a `virtual` function, and override it in the test.
  `yarn validate` fails on `vm.setEnv`.
- A test that reads back its own output writes a marker at the path first and asserts it was replaced:
  the tracked copy from an earlier run is always there.

## `vm.prank` and `vm.expectRevert` bind to the next external call
Argument sub-expressions count: in `vm.expectRevert(...); swap(..., _expectedOut(x) + 1)` the expectation
binds to the call inside `_expectedOut`. Hoist every external call into a local before the cheatcode;
split a helper into its setup and its single guarded call; never use `vm.prank`, always a
`vm.startPrank`/`vm.stopPrank` pair. (`vm.expectEmit`, `vm.expectCall` and `vm.mockCall` do not bind this
way.)

## Test and script code
- **Call through interface types**: hold a contract as an `address` and cast at the call site,
  `IERC20(token).balanceOf(user)`. A concrete type only for construction, deployment and a mock's own
  setup (`MockERC20(token).mint()`).
- **Keep the interface call at the call site.** No helper that wraps a single call to save boilerplate.
  A named function for a composed operation that is itself under test is fine.
- Debug output with `console.log` and the `Fmt` library, not `emit`.
- **Scratch tests**: `FOUNDRY_TEST=tmp/<name> FOUNDRY_OUT=tmp/<name>-build/out
  FOUNDRY_CACHE_PATH=tmp/<name>-build/cache yarn test --match-contract X`. They can extend the real
  fixtures and fork. A harness that writes regression output still writes into `results/`: check
  `git status -- results/` afterwards.
