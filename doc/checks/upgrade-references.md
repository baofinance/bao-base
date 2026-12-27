# upgrade-references

The latest version of each versioned family in `src/`, the highest `<Family>_v<N>` with N of 2 or more, names its
predecessor. It names it by `@custom:oz-upgrades-from <path>:<Family>_v<M>`, which OpenZeppelin's upgrades-core
follows, or by `@custom:bao-upgrades-from`, which storage-successor verifies. A contract carries at most one, and it
names a version of its own family.

An older version need not name one: its upgrade has been made. It may keep its annotation, which is then checked as
the latest's is. A contract in `script/` whose name ends in `_v<N>` is not a version of a deployed family, and is not
checked.

An initializer, a contract named `<Name>Initializer_v<N>`, brings a proxy to `<Name>_v<N>`. It names the predecessor
that contract names, or none where that contract names none, and that contract is in the build.

## Why

OpenZeppelin validates a contract that names no predecessor on its own, and never compares its storage layout with the
version before it.

## What a failure costs

A reordered or inserted field ships unverified, and the upgrade misreads what its predecessor stored. An initializer
that names another version than its contract does is checked against a layout the proxy does not have.

## The fix

Name the predecessor in the latest version's documentation: the version deployed, which the upgrade replaces. To park
an older version, delete the annotation that names it.

In an initializer, name what its contract names, by `@custom:bao-upgrades-from`: an initializer declares only the storage
it writes, and OpenZeppelin reports the rest of the predecessor's as deleted. Park an initializer with its contract.

## The line named

The contract's declaration.

## Exempting a line

No `bao-validate` directive exempts a problem of this check: the remedy is the annotation.
