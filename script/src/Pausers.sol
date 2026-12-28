// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {IERC165} from "@openzeppelin/contracts/utils/introspection/IERC165.sol";
import {BaoFactoryBytecode} from "@bao-factory/BaoFactoryBytecode.sol";
import {IBaoFactory} from "@bao-factory/IBaoFactory.sol";

import {HarborPauser_v1} from "@bao/HarborPauser_v1.sol";
import {IHarborPauser_v1} from "@bao/interfaces/IHarborPauser_v1.sol";
import {SaltString} from "@bao/SaltString.sol";

/// @dev The salt prefix `HarborPauser_v1` is deployed under. With the contract's name as the key it gives the
///      pauser's address, `harbor_v1::HarborPauser_v1`'s, the same on each chain the factory is on.
string constant HARBOR_PAUSER_SALT_PREFIX = "harbor_v1";

/// @notice `pauser`, the address of `HarborPauser_v1`'s salt, holds no code on the chain selected.
error HarborPauserNotDeployed(address pauser);

/// @notice The code at `pauser`, the address of `HarborPauser_v1`'s salt, answers ERC-165 false for
///         `IHarborPauser_v1`.
error NotAHarborPauser(address pauser);

/// @notice `HarborPauser_v1`'s address: the factory's for the salt of `HARBOR_PAUSER_SALT_PREFIX` and the contract's
///         name, which the pauser's deploy uses. It is asked of the factory on the chain selected, and it is given
///         only where the code at that address answers ERC-165 true for `IHarborPauser_v1`, as a pauser does.
/// @dev Reverts `HarborPauserNotDeployed` where the address holds no code, and `NotAHarborPauser` where its code
///      answers false. A revert of the ERC-165 call passes on unchanged.
function harborPauser() view returns (address pauser) {
    pauser = IBaoFactory(BaoFactoryBytecode.PREDICTED_PROXY).predictAddress(
        keccak256(abi.encodePacked(SaltString.key(HARBOR_PAUSER_SALT_PREFIX, type(HarborPauser_v1).name)))
    );
    if (pauser.code.length == 0) {
        revert HarborPauserNotDeployed(pauser);
    }
    if (!IERC165(pauser).supportsInterface(type(IHarborPauser_v1).interfaceId)) {
        revert NotAHarborPauser(pauser);
    }
}

/// @notice How `proxy` answers `call`: whether it answered, and whether it refused it with the pausers' `Paused` -
///         BaoPauser_v1, which froze the live markets, and its successor HarborPauser_v1 refuse every call with it.
function pausedAnswer(address proxy, bytes memory call) view returns (bool answered, bool paused) {
    bytes memory reason;
    (answered, reason) = proxy.staticcall(call);
    paused = !answered && reason.length >= 4 && bytes4(reason) == IHarborPauser_v1.Paused.selector;
}
