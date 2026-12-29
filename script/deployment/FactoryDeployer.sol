// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Vm, VmSafe} from "forge-std/Vm.sol";
import {StdConstants} from "forge-std/StdConstants.sol";
import {Strings} from "@openzeppelin/contracts/utils/Strings.sol";
import {SlotDerivation} from "@openzeppelin/contracts/utils/SlotDerivation.sol";
import {EnumerableSet} from "@openzeppelin/contracts/utils/structs/EnumerableSet.sol";
import {ERC1967Proxy} from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Proxy.sol";
import {CREATE3} from "@solady/utils/CREATE3.sol";
import {EnumerableSetLib} from "@solady/utils/EnumerableSetLib.sol";
import {LibBytes} from "@solady/utils/LibBytes.sol";
import {BaoFactoryBytecode} from "@bao-factory/BaoFactoryBytecode.sol";
import {IBaoFactory} from "@bao-factory/IBaoFactory.sol";
import {DeploymentState} from "@bao-script/deployment/DeploymentState.sol";
import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";
import {SaltString} from "@bao/SaltString.sol";
import {DeployReporting} from "@bao-script/deployment/DeployReporting.sol";

/// @notice Well-known address entry for address-to-label mapping.
struct WellKnownAddress {
    address addr;
    string label;
}

interface IBaoOwnable {
    function owner() external view returns (address);
    function transferOwnership(address newOwner) external;
}

