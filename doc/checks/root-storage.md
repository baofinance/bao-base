# root-storage

Each contract in `src/` that upgrades-core lists as upgradeable keeps its storage in ERC-7201 namespaces: it declares no
root variable. A root variable is a state variable solc places in sequential slots, from slot 0.

## Why

A proxy keeps its storage through every upgrade. A root variable takes a slot that every later version must keep, and
a base that adds one moves every slot after it. A namespaced struct has a slot of its own, derived from its name.

## What a failure costs

An upgrade overwrites, or misreads, what a root variable stored.

## The fix

Move the variable into the contract's namespaced struct, `@custom:storage-location erc7201:<project>.storage.<Struct>`.
A value that is the same in every proxy is a constant or an immutable, which takes no slot.

## The line named

The variable's declaration.

## Exempting a line

Write a directive on the line above the declaration, with the reason the variable is right at the root:

```solidity
// bao-validate-disable-next-line root-storage <reason>
```

[validate-directives.md](validate-directives.md) gives the directive's forms.
