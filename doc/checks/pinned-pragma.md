# pinned-pragma

Each deployable contract and library in `src/` pins one compiler version: `pragma solidity 0.8.30;`, not `^0.8.30` or
a range.

A deployable declaration is a contract that is not abstract, or a library with a public or external function. An
interface, an abstract contract and a library of internal functions are never deployed on their own, and may keep a
range.

## Why

What a build produces depends on the compilers installed. A pragma that allows more than one version leaves the choice
of compiler to the machine that builds.

## What a failure costs

The bytecode deployed can differ from the bytecode tested, and from the bytecode a verifier rebuilds.

## The fix

Pin one exact version, the one the repository builds with: `pragma solidity 0.8.30;`.

## The line named

The line of each deployable declaration the pragma covers. A file that does not parse is named at the line the parser
names.

## Exempting a line

Write a directive on the line above the declaration, with the reason the range is right:

```solidity
// bao-validate-disable-next-line pinned-pragma <reason>
```

[validate-directives.md](validate-directives.md) gives the directive's forms.
