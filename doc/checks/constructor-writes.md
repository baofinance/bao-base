# constructor-writes

Each contract in `src/` that upgrades-core lists as upgradeable writes in its constructor only what the constructor
rule allows. A constructor writes in one of three shapes:

- A beacon, whose runtime holds Solady's implementation slot, writes its implementation slot, once.
- A contract that inherits OpenZeppelin's `Initializable` writes once, to the `Initializable` slot: its
  `_disableInitializers()`.
- Any other contract writes nothing.

The writes are the SSTOREs of the constructor's code: the creation code before the runtime code. Whether a contract
inherits `Initializable` is read from the build, not from the bytecode: a contract that forgets
`_disableInitializers()` writes nothing, as a contract with no initializer does, and only its inheritance tells the two
apart.

A contract whose constructor cannot be read is a problem: one whose creation or runtime code forge does not give, and
one whose runtime code is not inside its creation code.

## Why

A proxy never runs its implementation's constructor, so storage written there is absent from the proxy's state. An
implementation whose initializers are not disabled can be initialized by anyone who calls it directly.

## What a failure costs

The proxy runs without state its implementation assumes, or the implementation is left open to be initialized.

## The fix

Set state in an initializer, which the proxy's deploy calls. In a contract that inherits `Initializable`, call
`_disableInitializers()` in the constructor. A value that is the same in every proxy is an immutable, which the
constructor sets without writing storage.

## The line named

The contract's constructor, or its declaration where it declares no constructor.

## Exempting a line

Write a directive on the line above the constructor, with the reason the write is right:

```solidity
// bao-validate-disable-next-line constructor-writes <reason>
```

[validate-directives.md](validate-directives.md) gives the directive's forms.
