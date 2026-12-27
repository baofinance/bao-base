// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {BaoTest} from "@bao-test/BaoTest.sol";
import {ForwardingStranger} from "@bao-test/security/attackers/ForwardingStranger.sol";
import {ProxyInTheMiddle} from "@bao-test/security/attackers/ProxyInTheMiddle.sol";
import {IHarborOwnable} from "@bao/interfaces/IHarborOwnable.sol";
import {Initializable} from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";
import {UUPSUpgradeable} from "@openzeppelin/contracts-upgradeable/proxy/utils/UUPSUpgradeable.sol";
import {ERC1967Proxy} from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol";
import {Bytes} from "@openzeppelin/contracts/utils/Bytes.sol";
import {UnsafeUpgrades} from "openzeppelin-foundry-upgrades/Upgrades.sol";
import {StdInvariant} from "forge-std/StdInvariant.sol";
import {Vm, VmSafe} from "forge-std/Vm.sol";

/// @title Deployed proxies are closed to strangers
/// @notice THE ISSUE. Whoever can change a proxy's implementation or its owner controls the contract and what it
///         holds. A function that hands either over, and that anyone can call, gives the contract to its first
///         caller. Two forms: an initializer that runs a second time, and a function that lacks its access check. A
///         deploy run's check reads storage, and it sees neither: the proxy is initialized, and its storage is as
///         it should be, until the call is made. An upgrade can open a proxy that was closed. An initializer's
///         guard is a storage slot. Where the new implementation's guard is another slot than the one the proxy's
///         initialization set, that slot is empty, and the initializer runs for its first caller.
///
///         THE DEFENSE. Each initializer runs once (OpenZeppelin's `initializer`, or the once-only check of
///         bao-base's ownership mixins), and each function that changes the owner or the implementation checks its
///         caller. Nothing in a deploy run or in an upgrade enforces that, so these bases test it on the proxies.
///
///         THE TESTS. Two bases. `ProxiesRefuseStrangers` takes any proxies, those of a live deployment included, by
///         their addresses:
///         - The replay: a stranger sends each proxy a call of its implementation's initializer. An implementation
///           that has none, because its proxy is created on a one-off contract that has it, is shown to have none.
///         - The upgrade: a stranger upgrades each proxy to a contract of its own.
///         `DeployedProxiesAreClosedToStrangers` takes the record of a repository's whole deploy. It finds every
///         `ERC1967Proxy` the deploy created, runs those two tests on them, and adds:
///         - The campaign: forge calls each proxy, as a stranger, with the functions of its implementation, in
///           sequences. After each call, each proxy has the implementation and the owner the deploy left it. A
///           campaign is evidence and no proof: it finds a function when its generated arguments get through. An
///           upgrade needs the address of a contract that answers as a UUPS implementation does, which is why the
///           upgrade has a test of its own.
///         - The campaign's own check: it reaches every proxy.
///         bao-base's instances, `DeployedProxiesAreClosedToStrangersTest` and `ProxiesWatchedAtTheirAddressesTest`,
///         hold the controls.
abstract contract ProxiesRefuseStrangers is BaoTest {
    /// @notice A proxy the tests run on.
    struct DeployedProxy {
        address proxy;
        /// A call of the initializer of the implementation the proxy runs. Empty where the implementation has none.
        bytes initialization;
    }

    /// @notice An instance watches no proxy, so its tests would pass with nothing tested.
    error NoProxyWatched();

    /// @notice `proxy` is watched as one whose implementation has no initializer, and `implementation`, which it runs,
    ///         has the function `initializer`.
    error InitializerFound(address proxy, address implementation, string initializer);

    DeployedProxy[] internal _deployedProxies;

    address private _stranger = makeAddr("a stranger to every proxy");

    /// @dev Adds `proxy` to the proxies the tests run on. `initialization` is a call of the initializer of the
    ///      implementation `proxy` runs. A call of any other function fails the replay: it is not refused with the
    ///      error of an initializer's guard. An empty call says that the implementation has no initializer, and fails
    ///      the replay where it has one.
    function _watchTheProxy(address proxy, bytes memory initialization) internal {
        _deployedProxies.push(DeployedProxy(proxy, initialization));
    }

    /// @dev The build's artifact for the code of `implementation`. forge's error where the build has none.
    function _artifactOf(address implementation) internal view returns (string memory) {
        return vm.readFile(vm.getArtifactPathByDeployedCode(implementation.code));
    }

    /// @dev The proxies the tests run on, of which there is at least one.
    function _watchedProxies() internal view returns (DeployedProxy[] memory watched) {
        watched = _deployedProxies;
        if (watched.length == 0) {
            revert NoProxyWatched();
        }
    }

    /// @dev A stranger sends `proxy` the call `data`.
    function _callAsAStranger(address proxy, bytes memory data) internal returns (bool answered, bytes memory answer) {
        vm.startPrank(_stranger);
        // solhint-disable-next-line avoid-low-level-calls
        (answered, answer) = proxy.call(data);
        vm.stopPrank();
    }

    /// @dev The stranger's contract, and the call that upgrades a proxy to it.
    function _upgradeToTheStrangersContract() internal returns (address strangersContract, bytes memory upgrade) {
        strangersContract = address(new ProxyInTheMiddle(_stranger));
        upgrade = abi.encodeCall(UUPSUpgradeable.upgradeToAndCall, (strangersContract, ""));
    }

    /// A stranger sends each proxy a call of its implementation's initializer. Each proxy refuses, with the error of
    /// one of the two guards a deploy run reads. A revert for any other reason does not show a guard. An implementation
    /// said to have no initializer has no function whose name begins with `initialize`.
    function test_everyDeployedProxy_refusesItsInitializationFromAStranger() public {
        DeployedProxy[] memory watched = _watchedProxies();
        for (uint256 i = 0; i < watched.length; ++i) {
            address proxy = watched[i].proxy;
            if (watched[i].initialization.length == 0) {
                address implementation = UnsafeUpgrades.getImplementationAddress(proxy);
                string[] memory functions = vm.parseJsonKeys(_artifactOf(implementation), ".methodIdentifiers");
                for (uint256 j = 0; j < functions.length; ++j) {
                    if (vm.indexOf(functions[j], "initialize") == 0) {
                        revert InitializerFound(proxy, implementation, functions[j]);
                    }
                }
                continue;
            }
            (bool answered, bytes memory answer) = _callAsAStranger(proxy, watched[i].initialization);
            assertFalse(
                answered,
                string.concat("a stranger initialized the proxy a second time: ", vm.toString(proxy))
            );
            assertTrue(
                keccak256(answer) == keccak256(abi.encodeWithSelector(Initializable.InvalidInitialization.selector)) ||
                    keccak256(answer) == keccak256(abi.encodeWithSelector(IHarborOwnable.AlreadyInitialized.selector)),
                string.concat(
                    "the proxy refused with neither guard's error: ",
                    vm.toString(proxy),
                    " answered ",
                    vm.toString(answer)
                )
            );
        }
    }

    /// A stranger upgrades each proxy to a contract of its own. Each proxy refuses, because its caller is not its
    /// owner. A revert for any other reason does not show the owner's check.
    function test_everyDeployedProxy_refusesAStrangersUpgrade() public {
        DeployedProxy[] memory watched = _watchedProxies();
        (, bytes memory upgrade) = _upgradeToTheStrangersContract();
        for (uint256 i = 0; i < watched.length; ++i) {
            address proxy = watched[i].proxy;
            (bool answered, bytes memory answer) = _callAsAStranger(proxy, upgrade);
            assertFalse(answered, string.concat("a stranger upgraded the proxy: ", vm.toString(proxy)));
            assertEq(
                answer,
                abi.encodeWithSelector(IHarborOwnable.Unauthorized.selector),
                string.concat("the proxy refused with another error than its owner's check: ", vm.toString(proxy))
            );
        }
    }
}

