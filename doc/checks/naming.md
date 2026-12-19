# naming

Each file in `src/` is named after the first contract or library it declares: `src/Minter_v4.sol` declares
`Minter_v4` first. A file that declares only interfaces is not checked.

## Why

A contract is found by its file's name: by a reader, and by a command that takes a path, such as
`forge inspect src/X.sol:X`.

## What a failure costs

A contract is looked for in the wrong file.

## The fix

Rename the file after the contract, or the contract after the file.

## The line named

The first contract's or library's declaration.

## Exempting a line

Write a directive on the line above the declaration, with the reason the name is right, such as a file that keeps the
name a deployed contract was verified under:

```solidity
// bao-validate-disable-next-line naming <reason>
```

[validate-directives.md](validate-directives.md) gives the directive's forms.
