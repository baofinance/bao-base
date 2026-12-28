> **Status.** Filed as https://github.com/protofire/solhint/issues/830 on 2026-12-28, and open. Found on solhint 5.2.0,
> the version harbor and bao-base run, and the same on 6.2.5, the newest. In harbor each `*Initializer_v*` contract
> imports its contract's storage slot constant and uses it only in assembly:
> `// solhint-disable-next-line no-unused-import` stands above each of those imports, and can go once a solhint with
> the fix is installed. The text below is the body as filed.

Title: `no-unused-import` reports, and `--fix` removes, a constant used only in inline assembly

### Describe the bug

`no-unused-import` reports an imported file-level constant as unused when its only use is in an `assembly` block. With
`--fix` the import is removed, and the file no longer compiles.

An ERC-7201 storage getter is the usual place for it: the slot constant is declared at file level in one contract's
file, and another contract that reads the same storage imports it.

### To reproduce

```bash
mkdir -p repro && cd repro
echo '{"private": true}' > package.json
npm install --silent --no-audit --no-fund solhint@6.2.5

cat > .solhint.json <<'EOF'
{"rules": {"no-unused-import": "warn"}}
EOF

cat > Slot.sol <<'EOF'
// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

bytes32 constant SLOT = 0x1111111111111111111111111111111111111111111111111111111111111100;
EOF

cat > Reader.sol <<'EOF'
// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import {SLOT} from "./Slot.sol";

contract Reader {
    struct Data { uint256 value; }

    function _data() internal pure returns (Data storage $) {
        assembly {
            $.slot := SLOT
        }
    }
}
EOF

npx solhint --disc Reader.sol
```

Output:

```text
Reader.sol
  4:9  warning  imported name SLOT is not used  no-unused-import

✖ 1 problem (0 errors, 1 warning)
```

After `npx solhint --disc --noPrompt --fix Reader.sol`, line 4 is gone, and solc 0.8.30 gives:

```text
Error: Identifier "SLOT" not found.
```

### Expected behavior

No warning, and nothing removed: `SLOT` is used.

### Cause

`@solidity-parser/parser` gives a bare name on the right of an assembly assignment as an `AssemblyCall` with no
arguments, its name a string, and not as an `Identifier`:

```json
{
  "type": "AssemblyAssignment",
  "names": [
    {
      "type": "AssemblyMemberAccess",
      "expression": { "type": "Identifier", "name": "$" },
      "memberName": { "type": "Identifier", "name": "slot" }
    }
  ],
  "expression": { "type": "AssemblyCall", "functionName": "SLOT", "arguments": [] }
}
```

`lib/rules/best-practices/no-unused-import.js` registers uses in `Identifier`, `FunctionDefinition`,
`UserDefinedTypeName` and `UsingForDeclaration`, and has no visitor for `AssemblyCall`.

### Suggested fix

In the same class:

```js
  AssemblyCall(node) {
    this.registerUsage(node.functionName)
  }
```

With it, 6.2.5 gives no warning for the file above, and still reports the import when the assembly does not use `SLOT`.

### Versions

- solhint 6.2.5, and 5.2.0
- @solidity-parser/parser 0.20.2
- Node.js v26.15.1, Linux
