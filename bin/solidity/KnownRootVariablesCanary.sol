// SPDX-License-Identifier: MIT
pragma solidity >=0.8.0 <0.9.0;

/// @notice A canary: two root variables, which validate builds with every project it checks.
/// @dev validate's root-storage check lists each contract's root variables from the storage layouts in its
/// build-info, and forge leaves out a layout that would be empty. So a build in which forge wrote no layouts would
/// make every contract look free of root variables. The check names this contract, refuses a build that lists no root
/// variables for it, and reports none of this contract's own. No code reads the two: each is there for its place in
/// the storage layout.
contract KnownRootVariablesCanary {
    // forge-lint: disable-next-line(unused-state-variables)
    uint256 internal first;
    // forge-lint: disable-next-line(unused-state-variables)
    address internal second;
}