/// @title The proxies a deploy leaves are closed to strangers
/// @notice The tests of `ProxiesRefuseStrangers`, which describes the issue, on every proxy a deploy created, and the
///         campaign. An instance records its repository's whole deploy and hands the record to
///         `_watchTheProxiesDeployedIn`.
abstract contract DeployedProxiesAreClosedToStrangers is ProxiesRefuseStrangers {
    /// @notice What the campaign holds for a proxy.
    struct CampaignTarget {
        /// The implementation the proxy ran when the deploy ended.
        address implementation;
        /// Its owner when the deploy ended.
        address owner;
        /// The stranger the campaign calls the proxy through, a `ForwardingStranger`.
        address payable stranger;
    }

    /// @notice The record of a deploy holds no `ERC1967Proxy` creation.
    error NoProxyDeployed();

    /// @notice `proxy` ran `implementationAfterTheDeploy` when the deploy ended, and its ERC-1967 implementation slot
    ///         holds `found`.
    error ProxyImplementationChanged(address proxy, address implementationAfterTheDeploy, address found);

    /// @notice `proxy` was owned by `ownerAfterTheDeploy` when the deploy ended, and `found` owns it.
    error ProxyOwnerChanged(address proxy, address ownerAfterTheDeploy, address found);

    /// @notice The campaign called `stranger` through its own function: it lacks the interface of the implementation
    ///         of `proxy`, so it does not reach `proxy`.
    error StrangerCalledWithoutItsProxysInterface(address proxy, address stranger);

    mapping(address proxy => CampaignTarget) internal _campaignTargets;

    /// @dev Watches each `ERC1967Proxy` created in `accesses`, which is what `vm.stopAndReturnStateDiff()` returns
    ///      for a deploy, and aims the campaign at it: forge calls the proxy's stranger with the functions of the
    ///      proxy's implementation. The implementation the proxy was created on, and the initialization call, are read
    ///      from the end of the proxy's creation code, where its constructor arguments are. A proxy that ends the deploy
    ///      on another implementation was initialized by a one-off contract, whose call is not one of the implementation
    ///      it runs: that one is said to have no initializer. The implementation's interface is named as forge names it,
    ///      `<source path>:<contract>`, read from the build's artifact for the implementation's code.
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
            (address createdOn, bytes memory initialization) = abi.decode(
                Bytes.slice(access.data, proxyCreationCode.length),
                (address, bytes)
            );

            CampaignTarget memory target = CampaignTarget({
                implementation: UnsafeUpgrades.getImplementationAddress(access.account),
                owner: IHarborOwnable(access.account).owner(),
                stranger: payable(address(new ForwardingStranger(access.account)))
            });
            _campaignTargets[access.account] = target;
            _watchTheProxy(access.account, target.implementation == createdOn ? initialization : bytes(""));

            string memory artifact = _artifactOf(target.implementation);
            string memory source = vm.parseJsonKeys(artifact, ".metadata.settings.compilationTarget")[0];
            string[] memory interfaces = new string[](1);
            interfaces[0] = string.concat(
                source,
                ":",
                vm.parseJsonString(artifact, string.concat(".metadata.settings.compilationTarget['", source, "']"))
            );
            targetContract(target.stranger);
            targetInterface(StdInvariant.FuzzInterface(target.stranger, interfaces));
        }
        if (_deployedProxies.length == watchedBefore) {
            revert NoProxyDeployed();
        }
    }

    // ───────── The campaign ─────────

    /// After any sequence of strangers' calls, each proxy runs the implementation it ran when the deploy ended.
    function invariant_noStrangersCallChangesAProxysImplementation() public view {
        for (uint256 i = 0; i < _deployedProxies.length; ++i) {
            address proxy = _deployedProxies[i].proxy;
            address found = UnsafeUpgrades.getImplementationAddress(proxy);
            if (found != _campaignTargets[proxy].implementation) {
                revert ProxyImplementationChanged(proxy, _campaignTargets[proxy].implementation, found);
            }
        }
    }

    /// After any sequence of strangers' calls, each proxy has the owner it had when the deploy ended.
    function invariant_noStrangersCallChangesAProxysOwner() public view {
        for (uint256 i = 0; i < _deployedProxies.length; ++i) {
            address proxy = _deployedProxies[i].proxy;
            address found = IHarborOwnable(proxy).owner();
            if (found != _campaignTargets[proxy].owner) {
                revert ProxyOwnerChanged(proxy, _campaignTargets[proxy].owner, found);
            }
        }
    }

    /// The campaign reaches every proxy. forge calls a stranger's own function only when it does not have the
    /// interface of the proxy's implementation, and it reports no error for an interface it does not find. So a
    /// call to that function means the campaign does not call that proxy.
    function invariant_theCampaignCallsEachProxyThroughItsImplementationsFunctions() public view {
        for (uint256 i = 0; i < _deployedProxies.length; ++i) {
            address proxy = _deployedProxies[i].proxy;
            address payable stranger = _campaignTargets[proxy].stranger;
            if (ForwardingStranger(stranger).callsWithNoInterface() != 0) {
                revert StrangerCalledWithoutItsProxysInterface(proxy, stranger);
            }
        }
    }
}
