# reinitializer-access

Every function in `src/` that carries OpenZeppelin's `reinitializer(n)` modifier also carries an access check: a
modifier whose name starts with `only`, such as `onlyOwner` or `onlyRoles(...)`. Three of OpenZeppelin's modifiers start
with `only` and do not check the caller, so they are no access check: `onlyDelegated`, `onlyInitializing` and
`onlyProxy`.

The modifier is read in the function's header. A check made in the body, such as `_checkOwner()`, is not read: the rule
asks for the modifier, which a reader of the header sees.

## Why

A deploy initializes a proxy in the transaction that creates it, so nobody else runs its initializer. A reinitializer
runs once more, later: at an upgrade, or when the owner completes a setup. Unless the upgrade calls it in the same
transaction, it is open from the moment it is installed, and it runs once, for whoever calls it first.

## What a failure costs

Anyone can run the reinitializer before the owner does, and set what it initializes.

## The fix

Add the access check to the function's header: `onlyOwner`, or the role that may run it.

## The line named

The function's declaration.

## Exempting a line

Write a directive on the line above the function, with the reason no one else can run it first, such as an upgrade
that calls it in its own transaction:

```solidity
// bao-validate-disable-next-line reinitializer-access <reason>
```

[validate-directives.md](validate-directives.md) gives the directive's forms.
