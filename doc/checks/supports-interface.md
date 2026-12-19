# supports-interface

Each contract answers ERC-165 truly for each interface a caller asks for by its id, and each caller asks in a way that
can be answered.

An interface is asked for where `type(I).interfaceId` appears in the build outside a function named
`supportsInterface`. The checks:

1. A caller in `src/` asks for no interface that inherits a function.
2. A caller in `src/` or `script/` asks through no `ERC165Checker`, OpenZeppelin's.
3. A concrete contract in `src/` answers true for each interface asked for that it inherits.
4. It answers false for each interface asked for that it does not inherit.

3 and 4 are read by running each contract's code in a forge test the check writes, so the answer is what the code
returns, through every `super` its linearization reaches.

## Why

A caller, such as harbor's configurator, asks a contract for an interface by its id, then calls it through that
interface. The compiler derives the id from the functions the interface declares itself, its inherited functions left
out (Solidity's documentation, "Type Information"). `ERC165Checker` answers false for a call that fails, so a contract
that cannot be asked looks like one that answers no.

## What a failure costs

The caller refuses a contract it could read, or calls one through functions it lacks.

## The fix

- In each contract that inherits `I`, and in no other, answer `interfaceId == type(I).interfaceId` in
  `supportsInterface`.
- Declare in `I` every function a caller calls through it, and let `I` inherit nothing.
- Ask with a call to `supportsInterface` itself: `IERC165(target).supportsInterface(type(I).interfaceId)`.

## The line named

- A caller: the line that asks, its `type(I).interfaceId` or its use of `ERC165Checker`.
- A contract's answer: the contract's declaration.

## Exempting a line

Write a directive on the line above the line named, with the reason the answer, or the question, is right:

```solidity
// bao-validate-disable-next-line supports-interface <reason>
```

[validate-directives.md](validate-directives.md) gives the directive's forms.
