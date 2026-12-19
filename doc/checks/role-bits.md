# role-bits

No two roles in a concrete contract in `src/` share a bit, and each role keeps its bit in later versions.

A role is one bit of the `uint256` of roles an account holds, as in Solady's `OwnableRoles` and bao-base's
`BaoRoles_v2`, which name the bits `_ROLE_0` to `_ROLE_255`. A contract names each role it checks with a `*_ROLE`
constant or immutable. The check resolves each role's value: a constant's expression, an immutable's assignment in its
constructor, and an argument a derived contract gives a base's constructor.

Each of these is a problem:
- a role that is not one bit, or one role on two bits;
- two roles on one bit;
- a role held in storage, or one whose value the check cannot resolve;
- a `_ROLE_<n>` used without a role name;
- a role on another bit than in an earlier version, or a bit an earlier version gives another role;
- a predecessor that is not one concrete contract in `src/`, or predecessors that return to a contract.

The rule in full is in the docstring of `tool/src/bao_base/role_bits.py`.

## Why

Two roles on one bit are one role: granting either grants both. A proxy keeps each account's bits through an upgrade,
so a bit keeps its role in every later version, a role since removed included.

## What a failure costs

Granting one role grants another, or an upgrade gives the holders of a bit another role.

## The fix

Give each `*_ROLE` a bit of its own, as a constant or an immutable, and keep it in every later version. A bit that an
earlier version gave a role stays unused once the role is removed.

## The line named

- A problem of the contract's roles together, such as two roles on one bit, or a role moved in a later version: the
  contract's declaration. Each role follows on a line of its own, with its bit and where it is declared.
- A role held in storage, or one the check cannot resolve: the role's declaration.
- A bit used without a role name: where it is used.

## Exempting a line

Write a directive on the line above the line named, with the reason the roles are right:

```solidity
// bao-validate-disable-next-line role-bits <reason>
```

[validate-directives.md](validate-directives.md) gives the directive's forms.
