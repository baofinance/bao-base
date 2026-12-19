# upgrades-core

OpenZeppelin's upgrades-core validates each upgradeable contract of validate's build, `lib/` and `test/` excluded. It
checks that a contract is safe behind a proxy, and that its storage layout is compatible with the predecessor its
`@custom:oz-upgrades-from` names.

## Why

A proxy keeps its storage, and runs whatever implementation it is given. OpenZeppelin's rules for an upgradeable
contract are those of its
[Writing Upgradeable Contracts](https://docs.openzeppelin.com/upgrades-plugins/writing-upgradeable).

## What a failure costs

An unsafe implementation, or one whose storage moves, goes behind a proxy that holds users' state.

## The problem

One problem: upgrades-core's exit status, and where its report is kept, `out/_validate/oz-validate.txt`. The report
was shown as it came, above validate's report. It names each contract and each finding.

## The fix

Fix the code the report names. Where OpenZeppelin's rule does not apply, its own annotation says so on the line:
`@custom:oz-upgrades-unsafe-allow <kind>`.

## Exempting a line

No `bao-validate` directive exempts a problem of this check: OpenZeppelin's own annotations do.
