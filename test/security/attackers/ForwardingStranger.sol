// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

/// @title ForwardingStranger
/// @notice A stranger to one contract: an address with no role in it. It sends that contract every call it receives,
///         and takes whatever comes back, a refusal included.
/// @dev An invariant campaign calls a contract through it. The campaign is told that this address has the interface
///      of the contract it faces (forge-std's `targetInterface`), so each call the campaign generates arrives in the
///      fallback, which sends it on. The faced contract sees this one as the caller. A refusal does not revert here,
///      so a campaign that fails on a revert runs over the refusals a stranger is expected to meet.
contract ForwardingStranger {
    address private immutable _FACED;

    /// @notice How many calls reached `calledWithNoInterface`.
    uint256 public callsWithNoInterface;

    /// @param faced The contract this one is a stranger to.
    constructor(address faced) {
        _FACED = faced;
    }

    /// @notice The one function of its own. A campaign that has the faced contract's interface generates that
    ///         contract's functions, and never this one. A campaign that lacks it has only this function to call.
    ///         Each call is counted, so the campaign can check that it reaches the faced contract.
    function calledWithNoInterface() external {
        ++callsWithNoInterface;
    }

    /// @notice Takes ether sent with no call.
    receive() external payable {}

    /// @dev Payable, and the value goes on with the call: a campaign sends value with a payable function.
    fallback() external payable {
        bytes memory sent = msg.data;
        address faced = _FACED;
        // solhint-disable-next-line no-inline-assembly
        assembly ("memory-safe") {
            pop(call(gas(), faced, callvalue(), add(sent, 0x20), mload(sent), 0, 0))
        }
    }
}
