# validate-directives

Each `bao-validate` directive can be read, and exempts a problem of each check it names.

## The directive

A directive is a `//` comment in a Solidity file under `src/`, `script/` or `test/`. It exempts one line from the checks
it names:

```solidity
// bao-validate-disable-next-line <check>[,<check>...] <reason>
// bao-validate-disable-line <check>[,<check>...] <reason>
```

- `disable-next-line` exempts the line after the comment. `disable-line` exempts the comment's own line.
- Each check is named by its id, the name of the file that explains it here. Several are separated by commas, with no
  space.
- The reason is required. It is the one record of why the line is right as it stands.
- The line to exempt is the one the problem names: `<file>:<line>:` at the start of the problem.

It follows slither's `// slither-disable-next-line <detector>` and solhint's `// solhint-disable-next-line <rule>`.
A `///` comment is NatSpec, and is not read as a directive. Nor is a directive's text inside a string or a `/* */`
comment.

These checks take a directive: `pinned-pragma`, `root-storage`, `constructor-writes`, `naming`, `bare-imports`,
`relative-imports`, `import-direction`, `test-setenv`, `broadcast-scope`, `reinitializer-access`, `role-bits` and
`supports-interface`.

These take none: `upgrades-core`, `storage-successor` and `upgrade-references`. Their remedy is the code, or the
annotation that documents its change, and a wrong exemption leaves users' state under a proxy unchecked. Nor does this
check.

## Why this check

A directive that is not read exempts nothing, and the problem it was written for returns with no word of why. A
directive that exempts no problem would hide the next problem written on its line.

## The problems

Each is named at the directive's line:
- a comment that begins as a directive and is not one, such as `bao-validate-disable-next`;
- a directive that names no check, or has no reason;
- a directive that names an id that is not a check, or a check that takes no directive;
- a directive that exempts no problem of a check it names, where that check ran.

A directive for a check that did not run is not judged: a check run alone, by its own command, judges only its own
directives.

## The fix

Correct the directive's form, or delete it.
