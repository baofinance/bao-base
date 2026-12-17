// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

import {Initializable} from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";

import {NAMED_TYPE_AND_VERSION} from "./Agreed.sol";

// The cases of validate's type-and-version check. Each contract here inherits OpenZeppelin's Initializable, so it is
// behind a proxy, and each answers typeAndVersion() in a way of its own.

/// @dev The answer of BesideAContract, declared at file level in a file that declares contracts.
string constant BESIDE_A_CONTRACT_TYPE_AND_VERSION = "BesideAContract";

/// @dev Answers with its own name, the constant its interface's file declares, as the check requires.
contract Named is Initializable {
    function typeAndVersion() external pure returns (string memory) {
        return NAMED_TYPE_AND_VERSION;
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

/// @dev A copy of Named that kept Named's answer.
contract Copied is Initializable {
    function typeAndVersion() external pure returns (string memory) {
        return NAMED_TYPE_AND_VERSION;
    }
}

/// @dev Answers with its name as a literal.
contract Literal is Initializable {
    function typeAndVersion() external pure returns (string memory) {
        return "Literal";
    }
}

/// @dev Answers with its name as the compiler gives it.
contract CompilersName is Initializable {
    function typeAndVersion() external pure returns (string memory) {
        return type(CompilersName).name;
    }
}

/// @dev Answers with its own name, a constant it declares itself.
contract DeclaredInside is Initializable {
    string internal constant TYPE_AND_VERSION = "DeclaredInside";

    function typeAndVersion() external pure returns (string memory) {
        return TYPE_AND_VERSION;
    }
}

/// @dev Answers with its own name, a constant declared beside it.
contract BesideAContract is Initializable {
    function typeAndVersion() external pure returns (string memory) {
        return BESIDE_A_CONTRACT_TYPE_AND_VERSION;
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
