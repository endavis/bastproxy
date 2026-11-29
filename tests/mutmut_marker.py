"""Marker for tests that mutmut's rewritten copy of ``src/`` breaks (#889).

mutmut runs the selected tests against ``mutants/``, a copy of ``src/`` in which
every function is wrapped in a trampoline. A test that reads the call stack or
the package source sees those wrappers, so it fails in mutmut's stats run before
any mutant is checked. mutmut sets ``MUTANT_UNDER_TEST`` in its own process
(``"stats"``, ``"fail"``, then a mutant name or ``""``) and the variable is
absent in a normal pytest run.
"""

from __future__ import annotations

import functools
import os
import sys
from collections.abc import Callable

import pytest

skip_under_mutmut = pytest.mark.skipif(
    "MUTANT_UNDER_TEST" in os.environ,
    reason="reads the call stack or package source, which mutmut's trampolines change",
)


MUTMUT_RECURSION_LIMIT = 10_000


def raise_recursion_limit_under_mutmut[**P, R](test: Callable[P, R]) -> Callable[P, R]:
    """Raise the recursion limit for one test while mutmut runs it, then restore it.

    A test that recurses to a cap (``test_self_calling_loop_ends_within_the_cap``)
    stays within Python's default limit on ``src/`` as written, but mutmut's
    trampolines add frames to every call and push it past the limit. Outside
    mutmut the test runs unchanged.
    """

    @functools.wraps(test)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        if "MUTANT_UNDER_TEST" not in os.environ:
            return test(*args, **kwargs)
        previous = sys.getrecursionlimit()
        sys.setrecursionlimit(max(previous, MUTMUT_RECURSION_LIMIT))
        try:
            return test(*args, **kwargs)
        finally:
            sys.setrecursionlimit(previous)

    return wrapper
