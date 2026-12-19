# import-direction

Imports run one way: `test/` imports `script/` and `src/`, and `script/` imports `src/`. Nothing in `src/` or
`script/` imports from a `test/` folder, its own repository's or another's.

Each import is resolved as the compiler resolves it: a relative path from the importing file's folder, otherwise by
the longest remapping it starts with (`forge remappings`), otherwise from the repository's root. An import whose path
has a folder named `test` is a problem.

## Why

`script/` holds the deploy code and the code that checks a deploy, and is to `test/` what `src/` is: the tests import
both and test them.

## What a failure costs

Deploy code that imports from a `test/` folder depends on code that tests are free to change. It also compiles test
code into every repository that builds it.

## The fix

Move what the import needs out of `test/`, into `script/` or `src/`. A check in `script/verify/`, which forge runs as a
test, takes forge-std's `Test` as its base, not a base from a `test/` folder.

## The line named

The import, with the path it resolves to.

## Exempting a line

Write a directive on the line above the import, with the reason the import is right:

```solidity
// bao-validate-disable-next-line import-direction <reason>
```

[validate-directives.md](validate-directives.md) gives the directive's forms.
