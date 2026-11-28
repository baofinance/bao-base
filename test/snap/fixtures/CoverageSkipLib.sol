// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Vm} from "forge-std/Vm.sol";

/// @title CoverageSkipLib
/// @notice The skip, under coverage, of a test that compares deployed code with the build's artifacts: coverage compiles
///         the code without the optimizer, and the artifact on disk is the optimized build's.
library CoverageSkipLib {
    Vm private constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    /// The variable the coverage run sets for the Solidity code (bin/forge_test_runs.py).
    string internal constant COVERAGE_RUN = "BAO_COVERAGE_RUN";

    /// Skip the test calling it when it runs under coverage, saying why.
    function skipUnderCoverage() internal {
        vm.skip(
            vm.envOr(COVERAGE_RUN, false),
            "it compares deployed code with the build's artifacts: under coverage the code is compiled without the optimizer, and the artifact on disk is the optimized build's"
        );
    }
}
