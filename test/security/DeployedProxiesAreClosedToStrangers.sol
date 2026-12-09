// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {BaoTest} from "@bao-test/BaoTest.sol";
import {ForwardingStranger} from "@bao-test/security/attackers/ForwardingStranger.sol";
import {IHarborOwnable} from "@bao/interfaces/IHarborOwnable.sol";
import {Initializable} from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";
import {ERC1967Proxy} from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol";
import {ERC1967Utils} from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Utils.sol";
import {Bytes} from "@openzeppelin/contracts/utils/Bytes.sol";
import {StdInvariant} from "forge-std/StdInvariant.sol";
import {Vm, VmSafe} from "forge-std/Vm.sol";

/// @title The proxies a deploy leaves are closed to strangers
/// @notice THE ISSUE. Whoever can change a proxy's implementation or its owner controls the contract and what it
///         holds. A function that hands either over, and that anyone can call, gives the contract to its first
///         caller. Two forms: an initializer that runs a second time, and a function that lacks its access check. A
///         deploy run's check reads storage, and it sees neither: the proxy is initialized, and its storage is as
///         it should be, until the call is made.
///
///         THE DEFENSE. Each initializer runs once (OpenZeppelin's `initializer`, or the once-only check of
///         bao-base's ownership mixins), and each function that changes the owner or the implementation checks its
///         caller. Nothing in a deploy run enforces that, so this base tests it on the proxies a whole deploy leaves.
///
///         THE TESTS. An instance records its repository's whole deploy and hands the record to
///         `_watchTheProxiesDeployedIn`, which finds every `ERC1967Proxy` the deploy created.
///         - The replay: a stranger sends each proxy the initialization call its deployment sent it.
///         - The campaign: forge calls each proxy, as a stranger, with the functions of its implementation, in
///           sequences. After each call, each proxy has the implementation and the owner the deploy left it. A
///           campaign is evidence and no proof: it finds a function when its generated arguments get through.
///         - The campaign's own check: it reaches every proxy.
///         bao-base's instance, `DeployedProxiesAreClosedToStrangersTest`, holds the controls.
abstract contract DeployedProxiesAreClosedToStrangers is BaoTest {
    /// @notice A proxy a deploy created, as the deploy left it.
    struct DeployedProxy {
        address proxy;
        /// The implementation its constructor was given.
        address implementation;
        /// The initialization call its constructor made.
        bytes initialization;
        /// Its owner when the deploy ended.
        address owner;
        /// The stranger the campaign calls it through, a `ForwardingStranger`.
        address payable stranger;
    }

    /// @notice The record of a deploy holds no `ERC1967Proxy` creation.
    error NoProxyDeployed();

    /// @notice `proxy` was deployed on `deployedOn`, and its ERC-1967 implementation slot holds `found`.
    error ProxyImplementationChanged(address proxy, address deployedOn, address found);

    /// @notice `proxy` was owned by `ownerAfterTheDeploy` when the deploy ended, and `found` owns it.
    error ProxyOwnerChanged(address proxy, address ownerAfterTheDeploy, address found);

    /// @notice The campaign called `stranger` through its own function: it lacks the interface of the implementation
    ///         of `proxy`, so it does not reach `proxy`.
    error StrangerCalledWithoutItsProxysInterface(address proxy, address stranger);

    DeployedProxy[] internal _deployedProxies;

    address private _replayingStranger = makeAddr("a stranger replaying an initialization");

    /// @dev Records each `ERC1967Proxy` created in `accesses`, which is what `vm.stopAndReturnStateDiff()` returns
    ///      for a deploy, and aims the campaign at it: forge calls the proxy's stranger with the functions of the
    ///      proxy's implementation. The implementation and the initialization call are read from the end of the
    ///      proxy's creation code, where its constructor arguments are. The implementation's interface is named as
    ///      forge names it, `<source path>:<contract>`, read from the build's artifact for the implementation's code.
    function _watchTheProxiesDeployedIn(Vm.AccountAccess[] memory accesses) internal {
        bytes memory proxyCreationCode = type(ERC1967Proxy).creationCode;
        uint256 watchedBefore = _deployedProxies.length;
        for (uint256 i = 0; i < accesses.length; ++i) {
            Vm.AccountAccess memory access = accesses[i];
            if (access.kind != VmSafe.AccountAccessKind.Create) {
                continue;
            }
            if (access.reverted) {
                continue;
            }
            if (access.data.length < proxyCreationCode.length) {
                continue;
            }
            if (keccak256(Bytes.slice(access.data, 0, proxyCreationCode.length)) != keccak256(proxyCreationCode)) {
                continue;
            }
            DeployedProxy memory deployed;
            deployed.proxy = access.account;
            (deployed.implementation, deployed.initialization) = abi.decode(
                Bytes.slice(access.data, proxyCreationCode.length),
                (address, bytes)
            );
            deployed.owner = IHarborOwnable(deployed.proxy).owner();
            deployed.stranger = payable(address(new ForwardingStranger(deployed.proxy)));
            _deployedProxies.push(deployed);

            string memory artifact = vm.readFile(vm.getArtifactPathByDeployedCode(deployed.implementation.code));
            string memory source = vm.parseJsonKeys(artifact, ".metadata.settings.compilationTarget")[0];
            string[] memory interfaces = new string[](1);
            interfaces[0] = string.concat(
                source,
                ":",
                vm.parseJsonString(artifact, string.concat(".metadata.settings.compilationTarget['", source, "']"))
            );
            targetContract(deployed.stranger);
            targetInterface(StdInvariant.FuzzInterface(deployed.stranger, interfaces));
        }
        if (_deployedProxies.length == watchedBefore) {
            revert NoProxyDeployed();
        }
    }

    /// @dev A stranger sends `proxy` the call `initialization`.
    function _replayInitialization(
        address proxy,
        bytes memory initialization
    ) internal returns (bool answered, bytes memory answer) {
        vm.startPrank(_replayingStranger);
        // solhint-disable-next-line avoid-low-level-calls
        (answered, answer) = proxy.call(initialization);
        vm.stopPrank();
    }

    // ───────── The replay ─────────

    /// A stranger sends each proxy the initialization call that its deployment sent it. Each proxy refuses, with the
    /// error of one of the two guards a deploy run reads. A revert for any other reason does not show a guard.
    function test_everyDeployedProxy_refusesItsInitializationFromAStranger() public {
        for (uint256 i = 0; i < _deployedProxies.length; ++i) {
            DeployedProxy memory deployed = _deployedProxies[i];
            (bool answered, bytes memory answer) = _replayInitialization(deployed.proxy, deployed.initialization);
            assertFalse(
                answered,
                string.concat("a stranger initialized the proxy a second time: ", vm.toString(deployed.proxy))
            );
            assertTrue(
                keccak256(answer) == keccak256(abi.encodeWithSelector(Initializable.InvalidInitialization.selector)) ||
                    keccak256(answer) == keccak256(abi.encodeWithSelector(IHarborOwnable.AlreadyInitialized.selector)),
                string.concat(
                    "the proxy refused with neither guard's error: ",
                    vm.toString(deployed.proxy),
                    " answered ",
                    vm.toString(answer)
                )
            );
        }
    }

    // ───────── The campaign ─────────

    /// After any sequence of strangers' calls, each proxy runs the implementation it was deployed on.
    function invariant_noStrangersCallChangesAProxysImplementation() public view {
        for (uint256 i = 0; i < _deployedProxies.length; ++i) {
            DeployedProxy storage deployed = _deployedProxies[i];
            address found = address(uint160(uint256(vm.load(deployed.proxy, ERC1967Utils.IMPLEMENTATION_SLOT))));
            if (found != deployed.implementation) {
                revert ProxyImplementationChanged(deployed.proxy, deployed.implementation, found);
            }
        }
    }

    /// After any sequence of strangers' calls, each proxy has the owner it had when the deploy ended.
    function invariant_noStrangersCallChangesAProxysOwner() public view {
        for (uint256 i = 0; i < _deployedProxies.length; ++i) {
            DeployedProxy storage deployed = _deployedProxies[i];
            address found = IHarborOwnable(deployed.proxy).owner();
            if (found != deployed.owner) {
                revert ProxyOwnerChanged(deployed.proxy, deployed.owner, found);
            }
        }
    }

    /// The campaign reaches every proxy. forge calls a stranger's own function only when it does not have the
    /// interface of the proxy's implementation, and it reports no error for an interface it does not find. So a
    /// call to that function means the campaign does not call that proxy.
    function invariant_theCampaignCallsEachProxyThroughItsImplementationsFunctions() public view {
        for (uint256 i = 0; i < _deployedProxies.length; ++i) {
            DeployedProxy storage deployed = _deployedProxies[i];
            if (ForwardingStranger(deployed.stranger).callsWithNoInterface() != 0) {
                revert StrangerCalledWithoutItsProxysInterface(deployed.proxy, deployed.stranger);
            }
        }
    }
}
