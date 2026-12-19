# relative-imports

No import in `src/`, `script/` or `test/` is relative, as `import {Minter} from "../Minter.sol";` is.

## Why

Each import names its file one way, through the remapped prefix, so a search for a file's imports finds them all.

## What a failure costs

An import a search misses is missed when its file moves or is renamed.

## The fix

Import through the remapped prefix of the repository the file is in: `@bao/`, `@bao-script/`, `@bao-test/`;
`@harbor/`, `@harbor-script/`, `@harbor-test/`.

## The line named

The import.

## Exempting a line

Write a directive on the line above the import, with the reason the relative path is right:

```solidity
// bao-validate-disable-next-line relative-imports <reason>
```

[validate-directives.md](validate-directives.md) gives the directive's forms.
