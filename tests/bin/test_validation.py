"""Tests for validation's `reconcile`, which makes a build-info readable by OpenZeppelin's upgrades-core.

Each test builds a small build-info by hand, with the fields `reconcile` reads: the input's sources, and the output's
sources with their syntax trees. Each expected value is written out in the test.
"""

import pytest

from bao_base.validation import ReconcileError, reconcile


def test_reconcile_gives_an_output_only_source_its_files_content(tmp_path):
    # a source that the output lists and the input does not, on disk, takes the file's text
    (tmp_path / "lib" / "shim").mkdir(parents=True)
    (tmp_path / "lib" / "shim" / "Shim.sol").write_text("contract Shim {}\n", encoding="utf-8")
    build_info = {"input": {"sources": {}}, "output": {"sources": {"lib/shim/Shim.sol": {"id": 0}}}}

    assert reconcile(build_info, tmp_path)
    assert build_info["input"]["sources"] == {"lib/shim/Shim.sol": {"content": "contract Shim {}\n"}}


def test_reconcile_gives_a_second_source_name_its_canonical_content(tmp_path):
    # a source that the output lists, the input does not and the disk does not hold is forge's second name for a file:
    # it takes the text of the one input source whose name ends with it
    build_info = {
        "input": {"sources": {"lib/harbor/src/Minter.sol": {"content": "contract Minter {}\n"}}},
        "output": {"sources": {"lib/harbor/src/Minter.sol": {"id": 0}, "src/Minter.sol": {"id": 1}}},
    }

    assert reconcile(build_info, tmp_path)
    assert build_info["input"]["sources"] == {
        "lib/harbor/src/Minter.sol": {"content": "contract Minter {}\n"},
        "src/Minter.sol": {"content": "contract Minter {}\n"},
    }


def test_reconcile_refuses_a_second_source_name_that_matches_several_input_sources(tmp_path):
    # a second name that ends two input sources' names has no one text to take: the reconcile refuses, naming both
    build_info = {
        "input": {
            "sources": {
                "lib/a/src/Minter.sol": {"content": "contract A {}\n"},
                "lib/b/src/Minter.sol": {"content": "contract B {}\n"},
            }
        },
        "output": {"sources": {"src/Minter.sol": {"id": 0}}},
    }

    with pytest.raises(ReconcileError) as refusal:
        reconcile(build_info, tmp_path)
    assert str(refusal.value) == (
        "reconcile: output source src/Minter.sol is not on disk and matched 2 input sources "
        "[lib/a/src/Minter.sol, lib/b/src/Minter.sol]"
    )


def test_reconcile_strips_upgrade_annotations_from_lib_contracts_alone(tmp_path):
    # both upgrade annotations leave the documentation of every contract under lib/, in either form solc gives it (an
    # object with a text, or a string), at any depth of the tree; a contract outside lib/ keeps its documentation
    annotated = "@title Minter\n@custom:oz-upgrades-from src/minter/Minter_v2.sol:Minter_v2\n"

    def source(documentation):
        contract = {"nodeType": "ContractDefinition", "documentation": documentation, "nodes": []}
        return {"ast": {"nodeType": "SourceUnit", "nodes": [{"nodeType": "PragmaDirective"}, contract]}}

    build_info = {
        "input": {
            "sources": {
                "lib/harbor/src/Minter_v3.sol": {"content": ""},
                "lib/harbor/src/Pool_v3.sol": {"content": ""},
                "src/Minter_v3.sol": {"content": ""},
            }
        },
        "output": {
            "sources": {
                "lib/harbor/src/Minter_v3.sol": source({"nodeType": "StructuredDocumentation", "text": annotated}),
                "lib/harbor/src/Pool_v3.sol": source("@title Minter\n  @custom:bao-upgrades-from Pool_v2"),
                "src/Minter_v3.sol": source({"nodeType": "StructuredDocumentation", "text": annotated}),
            }
        },
    }

    def documentation(name):
        return build_info["output"]["sources"][name]["ast"]["nodes"][1]["documentation"]

    assert reconcile(build_info, tmp_path)
    assert documentation("lib/harbor/src/Minter_v3.sol")["text"] == "@title Minter\n"
    assert documentation("lib/harbor/src/Pool_v3.sol") == "@title Minter\n"
    assert documentation("src/Minter_v3.sol")["text"] == annotated
