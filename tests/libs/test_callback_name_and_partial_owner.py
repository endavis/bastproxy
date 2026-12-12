"""Tests for `callback_name` and partial handling in `API._api_function_owner_get` (#1062)."""

import functools

from bastproxy.libs.api import API
from bastproxy.libs.callback import callback_name


def _func(first: int, second: int = 0) -> int:
    return first + second


class _CallableObject:
    def __call__(self) -> None:
        return None


class _Plugin:
    plugin_id = "my_plugin_1062"

    def method(self, first: int) -> int:
        return first


def test_callback_name_function() -> None:
    assert callback_name(_func) == "_func"


def test_callback_name_partial() -> None:
    assert callback_name(functools.partial(_func, 1)) == "_func"


def test_callback_name_nested_partial() -> None:
    assert callback_name(functools.partial(functools.partial(_func, 1), 2)) == "_func"


def test_callback_name_callable_object() -> None:
    assert callback_name(_CallableObject()) == "_CallableObject"


def test_callback_name_partial_of_callable_object() -> None:
    assert callback_name(functools.partial(_CallableObject())) == "_CallableObject"


def test_owner_of_partial_of_bound_method() -> None:
    api = API(owner_id="test1062")
    part = functools.partial(_Plugin().method, 1)
    assert api._api_function_owner_get(part) == "my_plugin_1062"


def test_owner_of_nested_partial_of_bound_method() -> None:
    api = API(owner_id="test1062")
    part = functools.partial(functools.partial(_Plugin().method))
    assert api._api_function_owner_get(part) == "my_plugin_1062"


def test_owner_of_partial_of_plain_function_is_unknown() -> None:
    api = API(owner_id="test1062")
    assert api._api_function_owner_get(functools.partial(_func, 1)) == "unknown"
