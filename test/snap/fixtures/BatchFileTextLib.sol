// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Vm} from "forge-std/Vm.sol";
import {UUPSUpgradeable} from "@openzeppelin/contracts-upgradeable/proxy/utils/UUPSUpgradeable.sol";

/// @title BatchFileTextLib
/// @notice The text of a batch file, for tests: the Safe Transaction Builder's JSON, as the deployer writes it.
library BatchFileTextLib {
    Vm private constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    /// A call of `to` with `data`, sending no value.
    function call(address to, bytes memory data) internal pure returns (string memory) {
        return string.concat('{"to":"', vm.toString(to), '","value":"0","data":"', vm.toString(data), '"}');
    }

    /// A call installing `implementation` in the UUPS proxy `proxy`, calling it with no data.
    function upgrade(address proxy, address implementation) internal pure returns (string memory) {
        return call(proxy, abi.encodeCall(UUPSUpgradeable.upgradeToAndCall, (implementation, "")));
    }

    /// A batch file of `calls`, in order.
    function batch(string[] memory calls) internal pure returns (string memory) {
        string memory joined = "";
        for (uint256 i = 0; i < calls.length; ++i) {
            joined = string.concat(joined, i == 0 ? "" : ",", calls[i]);
        }
        return string.concat('{"version":"1.0","chainId":"1","transactions":[', joined, "]}");
    }
}
