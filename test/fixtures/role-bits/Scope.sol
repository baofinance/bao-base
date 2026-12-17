// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

// The scope of validate's role-bits check: of these two contracts, each with two roles on one bit, the check reads
// only the concrete one.

abstract contract AbstractOverlap {
    uint256 public constant FIRST_ROLE = 1 << 0;
    uint256 public constant SECOND_ROLE = 1 << 0;
}

contract ConcreteOverlap {
    uint256 public constant FIRST_ROLE = 1 << 0;
    uint256 public constant SECOND_ROLE = 1 << 0;
}
