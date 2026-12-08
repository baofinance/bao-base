// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {MockHarborOwnable} from "@bao-test/deployment/FactoryDeployer.t.sol";
import {DeployRunSecurityTest, DeployRunThroughFactory} from "@bao-test/security/DeployRunSecurityTest.sol";
import {OwnerInitializedByTheMixinAlone} from "@bao-test/security/UninitializedProxyTakeover.t.sol";
import {IHarborOwnable} from "@bao/interfaces/IHarborOwnable.sol";
import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";
import {FactoryDeployer} from "@bao-script/deployment/FactoryDeployer.sol";
import {Initializable} from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";
import {UUPSUpgradeable} from "@openzeppelin/contracts-upgradeable/proxy/utils/UUPSUpgradeable.sol";
import {ERC1967Proxy} from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol";

/// @notice An upgradeable contract whose initializer has no guard: it runs each time it is called.
contract InitializerThatRunsAgain is UUPSUpgradeable {
    error NotTheController(address caller);

    address public controller;

    function initialize(address controller_) external {
        controller = controller_;
    }

    function _authorizeUpgrade(address) internal view override {
        if (msg.sender != controller) {
            revert NotTheController(msg.sender);
        }
    }
}

/// @title A proxy initialized a second time
/// @notice THE ISSUE. An initializer sets who controls a contract. A proxy that is initialized in the transaction
///         that deploys it is still open if its initializer runs a second time: whoever calls it again controls
///         the proxy, and can upgrade it. OpenZeppelin's `Initializable.sol` states the need: "It then becomes
///         necessary to protect this initializer function so it can only be called once."
///
///         THE DEFENSE. Two layers.
///         - An initializer runs once. OpenZeppelin's `initializer` modifier refuses a second run
///           (`InvalidInitialization`), and so does the once-only check of bao-base's ownership mixins
///           (`AlreadyInitialized`).
///         - A deploy run deploys only what it can read to be guarded. Each of those two guards sets a storage
///           slot, and a contract that uses one holds that slot in its code. An implementation whose code holds
///           neither stops the run with `ImplementationInitializationGuardNotFound`, whether it has a guard of
///           its own or none.
///
///         THE TESTS. The first is the control, on a contract whose initializer has no guard: deployed with its
///         initialization, it is taken by a stranger's second one. The second gives a deploy run that contract.
///         The last two are a stranger's second initialization of a proxy that a run deployed, one for each
///         guard.
contract SecondInitializationTest is DeployRunSecurityTest {
    address private stranger = makeAddr("stranger");

    // ───────── The initializer with no guard ─────────

    /// A proxy on a contract whose initializer has no guard is taken by a stranger's second initialization, though
    /// it was initialized in the transaction that deployed it. The stranger then installs a contract of its own.
    function test_initializerThatRunsAgain_isTakenByAStrangersSecondInitialization() public {
        address implementation = address(new InitializerThatRunsAgain());
        address proxy = address(
            new ERC1967Proxy(implementation, abi.encodeCall(InitializerThatRunsAgain.initialize, (address(this))))
        );
        address strangersContract = address(new InitializerThatRunsAgain());

        vm.startPrank(stranger);
        InitializerThatRunsAgain(proxy).initialize(stranger);
        UUPSUpgradeable(proxy).upgradeToAndCall(strangersContract, "");
        vm.stopPrank();

        assertEq(InitializerThatRunsAgain(proxy).controller(), stranger, "the stranger controls the proxy");
        assertEq(_implementationOf(proxy), strangersContract, "which runs the contract the stranger installed");
    }

    /// A deploy run refuses that contract, with its initialization: its code holds no guard the run can read.
    function test_deploy_ofAnInitializerThatRunsAgain_isRefused() public {
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunThrough(
            _ensureBaoFactory(),
            "runs_again"
        );
        address implementation = address(new InitializerThatRunsAgain());
        bytes memory initialization = abi.encodeCall(InitializerThatRunsAgain.initialize, (address(run)));

        vm.expectRevert(
            abi.encodeWithSelector(FactoryDeployer.ImplementationInitializationGuardNotFound.selector, implementation)
        );
        run.deployProxyAndRecord(state, "victim", implementation, initialization);
    }

    // ───────── A stranger's second initialization of a proxy that a run deployed ─────────

    /// OpenZeppelin's `initializer` modifier refuses a stranger's second initialization.
    function test_deploy_aStrangersSecondInitialization_isRefusedByOpenZeppelinsGuard() public {
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunThrough(
            _ensureBaoFactory(),
            "second_initializable"
        );
        address proxy = run.deployProxyAndRecord(
            state,
            "victim",
            address(new MockHarborOwnable()),
            abi.encodeCall(MockHarborOwnable.initialize, (address(run), finalOwner, 123))
        );

        vm.startPrank(stranger);
        vm.expectRevert(Initializable.InvalidInitialization.selector);
        MockHarborOwnable(proxy).initialize(stranger, stranger, 0);
        vm.stopPrank();

        assertEq(IHarborOwnable(proxy).owner(), address(run), "the run still owns the proxy");
    }

    /// The ownership mixin's once-only check refuses a stranger's second initialization of a contract that has no
    /// OpenZeppelin `Initializable`.
    function test_deploy_aStrangersSecondInitialization_isRefusedByTheOwnershipMixinsGuard() public {
        (DeployRunThroughFactory run, DeploymentTypes.State memory state) = _deployRunThrough(
            _ensureBaoFactory(),
            "second_owner"
        );
        address proxy = run.deployProxyAndRecord(
            state,
            "victim",
            address(new OwnerInitializedByTheMixinAlone()),
            abi.encodeCall(OwnerInitializedByTheMixinAlone.initialize, (address(run), finalOwner))
        );

        vm.startPrank(stranger);
        vm.expectRevert(IHarborOwnable.AlreadyInitialized.selector);
        OwnerInitializedByTheMixinAlone(proxy).initialize(stranger, stranger);
        vm.stopPrank();

        assertEq(IHarborOwnable(proxy).owner(), address(run), "the run still owns the proxy");
    }
}
