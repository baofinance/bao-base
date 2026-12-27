// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

/// @notice Shared type definitions for deployment state management.
/// @dev State is simply a list of deployed implementations, the external libraries they link, and proxies.
library DeploymentTypes {
    /// @notice An implementation a deploy put down. The deploy records the proxy it is for, its address and the
    ///         time; the save takes its source, its contract and the libraries it links from the code and the
    ///         build. `librariesRecorded` is false for an entry written before the libraries were recorded.
    ///         `salt` is the whole salt string BaoFactory created it under, which with the factory's address gives its
    ///         address; it is empty for a contract the factory did not create. `commit` is the commit the run deployed
    ///         from, empty where the run named none.
    struct ImplementationRecord {
        string proxy;
        string contractSource;
        string contractType;
        address implementation;
        address[] libraries;
        bool librariesRecorded;
        string salt;
        string commit;
        uint64 deploymentTime;
    }

    /// @notice An external library a deploy linked: the source file and name the compiler gives it, its address, the
    ///         libraries it links in turn, and the time of the run that recorded it.
    struct LibraryRecord {
        string contractSource;
        string contractType;
        address libraryAddress;
        address[] libraries;
        bool librariesRecorded;
        string commit;
        uint64 deploymentTime;
    }

    /// @notice An implementation a proxy runs, from the time `since`.
    struct Installed {
        address implementation;
        uint64 since;
    }

    /// @notice A proxy a deploy put down. `implementationHistory` is what it has run, oldest first: the first is the one
    ///         its deploy created it on, and the second, where its initialization upgraded it, the one it upgraded to.
    struct ProxyRecord {
        string id;
        address proxy;
        Installed[] implementationHistory;
        string salt;
        string commit;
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
