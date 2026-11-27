// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

/// A contract with an immutable, for DeployedCodeLib's tests: each instance's code holds its own value.
contract DeployedCodeFixture {
    uint256 public immutable number;

    constructor(uint256 number_) {
        number = number_;
    }
}
