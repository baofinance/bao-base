// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {DeployedCodeFixtureLib} from "@bao-test/snap/fixtures/DeployedCodeLinkingFixture.sol";

/// An external library, for DeployedCodeLib's tests, that the nesting fixture links only through another library.
library DeployedCodeFixtureInnerLib {
    function thrice(uint256 x) external pure returns (uint256) {
        return 3 * x;
    }
}

/// An external library, for DeployedCodeLib's tests, that links another.
library DeployedCodeFixtureOuterLib {
    function sixfold(uint256 x) external pure returns (uint256) {
        return 2 * DeployedCodeFixtureInnerLib.thrice(x);
    }
}

/// An external library, for DeployedCodeLib's tests, in the same file as the outer library.
library DeployedCodeFixtureFivefoldLib {
    function fivefold(uint256 x) external pure returns (uint256) {
        return 5 * x;
    }
}

/// A contract that links three libraries: two of this file, one of which links a third, and one of another file,
/// whose address its code holds at two places.
contract DeployedCodeNestingFixture {
    function sixfold(uint256 x) external pure returns (uint256) {
        return DeployedCodeFixtureOuterLib.sixfold(x);
    }

    function fivefold(uint256 x) external pure returns (uint256) {
        return DeployedCodeFixtureFivefoldLib.fivefold(x);
    }

    function twice(uint256 x) external pure returns (uint256) {
        return DeployedCodeFixtureLib.twice(x);
    }

    function twiceTheNext(uint256 x) external pure returns (uint256) {
        return DeployedCodeFixtureLib.twice(x + 1);
    }
}
