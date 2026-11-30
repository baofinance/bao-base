// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

/// @notice Shared type definitions for deployment state management.
/// @dev State is simply a list of deployed implementations, the external libraries they link, and proxies.
library DeploymentTypes {
    struct ImplementationRecord {
        string proxy;
        string contractSource;
        string contractType;
        address implementation;
        uint64 deploymentTime;
    }

    /// @notice An external library a deploy linked: the source file and name forge's record of the run gives it, the
    ///         address forge deployed it at, and the time of the run that recorded it.
    struct LibraryRecord {
        string contractSource;
        string contractType;
        address libraryAddress;
        uint64 deploymentTime;
    }

    struct ProxyRecord {
        string id;
        address proxy;
        address implementation;
        string salt;
        uint64 deploymentTime;
    }

    struct State {
        string network;
        string saltPrefix;
        string directoryPrefix;
        ImplementationRecord[] implementations;
        LibraryRecord[] libraries;
        ProxyRecord[] proxies;
        address baoFactory;
    }
}
