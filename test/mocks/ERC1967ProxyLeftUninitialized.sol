// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {ERC1967Proxy} from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol";

/// @title ERC1967ProxyLeftUninitialized
/// @notice OpenZeppelin's `ERC1967Proxy`, built on an implementation with no initialization call. For tests alone.
///
/// OpenZeppelin's constructor refuses to build a proxy with no initialization data: the first caller of such a
/// proxy's initializer would own it. A deploy builds OpenZeppelin's own proxy and so cannot leave one. A test
/// that needs a proxy nobody has initialized builds this one: the control of an attack on such a proxy, a
/// recovery from one, or a proxy on a contract that has nothing to initialize.
///
/// Only the CONSTRUCTOR differs. The refusal is `if (!_unsafeAllowUninitialized() && _data.length == 0)`, and
/// the override below turns it off. The runtime, the delegating fallback, is OpenZeppelin's.
contract ERC1967ProxyLeftUninitialized is ERC1967Proxy {
    constructor(address implementation) payable ERC1967Proxy(implementation, "") {}

    /// @inheritdoc ERC1967Proxy
    function _unsafeAllowUninitialized() internal pure override returns (bool) {
        return true;
    }
}
