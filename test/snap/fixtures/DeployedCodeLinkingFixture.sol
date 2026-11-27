// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

/// An external library, for DeployedCodeLib's tests: the code of a contract that calls it holds its address.
library DeployedCodeFixtureLib {
    function twice(uint256 x) external pure returns (uint256) {
        return 2 * x;
    }
}

contract DeployedCodeLinkingFixture {
    function twice(uint256 x) external pure returns (uint256) {
        return DeployedCodeFixtureLib.twice(x);
    }
}
