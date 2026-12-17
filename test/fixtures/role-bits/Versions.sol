// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

// Versions of contracts whose roles validate's role-bits check compares across their upgrade links. The tests give the
// check the links by name, as validate reads them from upgrades-core's report and from storage-successor.

contract Kept_v1 {
    uint256 public constant A_ROLE = 1 << 0;
    uint256 public constant B_ROLE = 1 << 1;
}

// Keeps both roles' bits, and adds a role on a bit no earlier version used.
contract Kept_v2 {
    uint256 public constant A_ROLE = 1 << 0;
    uint256 public constant B_ROLE = 1 << 1;
    uint256 public constant C_ROLE = 1 << 2;
}

contract Moved_v1 {
    uint256 public constant A_ROLE = 1 << 0;
    uint256 public constant B_ROLE = 1 << 1;
}

// Moves B_ROLE to another bit.
contract Moved_v2 {
    uint256 public constant A_ROLE = 1 << 0;
    uint256 public constant B_ROLE = 1 << 2;
}

contract Reused_v1 {
    uint256 public constant A_ROLE = 1 << 0;
    uint256 public constant B_ROLE = 1 << 1;
}

// Removes B_ROLE.
contract Reused_v2 {
    uint256 public constant A_ROLE = 1 << 0;
}

// Gives B_ROLE's bit to a new role.
contract Reused_v3 {
    uint256 public constant A_ROLE = 1 << 0;
    uint256 public constant C_ROLE = 1 << 1;
}
