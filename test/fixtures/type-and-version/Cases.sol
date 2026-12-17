// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

import {Initializable} from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";

// The cases of validate's type-and-version check. Each contract here inherits OpenZeppelin's Initializable, so it is
// behind a proxy, and each answers typeAndVersion() in a way of its own.

/// @dev Answers with its own name, as the check requires.
contract Named is Initializable {
    function typeAndVersion() external pure returns (string memory) {
        return type(Named).name;
    }
}

/// @dev Answers nothing.
contract Missing is Initializable {}

/// @dev Answers only a call from its own code.
contract Internal is Initializable {
    function typeAndVersion() internal pure returns (string memory) {
        return type(Internal).name;
    }
}

/// @dev A base that answers with its own name.
abstract contract NamedBase is Initializable {
    function typeAndVersion() external pure virtual returns (string memory) {
        return type(NamedBase).name;
    }
}

/// @dev Answers with its base's name.
contract InheritsTheBases is NamedBase {}

/// @dev A copy of Named that kept Named's name.
contract Copied is Initializable {
    function typeAndVersion() external pure returns (string memory) {
        return type(Named).name;
    }
}

/// @dev Answers with its name as a literal.
contract Literal is Initializable {
    function typeAndVersion() external pure returns (string memory) {
        return "Literal";
    }
}

/// @dev Answers with its own name, in two statements.
contract TwoStatements is Initializable {
    function typeAndVersion() external pure returns (string memory name) {
        name = type(TwoStatements).name;
        return name;
    }
}

/// @dev Answers an empty name.
contract EmptyBody is Initializable {
    function typeAndVersion() external pure returns (string memory name) {}
}
