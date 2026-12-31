# supports-interface

Each contract answers ERC-165 true for each interface it inherits and false for every other, and each caller asks in a
way that can be answered.

A contract implements the interfaces it inherits: each interface the compiler lists among its bases
(`linearizedBaseContracts`), its own and those its bases bring, a dependency's included. An interface's id is the XOR of
the selectors of the functions it declares itself. The checks:

1. A caller in `src/` asks, by `type(I).interfaceId` outside a `supportsInterface`, for no interface that inherits a
   function.
2. A caller in `src/` or `script/` asks through no `ERC165Checker`, OpenZeppelin's.
3. A concrete contract in `src/` answers true for the id of each interface it inherits. One that inherits an interface
   and has no `supportsInterface` is named.
4. It answers false for the id of each other interface of the build, and for `0xffffffff`, as EIP-165 requires.

An id of `0x00000000`, that of an interface that declares no function, names nothing to call: it is checked neither way.
An id the contract inherits is checked true alone, though an interface it does not inherit has the same id.

3 and 4 are read by running each contract's code in a forge test the check writes, so the answer is what the code
returns, through every `super` its linearization reaches.

## Why

OpenZeppelin's `IERC165` says `supportsInterface` "Returns true if this contract implements the interface defined by
`interfaceId`". A caller, such as harbor's configurator, asks a contract for an interface by its id, then calls it
through that interface. The compiler derives the id from the functions the interface declares itself, its inherited
functions left out (Solidity's documentation, "Type Information"). `ERC165Checker` answers false for a call that fails,
so a contract that cannot be asked looks like one that answers no.

## What a failure costs

A caller refuses a contract it could read, or calls one through functions it lacks.

## The fix

- Answer `interfaceId == type(I).interfaceId` in the concrete contract's `supportsInterface`. A new contract lists
  there the id of each interface it inherits, `IERC165`'s included, and calls no `super`.
- Where many similar contracts share a base that brings every interface they inherit, the base holds that list, once
  for them all. One of them that inherits a further interface lists its whole set itself. No other base gains a
  `supportsInterface` or a new id.
- Answer no id the contract does not inherit.
- Declare in `I` every function a caller calls through it, and let `I` inherit nothing.
- Ask with a call to `supportsInterface` itself: `IERC165(target).supportsInterface(type(I).interfaceId)`.

## The line named

- A caller: the line that asks, its `type(I).interfaceId` or its use of `ERC165Checker`.
- A contract's answer: the contract's declaration.

## Exempting a line

Write a directive on the line above the line named, with the reason the answer, or the question, is right. A deployed
version, whose code a change would make a new version, is exempted so:

```solidity
// bao-validate-disable-next-line supports-interface deployed; a change is a new version
```

[validate-directives.md](validate-directives.md) gives the directive's forms.
