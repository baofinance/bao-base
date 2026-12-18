---
paths:
  - "**/*.sol"
---

# Solidity contracts and deploy scripts

- **Import through the remapped prefix, never a bare path.** Never `"src/..."`, `"script/..."` or
  `"test/..."` in any Solidity file. Use the prefix of the repo the file lives in: `@harbor/`,
  `@harbor-script/`, `@harbor-test/`; `@bao/`, `@bao-script/`, `@bao-test/`. A bare path creates a
  duplicate type identity when another repo compiles the file, which breaks compilation.
- **Imports run one way: `test/` imports `script/` and `src/`, and `script/` imports `src/`.** `script/` is
  to `test/` what `src/` is. It holds the deploy code and the code that checks a deploy, and the tests in
  `test/` import both and test them. Nothing in `src/` or `script/` imports from a `test/` folder, its own
  repo's or another's. A check in `script/verify/`, which forge runs as a test, takes forge-std's `Test` as
  its base, never a base from a `test/` folder (`BaoTest`, `BaoForkTest`).
- **Declare errors and events on the interface**, their one home, shared by the implementation, any
  library that reverts with or emits them, and tests. A library that imports only the interface writes
  `IFoo.X`.
- **Avoid diamond inheritance when adding a function to an interface.** Put the function on one path
  only: a new versioned interface (`IMultipleRewardDistributor_v3`) or the implementation.
- **A remapping added or removed changes every contract's bytecode**: the compiler hashes the remapping
  list into the metadata that ends the bytecode. Say so before changing remappings in a repo with deployed
  contracts.
- **slither's `unused-return` fires on a tuple** returned straight from a call or partly discarded
  (`(, x) = f()`). Assign to the function's named returns, or use the component, rather than disabling the
  detector.

## Versions

- **A contract no state file records as deployed is edited in place**: no `_v2`, no migration. From its
  first deploy, a change to it is a new version.
- **Version what is deployed; do not version what is inlined.** A contract or an external library has an
  address and is versioned: `*_v1`. An internal library is inlined, has no deployed identity, and is named
  `*Lib` with no version. If a library's visibility changes, its name changes with it.
- **Names are unique across every repo that compiles them**: artifacts, `--match-contract` and the size,
  gas and coverage tables key on the bare name. Prefix by domain: `MinterValuationLib`,
  `VaultValuationLib`.

## UUPS contracts and ownership

- Each UUPS contract composes `Initializable`, `UUPSUpgradeable` and an ownership mixin directly. No
  "Upgradeable" base that bundles them: initialization needs differ, and OpenZeppelin's suffix means
  something else.
- Use `HarborOwnable`/`HarborOwnableRoles`, never `BaoOwnable`/`BaoOwnableRoles`. They take an explicit
  `(deployerOwner, pendingOwner)` and deploy with `_deployProxyAndRecord`.
  A contract on `BaoOwnable` switches at its next version.
  - **HarborOwnable**: `_initializeOwner(deployerOwner, pendingOwner)`.
  - **HarborFixedOwnable**: the owner (the Harbor multisig) is an immutable constructor argument. For a
    light contract with a fixed owner, such as `HarborPauser_v1`, which is installed by upgrading a proxy
    that exists.
- **`_deployProxyAndRecord` deploys no proxy without an initialization call**, and only an implementation
  whose initializer is guarded by OpenZeppelin's `initializer` modifier or by an ownership mixin's
  `_initializeOwner`: those are the two guards it can read. A contract that needs a proxy of its own has
  such an initializer.
- **Each contract behind a proxy declares `typeAndVersion()`** (`ITypeAndVersion`), and a caller reads its
  version from it. The answer is agreed in the interface's file, the agreement the caller reads: a constant
  at file level whose value is the contract's own name (`string constant MINTER_V4_TYPE_AND_VERSION =
  "Minter_v4";`), which the caller imports with the interface, never the implementation. The contract
  produces the answer itself, `return type(Minter_v4).name;`: a copy into the next version that keeps the
  old name does not compile. A new version adds no ERC-165 id of its own, except where an ERC requires one
  (ERC-7575). `yarn validate` checks the function's body, and that an interface the contract inherits
  declares its name so in its file.

## Wire related contracts by predicted address

The rule is for a dependency: an address the contract calls. A contract left half-configured breaks when
it calls an address that was never set.

- **A related contract the contract calls**, at a predictable proxy address, is an immutable constructor
  argument, its predicted CREATE3 address, never a setter (`minter.updatePriceOracle`). It can still be
  upgraded through its own proxy. Storage only for an address that must change independently of
  upgrades.
- **An address the contract only accepts as a caller** is access control, not a dependency: it takes a
  role, which the owner grants (`HarborOwnableRoles`).

**Beacon proxies:** immutables live in the implementation, shared by every proxy behind the beacon. A
per-proxy value (each `HarborYieldEntry_v1`'s `vault`) lives in per-proxy storage.

## Contract size

- **Size never shapes a fix.** Design for correctness and clarity alone. When a correct change takes a
  contract over 24 KB, say so and propose the size step separately.
- **An external library reduces size**: its code leaves the caller's bytecode and is reached by
  `DELEGATECALL`. Do not extract code that would make more than one external call in one transaction
  (a loop body, a call from several places in one flow). An external library cannot read the caller's
  immutables: each becomes a parameter.
- **An internal library only shares code** between contracts and external libraries. It is copied into
  each consumer and reduces nothing. One with a single consumer is folded in, or made external.

## ERC-7201 storage

The namespace names the STRUCT and carries no version: `<project>.storage.<Struct>`
(`bao.storage.Minter`, read by `Minter_v3` and always will be). Versioning it orphans every value in the
old slot.

- A struct whose layout changes gains fields at the end, under the same name. Storage that cannot be
  appended takes a new namespace under its own name.
- `@custom:storage-location erc7201:<ns>` goes on the struct; on the slot constant it attaches to nothing.
- Verify with `yarn validate`, which re-derives every hardcoded slot from its annotation.
- A library shares the struct by naming it where it is: `Minter_v4.MinterStorage storage $`, the
  contract passing the pointer. Moving the struct out of the contract, or wrapping it, fails
  OpenZeppelin's upgrade check ("Deleted namespace", "Deleted `<field>`"). The contract's next version takes
  a new version of the library.

## Deploy scripts: three layers per contract

1. `deployABC(state, key, ...config...)`, the orchestrator, never `virtual`: predicts every address with
   `_predictAddress`, calls `deployABCImplementation`, then `_deployProxyAndRecord`. Tests call it.
2. `deployABCImplementation(state, key, ...resolved addresses...)`, `virtual`: takes only resolved
   addresses and deploys `new ABC(...)`. Tests override it to inject a mock.
3. `deployABCEntryImplementation()`, `virtual`: deploys a sub-contract implementation (an entry behind a
   beacon). Tests override it too.

A dependency baked in as an immutable gets its own `deployABCEntry(state, key)` at a predictable address;
`deployABC` predicts it with `_predictAddress(_key(key, "entrySubkey"))`, independent of order. Salt
strings only through FactoryDeployer's `_saltString()`, `_predictAddress()` and `_key()`.

## Deployment config mixins

Each config dimension is a mixin of `virtual` defaults (`ConfigPriceVolatility_130_stable`,
`ConfigCollateral_fxUSD_mainnet`). A market's config (`ConfigMarket_ETH_fxUSD_mainnet`) inherits the
mixins and overrides only what differs. A value lives in the mixin that owns its domain (fee ratios beside
`minterConfig()`, oracle addresses beside `wrappedCollateralToken()`), never in a mixin of its own.
