# upgrade-references

The latest version of each versioned family in `src/`, the highest `<Family>_v<N>` with N of 2 or more, names its
predecessor. It names it by `@custom:oz-upgrades-from <path>:<Family>_v<M>`, which OpenZeppelin's upgrades-core
follows, or by `@custom:bao-upgrades-from`, which storage-successor verifies. A contract carries at most one, and it
names a version of its own family.

An older version need not name one: its upgrade has been made. It may keep its annotation, which is then checked as
the latest's is. A contract in `script/` whose name ends in `_v<N>` is not a version of a deployed family, and is not
checked.

## Why

OpenZeppelin validates a contract that names no predecessor on its own, and never compares its storage layout with the
version before it.

## What a failure costs

A reordered or inserted field ships unverified, and the upgrade misreads what its predecessor stored.

## The fix

Name the predecessor in the latest version's documentation: the version deployed, which the upgrade replaces. To park
an older version, delete the annotation that names it.

## The line named

The contract's declaration.

## Exempting a line

No `bao-validate` directive exempts a problem of this check: the remedy is the annotation.
