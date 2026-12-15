"""summary: a tool's one-line description, the first line of its docstring, which its `--help` shows."""

import pytest

from bao_base import summary


def test_the_summary_is_the_first_line():
    # the description is the docstring's first line, and the rest of the docstring is left out
    assert summary("Lint the scripts.\n\nThe rest of the description.\n") == "Lint the scripts."


def test_a_docstring_that_opens_on_its_second_line_gives_that_line():
    # a docstring written with its text starting below the opening quotes
    assert summary("\nRecord how long a run took.\n\nMore.\n") == "Record how long a run took."


def test_a_missing_docstring_fails():
    # every tool has a docstring: a module without one is a defect, which fails rather than giving no description
    with pytest.raises(ValueError, match="no docstring"):
        summary(None)