/// @notice Base contract providing CREATE3 proxy deployment via BaoFactory.
/// @dev Deployment calls execute in the derived contract's context (important for permissions).
/// @dev Includes DeploymentOwnership pattern - tracks deployed contracts and transfers ownership at end.
/// @dev Protocol-specific configs inherit this and implement owner(), treasury().
/// @dev All deployment operations are idempotent - safe to re-run.
abstract contract FactoryDeployer is DeployReporting {
    using EnumerableSet for EnumerableSet.AddressSet;

    // ========== CONSTANTS ==========

    /// @dev Foundry VM cheatcode address. Redeclared rather than inherited — see the note on the same
    ///      constant in `DeployReporting` for why every contract in this chain keeps its own `private` one.
    Vm private constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    /// @notice How much of the deployer owner's operator allowance on the factory a run must have left when it
    ///         deploys a proxy: enough to finish inside the allowance.
    uint256 public constant OPERATOR_ALLOWANCE_MARGIN = 1 days;

    /// @notice The salt each implementation is created under, zero: its address depends on its creation code and its
    ///         deployer alone (`_implementationAddress`).
    bytes32 internal constant IMPLEMENTATION_SALT = bytes32(0);

    // ========== ERRORS ==========

    /// @notice Predicting an address or deploying before the salt prefix (the CREATE3 namespace) has been set.
    error SaltPrefixNotSet();
    /// @notice `_setSaltPrefix` was given the empty string, which is reserved as the "unset" marker.
    error EmptySaltPrefix();
    /// @notice The salt prefix is write-once; it was already `current` when a set to `attempted` was tried.
    error SaltPrefixAlreadySet(string current, string attempted);
    /// @notice `factory` lists no operator allowance for `deployerOwner`, and accepts a deploy only from its owner or
    ///         a current operator.
    error DeployerOwnerIsNotAnOperator(address deployerOwner, address factory);
    /// @notice `deployerOwner`'s operator allowance on `factory` ends at `expiry`, not `margin` seconds past the
    ///         block's time, so the run could outlive it.
    error DeployerOwnerAllowanceTooShort(address deployerOwner, address factory, uint256 expiry, uint256 margin);
    /// @notice `implementation`'s code guards an initialization by the storage slot `mark`, and `proxy`, deployed
    ///         on it, holds nothing there: its initialization did not run, and its first caller's would.
    error ProxyNotInitialized(address proxy, address implementation, bytes32 mark);
    /// @notice `implementation`'s code has an OpenZeppelin initializer, and its own state reads version
    ///         `initializedVersion`, not the disabled one: the implementation contract itself can be initialized.
    error ImplementationInitializersNotDisabled(address implementation, uint64 initializedVersion);
    /// @notice The run was given no initialization data for the proxy `proxyId` on `implementation`. A proxy is
    ///         initialized in the transaction that deploys it.
    error ProxyInitializationDataEmpty(string proxyId, address implementation);
    /// @notice `implementation`'s code holds neither storage slot by which a run reads an initialization's guard:
    ///         the state of OpenZeppelin's `Initializable`, and the owner slot of bao-base's ownership mixins. The
    ///         run cannot read whether a proxy on it is initialized.
    error ImplementationInitializationGuardNotFound(address implementation);
    /// @notice `predicted`, the factory's address for the salt `salt`, holds code.
    error AddressHoldsCode(string salt, address predicted);
    /// @notice The factory put the contract of the salt `salt` at `deployed`, and gives `predicted` for that salt.
    error DeployedAtAnotherAddress(string salt, address predicted, address deployed);
    /// @notice An implementation was created at `created`, not at `predicted`, the address `_implementationAddress`
    ///         gives its creation code.
    error ImplementationNotAtItsAddress(address predicted, address created);

    // ========== CONFIGURATION STATE ==========

    /// @dev Salt prefix for deployment namespacing.
    string private _saltPrefixValue;

    // ========== DEPLOYMENT OWNERSHIP PATTERN ==========
    // Contracts are deployed with deployerOwner() as owner, then transferred at end.
    // initialize(deployerOwner(), owner()) sets pending owner; transferOwnership(owner()) confirms it.

    /// @dev Set of deployed contract addresses needing ownership transfer.
    EnumerableSet.AddressSet private _pendingOwnershipTransfers;

    /// @dev Salt labels for logging (address -> salt string).
    mapping(address => string) private _ownershipTransferSalts;

    // ========== ABSTRACT CONFIGURATION ==========
    // Protocol-specific configs must implement these.

    /// @notice Get the treasury address for the protocol.
    function treasury() public view virtual returns (address);

    /// @notice Get the owner address for deployed contracts.
    function owner() public view virtual returns (address);

    // ========== CONFIGURATION WITH DEFAULTS ==========

    /// @notice Set the deployment salt prefix (the CREATE3 namespace) - must be called once, before any address
    /// prediction or deployment. Write-once: the empty string is the "unset" marker (so it cannot be set as a prefix),
    /// and a second set is rejected rather than silently overwriting an established namespace. The deploy entrypoints
    /// (e.g. deployHarborForPeg) set it from their saltPrefix argument, so a caller passes the namespace to the deploy
    /// rather than establishing it separately - avoiding a standalone temporal dependency before the deploy runs.
    function _setSaltPrefix(string memory saltPrefixString) internal virtual {
        if (bytes(saltPrefixString).length == 0) {
            revert EmptySaltPrefix();
        }
        if (bytes(_saltPrefixValue).length != 0) {
            revert SaltPrefixAlreadySet(_saltPrefixValue, saltPrefixString);
        }
        _saltPrefixValue = saltPrefixString;
    }

    /// @notice Get the current salt prefix for deployment namespacing.
    function saltPrefix() public view virtual returns (string memory) {
        return _saltPrefixValue;
    }

    /// @notice The account that owns each contract this run deploys until `_transferAllOwnerships` hands it to
    /// `owner()`. The run's direct configuring calls - role grants, the hand-over itself - need that owner, so it is
    /// the account those calls come from, which the context decides, as it decides whether `Deployer._executeQueued`
    /// pranks or broadcasts: in a forge test the run contract itself, which the test holds and sends them from; in a
    /// forge script its sender, from which they are broadcast - `vm.startBroadcast()` with no account - and which is
    /// `msg.sender` throughout the script's own frame, before and under the broadcast. A broadcast from another
    /// account would part the calls from that ownership, and forge refuses it: a use of `msg.sender` under
    /// `vm.startBroadcast(account)` stops the run, naming both accounts. It is also the account the factory must
    /// accept: before each proxy is deployed, it must be the factory's owner or an operator with
    /// `OPERATOR_ALLOWANCE_MARGIN` of its allowance left.
    function deployerOwner() public view returns (address) {
        return vm.isContext(VmSafe.ForgeContext.TestGroup) ? address(this) : msg.sender;
    }

    /// @notice Stops a run the factory would refuse, before it deploys anything: the factory accepts a deploy only
    ///         from its owner or from an operator its owner has set for a window, and the run needs
    ///         `OPERATOR_ALLOWANCE_MARGIN` of that window left to finish inside it.
    function _requireDeployerOwnerMayDeploy(IBaoFactory factory) private view {
        address deployer = deployerOwner();
        if (deployer == factory.owner()) {
            return;
        }
        uint256 expiry = _operatorExpiry(factory, deployer);
        if (expiry == 0) {
            revert DeployerOwnerIsNotAnOperator(deployer, address(factory));
        }
        if (expiry <= block.timestamp + OPERATOR_ALLOWANCE_MARGIN) {
            revert DeployerOwnerAllowanceTooShort(deployer, address(factory), expiry, OPERATOR_ALLOWANCE_MARGIN);
        }
    }

    /// @notice When `operator`'s allowance on `factory` ends; zero for an account the factory lists none for.
    /// @dev The factory lists its operators by index only, and past the last one `operatorAt` reverts with its set's
    ///      `IndexOutOfBounds`, which is the list's end here. Any other revert is raised again unchanged.
    function _operatorExpiry(IBaoFactory factory, address operator) private view returns (uint256 expiry) {
        for (uint256 i = 0; ; ++i) {
            try factory.operatorAt(i) returns (address listed, uint256 listedExpiry) {
                if (listed == operator) {
                    return listedExpiry;
                }
            } catch (bytes memory reason) {
                if (reason.length == 4 && bytes4(reason) == EnumerableSetLib.IndexOutOfBounds.selector) {
                    return 0;
                }
                // solhint-disable-next-line no-inline-assembly
                assembly ("memory-safe") {
                    revert(add(reason, 32), mload(reason))
                }
            }
        }
    }

    /// @notice Get the BaoFactory address for CREATE3 deployments: the factory's address, the same on every chain.
    /// @dev Override if using a different factory address.
    function baoFactory() public view virtual returns (address) {
        return BaoFactoryBytecode.PREDICTED_PROXY;
    }

    /// @notice Return protocol-level well-known addresses for logging.
    /// @dev Override in protocol configs to add protocol-specific addresses.
    function getWellKnownAddresses() public view virtual returns (WellKnownAddress[] memory addrs) {
        addrs = new WellKnownAddress[](3);
        addrs[0] = WellKnownAddress({addr: treasury(), label: "treasury"});
        addrs[1] = WellKnownAddress({addr: owner(), label: "owner"});
        addrs[2] = WellKnownAddress({addr: baoFactory(), label: "baoFactory"});
    }

    /// @notice Whether to persist deployment state to disk. State files are a script-run artifact, so
    ///         persistence is on for script runs and off under forge test. Override only to force a
    ///         non-default choice (e.g. a test exercising the persistence path itself).
    function _shouldPersistState() internal view virtual returns (bool) {
        return !vm.isContext(VmSafe.ForgeContext.TestGroup);
    }

    // The deploy's running commentary lives in `DeployReporting`, inherited above — including the
    // `_shouldReport` predicate, which completes the family with `_shouldPersistState` here and
    // `_shouldWriteBatchFiles` on `Deployer`. It is a separate file so that its permanently-uncovered
    // message bodies do not mask the coverage of the deployment code in this one.

    /// @notice Resolve the state file path for reading.
    /// @dev Default reads DEPLOY_STATE_FILE_READ env var (set by run-script).
    ///      Override in tests to return a test-specific path.
    function _stateFileRead() internal view virtual returns (string memory) {
        return vm.envString("DEPLOY_STATE_FILE_READ");
    }

    /// @notice Resolve the state file path for writing.
    /// @dev Default reads DEPLOY_STATE_FILE_WRITE env var (set by run-script).
    ///      run-script sets this to a separate file so forge's internal simulation
    ///      pass cannot pollute the file that the broadcast pass reads.
    ///      Override in tests to return a test-specific path.
    function _stateFileWrite() internal view virtual returns (string memory) {
        return vm.envString("DEPLOY_STATE_FILE_WRITE");
    }

    /// @notice Save deployment state to the write file (respects _shouldPersistState).
    function _saveState(DeploymentTypes.State memory stateData) internal virtual {
        if (_shouldPersistState()) {
            DeploymentState.save(stateData, _stateFileWrite());
        }
    }

    /// @notice Register a deployed contract for later ownership transfer.
    /// @dev Idempotent: EnumerableSet ignores duplicates.
    function _registerForOwnershipTransfer(address deployed, string memory salt) internal {
        _pendingOwnershipTransfers.add(deployed);
        _ownershipTransferSalts[deployed] = salt;
    }

    /// @notice Transfer ownership of all registered contracts to final owner.
    /// @dev Idempotent: skips contracts already owned by the target owner.
    function _transferAllOwnerships() internal {
        address pendingOwner = owner();
        string memory ownerLabel = _addressLabel(pendingOwner);
        uint256 length = _pendingOwnershipTransfers.length();
        for (uint256 i = 0; i < length; i++) {
            address deployed = _pendingOwnershipTransfers.at(i);
            string memory salt = _ownershipTransferSalts[deployed];
            address currentOwner = IBaoOwnable(deployed).owner();
            bool alreadyOwned = currentOwner == pendingOwner;
            _reportOwnershipTransfer(salt, ownerLabel, alreadyOwned);
            if (!alreadyOwned) {
                IBaoOwnable(deployed).transferOwnership(pendingOwner);
            }
        }
        // Clear after transfer - iterate backwards to avoid index issues
        while (_pendingOwnershipTransfers.length() > 0) {
            address addr = _pendingOwnershipTransfers.at(_pendingOwnershipTransfers.length() - 1);
            _pendingOwnershipTransfers.remove(addr);
            delete _ownershipTransferSalts[addr];
        }
    }

    /// @notice Get count of contracts pending ownership transfer.
    function _pendingOwnershipCount() internal view returns (uint256) {
        return _pendingOwnershipTransfers.length();
    }

    /// @notice Look up a human-readable label for an address.
    /// @dev Uses getWellKnownAddresses() to find a label. Falls back to hex address.
    function _addressLabel(address addr) internal view virtual returns (string memory) {
        WellKnownAddress[] memory known = getWellKnownAddresses();
        for (uint256 i = 0; i < known.length; i++) {
            if (known[i].addr == addr) {
                return known[i].label;
            }
        }
        return Strings.toHexString(addr);
    }

    // ========== SALT ==========
    // Salt KEYS are built with SaltString.key(...) — the single key-builder, reachable from deployers,
    // configs, libraries and tests alike (FactoryDeployer no longer exposes its own _key). The campaign
    // PREFIX is deploy-run state held here and applied by _saltString below.

    /// @notice Construct full salt string from a local key by prepending the campaign salt prefix.
    /// @dev The prefix is deploy-run state (held here); the join itself routes through SaltString.
    function _saltString(string memory key) internal view returns (string memory) {
        string memory prefix = saltPrefix();
        if (bytes(prefix).length == 0) {
            revert SaltPrefixNotSet();
        }
        return SaltString.key(prefix, key);
    }

    // ========== ADDRESS PREDICTION ==========

    /// @notice Predict address for a local key.
    /// @dev Prepends salt prefix, hashes, and queries BaoFactory.
    function _predictAddress(string memory key) internal returns (address) {
        return _predictAddressFromFullSalt(_saltString(key));
    }

    /// @notice Predict address for a complete salt string (e.g., "harbor_v1::ETH::fxUSD::minter")
    /// @dev Also labels the address with the salt, and the CREATE3 proxy the factory creates the contract through with
    ///      the salt and what it is: a trace and forge's list of the contracts a run created then name both. The
    ///      proxy has no source, so forge finds no build of it to verify. Internal so a deployer can predict a
    ///      contract another deployment put down under its own salt prefix.
    function _predictAddressFromFullSalt(string memory fullSalt) internal returns (address addr) {
        bytes32 salt = keccak256(abi.encodePacked(fullSalt));
        addr = IBaoFactory(baoFactory()).predictAddress(salt);
        vm.label(addr, fullSalt);
        vm.label(
            vm.computeCreate2Address(salt, CREATE3.PROXY_INITCODE_HASH, baoFactory()),
            string.concat(fullSalt, " (CREATE3 proxy)")
        );
    }

    // ========== DEPLOY AND RECORD ==========
    // A proxy is OpenZeppelin's `ERC1967Proxy`, built on its implementation and initialized in one transaction.
    //
    // Implementations are recorded separately by callers via _recordImplementation, before invoking
    // _deployProxyAndRecord. This pattern lets callers expose a virtual deploy*Implementation
    // helper that can be overridden in tests to substitute a mock implementation contract.
    //
    // A deploy*Implementation finds or creates its implementation at the address of its creation code: it reuses the
    // code at `_implementationAddress(creationCode)`, or creates it there with `new X{salt: IMPLEMENTATION_SALT}(...)`
    // and `_requireCreatedAt`. One creation code, the same contract with the same constructor arguments, is one
    // implementation, however many proxies run it and however many runs deploy it.

    /// @notice The address the implementation `creationCode` creates is at: its contract's creation code followed by
    ///         its constructor's arguments, created by CREATE2 under `IMPLEMENTATION_SALT` from the deployer the context
    ///         gives, as `deployerOwner()` gives its account. In a forge script every deploy runs under a broadcast, and
    ///         there forge sends a creation with a salt through its CREATE2 factory, `StdConstants.CREATE2_FACTORY`. In a
    ///         forge test the run contract creates it.
    function _implementationAddress(bytes memory creationCode) internal view returns (address) {
        address deployer = vm.isContext(VmSafe.ForgeContext.TestGroup) ? address(this) : StdConstants.CREATE2_FACTORY;
        return vm.computeCreate2Address(IMPLEMENTATION_SALT, keccak256(creationCode), deployer);
    }

    /// @notice Refuses an implementation created at `created`, not at `predicted`, the address
    ///         `_implementationAddress` gives its creation code. A CREATE2 address differs only when its deployer, its salt
    ///         or its creation code does: here, another account or CREATE2 factory than the address assumes, or other
    ///         constructor arguments than the creation code holds.
    function _requireCreatedAt(address predicted, address created) internal pure {
        if (created != predicted) {
            revert ImplementationNotAtItsAddress(predicted, created);
        }
    }

    /// @notice Deploys OpenZeppelin's `ERC1967Proxy` on `implementation` through the factory, at the address the
    ///         salt prefix and `proxyId` give, and records the proxy in state. `initData` is the proxy's
    ///         initialization call, which the proxy's constructor makes. It may upgrade the proxy to another
    ///         implementation, which the proxy then runs.
    /// @dev Caller must record each implementation the proxy runs via _recordImplementation before calling.
    /// @dev OpenZeppelin's constructor reverts on empty `initData`, and the factory reports a construction that
    ///      reverted with no cause. So empty `initData` is refused here, by name.
    function _deployProxyAndRecord(
        DeploymentTypes.State memory stateData,
        string memory proxyId,
        address implementation,
        bytes memory initData
    ) internal returns (address proxy) {
        if (initData.length == 0) {
            revert ProxyInitializationDataEmpty(proxyId, implementation);
        }
        proxy = _deployAtSalt(
            _saltString(proxyId),
            abi.encodePacked(type(ERC1967Proxy).creationCode, abi.encode(implementation, initData))
        );
        _recordProxyAndRegister(stateData, proxyId, proxy, implementation);
    }

    /// @notice Deploys the contract `initCode` creates through the factory, at the address the salt prefix and `key`
    ///         give, for a contract that is not a proxy, and records it as an implementation for `proxyId`, with its
    ///         salt.
    function _deployContractAndRecord(
        DeploymentTypes.State memory stateData,
        string memory key,
        string memory proxyId,
        bytes memory initCode
    ) internal returns (address deployed) {
        string memory salt = _saltString(key);
        deployed = _deployAtSalt(salt, initCode);
        _recordImplementation(stateData, proxyId, deployed, salt);
    }

    /// @notice Deploys the contract `initCode` creates through the factory, at the address the factory gives for the
    ///         salt string `salt`.
    /// @dev An address that holds code is refused by name: there the factory's CREATE3 reverts `DeploymentFailed()`,
    ///      which names neither the salt nor the address. So is a contract the factory puts at another address.
    function _deployAtSalt(string memory salt, bytes memory initCode) private returns (address deployed) {
        address predicted = _predictAddressFromFullSalt(salt);
        if (predicted.code.length != 0) {
            revert AddressHoldsCode(salt, predicted);
        }
        IBaoFactory factory = IBaoFactory(baoFactory());
        _requireDeployerOwnerMayDeploy(factory);
        deployed = factory.deploy(initCode, keccak256(abi.encodePacked(salt)));
        if (deployed != predicted) {
            revert DeployedAtAnotherAddress(salt, predicted, deployed);
        }
    }

    /// @notice Record an implementation in deployment state: the proxy it is for, its address, the time and the commit.
    ///         Saving the state fills in its source, its contract and the libraries it links, from its code and the
    ///         build (`DeploymentState.describe`).
    /// @dev An implementation the state records already stays one record (`DeploymentState.recordImplementation`).
    ///      Callers typically expose this from a virtual
    ///      deploy*Implementation helper so tests can override the helper to substitute a mock implementation address.
    ///      It is for an implementation the factory did not create, and the record has no salt: a contract the factory
    ///      creates is recorded by its deploy (`_deployContractAndRecord`).
    function _recordImplementation(
        DeploymentTypes.State memory stateData,
        string memory proxyId,
        address implementation
    ) internal view {
        _recordImplementation(stateData, proxyId, implementation, "");
    }

    /// @notice Record an implementation with `salt`, the whole salt string the factory created it under, or "" where
    ///         the factory did not create it.
    function _recordImplementation(
        DeploymentTypes.State memory stateData,
        string memory proxyId,
        address implementation,
        string memory salt
    ) private view {
        DeploymentTypes.ImplementationRecord memory rec;
        rec.proxy = proxyId;
        rec.implementation = implementation;
        rec.salt = salt;
        rec.commit = _sourceCommit();
        rec.deploymentTime = uint64(block.timestamp);
        DeploymentState.recordImplementation(stateData, rec);
    }

    /// @notice The commit this run deploys from, which run-script names in `DEPLOY_SOURCE_COMMIT`, or "" where the
    ///         run names none. Override in tests rather than set the variable.
    function _sourceCommit() internal view virtual returns (string memory) {
        return vm.envOr("DEPLOY_SOURCE_COMMIT", string(""));
    }

    /// @notice Records a proxy this run deployed on `implementation`, once its deployment is read to leave no initializer
    ///         open.
    /// @dev The proxy's initialization may upgrade it, in the same call, from `implementation` to the one it runs from
    ///      then on. Both are then recorded, in that order, and both are read to leave no initializer open.
    function _recordProxyAndRegister(
        DeploymentTypes.State memory stateData,
        string memory proxyId,
        address proxy,
        address implementation
    ) private {
        address running = _getImplementation(proxy);
        DeploymentTypes.Installed[] memory installed = new DeploymentTypes.Installed[](
            running == implementation ? 1 : 2
        );
        _requireNoInitializerOpen(proxy, implementation);
        installed[0] = DeploymentTypes.Installed({implementation: implementation, since: uint64(block.timestamp)});
        if (running != implementation) {
            _requireNoInitializerOpen(proxy, running);
            installed[1] = DeploymentTypes.Installed({implementation: running, since: uint64(block.timestamp)});
        }
        _reportProxy(proxy);
        _registerForOwnershipTransfer(proxy, _saltString(proxyId));
        DeploymentState.recordProxy(
            stateData,
            DeploymentTypes.ProxyRecord({
                id: proxyId,
                proxy: proxy,
                implementationHistory: installed,
                salt: saltPrefix(),
                commit: _sourceCommit(),
                deploymentTime: uint64(block.timestamp)
            })
        );
    }

    /// @notice Stops the run where `implementation`'s initializer is open, on `proxy` or on the implementation itself.
    /// @dev An initializer is guarded by a storage slot that it sets: the state of OpenZeppelin's `Initializable`,
    ///      and the owner slot of bao-base's ownership mixins. A contract that uses a guard reads its slot, so its
    ///      code holds the slot. Where the implementation's code holds one, the proxy's storage holds a value
    ///      there, and the implementation's own `Initializable` state reads the disabled version. An implementation
    ///      whose code holds neither slot is refused: the run cannot read how its initializer is guarded.
    function _requireNoInitializerOpen(address proxy, address implementation) private view {
        bytes memory implementationCode = implementation.code;
        bool guardFound = false;
        bytes32 initializable = SlotDerivation.erc7201Slot("openzeppelin.storage.Initializable");
        if (LibBytes.contains(implementationCode, abi.encodePacked(initializable))) {
            guardFound = true;
            if (vm.load(proxy, initializable) == bytes32(0)) {
                revert ProxyNotInitialized(proxy, implementation, initializable);
            }
            // the version is the first field of `InitializableStorage`: the low 64 bits of its slot
            uint64 implementationVersion = uint64(uint256(vm.load(implementation, initializable)));
            if (implementationVersion != type(uint64).max) {
                revert ImplementationInitializersNotDisabled(implementation, implementationVersion);
            }
        }
        bytes32 ownerInitialized = SlotDerivation.erc7201Slot("bao.storage.BaoOwnable.owner");
        if (LibBytes.contains(implementationCode, abi.encodePacked(ownerInitialized))) {
            guardFound = true;
            if (vm.load(proxy, ownerInitialized) == bytes32(0)) {
                revert ProxyNotInitialized(proxy, implementation, ownerInitialized);
            }
        }
        if (!guardFound) {
            revert ImplementationInitializationGuardNotFound(implementation);
        }
    }

    // ========== IMPLEMENTATION DETAILS ==========

    /// @notice Get the implementation address from an ERC1967 proxy.
    /// @dev Uses Foundry vm.load to read the ERC1967 implementation slot from the proxy's storage.
    function _getImplementation(address proxy) internal view returns (address) {
        // ERC1967 implementation slot: keccak256("eip1967.proxy.implementation") - 1
        bytes32 slot = 0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc;
        bytes32 value = vm.load(proxy, slot);
        return address(uint160(uint256(value)));
    }
}
