# bare-imports

No import in `src/`, `script/` or `test/` names a path under `src/`, `test/` or `script/` bare, as
`import {Minter} from "src/Minter.sol";` does.

## Why

A bare path is read from the root of the repository that compiles the file. When another repository compiles it, as
harbor-yield compiles harbor, the same file is reached by two names, and a type gets a second identity.

## What a failure costs

The other repository's build fails.

## The fix

Import through the remapped prefix of the repository the file is in: `@bao/`, `@bao-script/`, `@bao-test/`;
`@harbor/`, `@harbor-script/`, `@harbor-test/`.

## The line named

The import.

## Exempting a line

Write a directive on the line above the import, with the reason the bare path is right:

```solidity
// bao-validate-disable-next-line bare-imports <reason>
```

[validate-directives.md](validate-directives.md) gives the directive's forms.
