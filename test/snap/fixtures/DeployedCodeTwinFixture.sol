// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

/// DeployedCodeFixture's twin, for DeployedCodeLib's tests: the same code, under another name and so with other
/// metadata.
contract DeployedCodeTwinFixture {
    uint256 public immutable number;

    constructor(uint256 number_) {
        number = number_;
    }
}
