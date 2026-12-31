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
  only: a new versioned interface (`IMultipleRewardDistributor_v3`) or the implementation. A configuration
  interface is the one exception (below).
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
  such an initializer, or is reached through a one-off contract that has it, whose `initialize` writes the
  proxy's storage and upgrades the proxy to the contract in the same call. The run then records both.
- **That one-off contract is named `<Name>Initializer_v<N>`, for the `<Name>_v<N>` it brings a proxy to**
  (`StabilityPoolInitializer_v4`). It takes a proxy from any version before, or from none: `initialize` for a
  new proxy, `migrate` for one on an earlier version, both through one function that writes the proxy's own
  values and upgrades it. It names the predecessor its contract names. The two hold the same storage:
  - It writes through its contract's own struct, `StabilityPool_v4.StabilityPoolStorage storage $`, never a
    copy. `yarn validate` checks this, and the predecessor.
  - The slot constant is declared once, at file level in the contract's file, and the initializer imports it.
  - A test gives a new proxy and an upgraded one the same values, and compares their storage slot by slot.
- **A caller that reads a contract asks for the interface it reads it through, then calls it through
  that interface.** It asks with a direct `IERC165(target).supportsInterface(type(I).interfaceId)`, never
  through OpenZeppelin's `ERC165Checker`, which answers false for a call that fails. `I` declares every
  function the caller calls, and inherits nothing: `type(I).interfaceId` covers only the functions `I`
  declares itself (`IMinterConfiguration`). Where an older interface of the contract declares one of them
  too, the implementation names both in its `override` list (`override(IMinter_v4, IMinterConfiguration)`).
  A function whose return type or meaning changes takes a new name.
- **A contract answers ERC-165 true for each interface it inherits, and false for every other.**
  OpenZeppelin's `IERC165`: `supportsInterface` "Returns true if this contract implements the interface
  defined by `interfaceId`". **A new concrete contract lists the id of each interface it inherits,
  `IERC165`'s included, in its one `supportsInterface`, and calls no `super`:** the compiler then emits none
  of its bases' answers, and no order of bases can hide one. Solady's `ERC721` lists its set so. **Where many
  similar contracts share a base that brings every interface they inherit, the base holds that list, once for
  them all** (harbor-price-aggregators' `HarborAggregator_v3`). One of them that inherits a further interface
  lists its whole set itself. Any other base's `supportsInterface` is kept as it is, for the deployed versions
  that answer through it, and no other base gains one or a new id. An interface that declares no function has
  the id 0, which names nothing: it is not checked. `yarn validate`'s `supports-interface` checks that each
  interface asked for inherits nothing, that no caller in `src/` or `script/` uses `ERC165Checker`, and that
  each contract answers true for each interface it inherits, and false for the build's others and for
  `0xffffffff`: a list that misses an id, or one a base gains later, is named.

## Wire related contracts by predicted address

The rule is for a dependency: an address the contract calls. A contract left half-configured breaks when
it calls an address that was never set.

- **A related contract the contract calls**, at a predictable proxy address, is an argument of `initialize`:
  its predicted CREATE3 address, checked and written once into the contract's ERC-7201 struct, never a setter
  (`minter.updatePriceOracle`). One implementation then serves every proxy of the type, and the related
  contract can still be upgraded through its own proxy. A setter only for an address that must change
  independently of upgrades.
- **An immutable holds only a value that is the same in every proxy of the type.** A proxy's own values, its
  name and limits included, are storage: `StabilityPool_v4`'s `PoolValues`, each `HarborYieldEntry_v1`'s
  `vault`. A contract deployed with such values as immutables moves them to storage in its next version,
  through an initializer contract that takes them as arguments (`StabilityPoolInitializer_v4`).
- **An address the contract only accepts as a caller** is access control, not a dependency: it takes a
  role, which the owner grants (`HarborOwnableRoles`).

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
   `_predictAddress`, calls `deployABCImplementation`, then `_deployProxyAndRecord` with the proxy's own values
   in its `initialize` call. Tests call it.
2. `deployABCImplementation(state, key, ...resolved addresses...)`, `virtual`: takes only the resolved
   addresses its constructor takes, each the same in every proxy of the type, and none where it takes none. It
   finds or creates `ABC` at the address of its creation code (below). Tests override it to inject a mock.
3. `deployABCEntryImplementation()`, `virtual`: finds or creates a sub-contract implementation (an entry
   behind a beacon) the same way. Tests override it too.

An implementation sits at the address of its creation code: one contract with one set of constructor
arguments is one implementation, however many proxies run it and however many runs deploy it. The function
takes `address impl = _implementationAddress(abi.encodePacked(type(ABC).creationCode, abi.encode(...)))`. If
`impl` holds code, it reuses it. Otherwise it creates it with `new ABC{salt: IMPLEMENTATION_SALT}(...)` and
checks the result with `_requireCreatedAt(impl, created)`. The check for code comes first: a creation at an
occupied address reverts. `_recordImplementation` records an implementation once, for the fields the keys of
the proxies running it share, with `*` in each field where they differ (`*::fxUSD::minter`).

A dependency given to `initialize` gets its own `deployABCEntry(state, key)` at a predictable address;
`deployABC` predicts it with `_predictAddress(_key(key, "entrySubkey"))`, independent of order. Salt
strings only through FactoryDeployer's `_saltString()`, `_predictAddress()` and `_key()`.

## Deployment config mixins

Each config dimension is a mixin of `virtual` defaults (`ConfigPriceVolatility_130_stable`,
`ConfigCollateral_fxUSD_mainnet`). A market's config (`ConfigMarket_ETH_fxUSD_mainnet`) inherits the
mixins and overrides only what differs. A value lives in the mixin that owns its domain (fee ratios beside
`minterConfig()`, oracle addresses beside `wrappedCollateralToken()`), never in a mixin of its own.
