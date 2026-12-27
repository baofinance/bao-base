# storage-successor

Four checks of the storage a contract keeps in ERC-7201 namespaces.

1. Each `@custom:bao-upgrades-from <path>:<Contract>` link is a documented byte-compatible successor. The successor's
   namespaced structs are laid out by solc and compared with its predecessor's, byte by byte.
2. Each hardcoded namespace slot is its namespace's ERC-7201 slot: a getter that sets a namespace's `.slot` from a
   constant sets the slot ERC-7201 gives the namespace's name.
3. Each `@custom:bao-*` tag is one storage-successor reads, written as it reads it.
4. Each initializer writes storage through its contract's own structs. An initializer is a contract named
   `<Name>Initializer_v<N>`: it brings a proxy to `<Name>_v<N>`, and writes the storage that contract reads. Each struct
   it points at storage is one that contract declares, inherits or points at storage too. A copy is not, even where its
   fields are the same.

The tags, each alone to the end of its line:

| Tag | On | Documents |
|---|---|---|
| `@custom:bao-upgrades-from <path>:<Contract>` | a contract | its predecessor |
| `@custom:bao-retyped-from <field> <oldIntegerType>` | a struct | an unsigned integer field widened in place |
| `@custom:bao-added <field>` | a struct | a field added in bytes the predecessor never wrote |
| `@custom:bao-renamed-from <newField> <oldField>` | a struct | a field renamed where it stands |
| `@custom:bao-rekeyed-from <field> <uintN>` | a struct | a mapping key widened from one unsigned integer to another |

The rule in full is in the docstring of `tool/src/bao_base/storage_successor.py`.

## Why

OpenZeppelin cannot verify a field widened in place inside a namespaced struct. solc does not expose a struct member's
NatSpec, so `@custom:oz-retyped-from` cannot reach it (ethereum/solidity#12295, OpenZeppelin/openzeppelin-upgrades#802).
A contract that changes its namespaced storage carries `@custom:bao-upgrades-from`, which OpenZeppelin ignores, and
storage-successor compares the storage instead.

A link compares an initializer with the predecessor, and its contract with the predecessor, and never the two with each
other. Two new fields of one type in each other's places pass both.

## What a failure costs

- A link that fails: the upgrade moves or misreads bytes its predecessor wrote, under a proxy that holds users' state.
- A wrong slot: the getter reads and writes storage outside its namespace.
- A tag not read: solc accepts any `@custom:` tag, and storage-successor passes over one it does not read. The change
  it documents goes unchecked, or is reported as undocumented with the tag in plain sight.
- An initializer with a struct of its own: the contract reads one value where the initializer wrote another.

## The fix

- A link: document each change with its tag, or undo it. A change that moves a byte the predecessor wrote is not
  allowed in place: it takes a new namespace.
- A slot: set the constant to what `cast index-erc7201 <namespace>` gives.
- A tag: write it as the table gives it, on the kind of declaration it is read on, once for each field.
- An initializer: import the contract and name its struct, `<Name>_v<N>.<Struct> storage $`. One with no contract of its
  name and version takes the name of the contract it brings a proxy to.

## The line named

- A link: the successor's declaration. Each difference follows on a line of its own.
- A slot: the getter's declaration.
- A tag: the declaration that carries it.
- An initializer: its own declaration, once for each struct.

## Exempting a line

No `bao-validate` directive exempts a problem of this check: the remedy is the code, or the tag that documents its
change.
