"""Tests for the ``Runs`` class: what counts as a new run (#1224)."""

from bastproxy.plugins.client.mapper.libs._runs import Runs

GAME = "plugins.test.game"


def test_no_run_at_first() -> None:
    runs = Runs()
    assert runs.id is None
    assert runs.as_dict() is None


def test_a_mapper_run_gets_a_new_id_each_time() -> None:
    runs = Runs()
    runs.started()
    first = runs.id
    assert first is not None
    assert runs.as_dict() == {"id": first}
    runs.started()
    assert runs.id is not None
    assert runs.id != first


def test_a_game_start_is_new_and_a_repeat_is_not() -> None:
    runs = Runs()
    assert runs.set_running(GAME, True, moving=False) is True
    first = runs.id
    assert first is not None
    assert runs.set_running(GAME, True, moving=False) is False
    assert runs.id == first


def test_stop_reports_nothing_and_the_next_start_is_new() -> None:
    runs = Runs()
    assert runs.set_running(GAME, True, moving=False) is True
    first = runs.id
    assert runs.set_running(GAME, False, moving=False) is False
    assert runs.id == first
    assert runs.set_running(GAME, True, moving=False) is True
    assert runs.id != first


def test_a_stop_from_an_owner_that_never_started_is_ignored() -> None:
    runs = Runs()
    assert runs.set_running(GAME, False, moving=False) is False
    assert runs.id is None


def test_a_second_owner_starting_while_the_first_runs_is_not_new() -> None:
    runs = Runs()
    assert runs.set_running(GAME, True, moving=False) is True
    assert runs.set_running("plugins.test.other", True, moving=False) is False
    assert runs.set_running(GAME, False, moving=False) is False
    # the other owner still runs, so this is no new start either
    assert runs.set_running(GAME, True, moving=False) is False


def test_the_first_start_after_a_mapper_run_is_absorbed_while_moving() -> None:
    runs = Runs()
    runs.started()
    first = runs.id
    assert runs.set_running(GAME, True, moving=True) is False
    assert runs.id == first
    runs.set_running(GAME, False, moving=True)
    assert runs.set_running(GAME, True, moving=True) is True
    assert runs.id != first


def test_a_start_after_a_mapper_run_is_new_when_the_mapper_is_not_moving() -> None:
    runs = Runs()
    runs.started()
    first = runs.id
    assert runs.set_running(GAME, True, moving=False) is True
    assert runs.id != first


def test_a_new_mapper_run_absorbs_the_next_start_again() -> None:
    runs = Runs()
    runs.started()
    assert runs.set_running(GAME, True, moving=True) is False
    runs.set_running(GAME, False, moving=True)
    runs.started()
    assert runs.set_running(GAME, True, moving=True) is False


def test_drop_and_clear_report_nothing_and_the_next_start_is_new() -> None:
    runs = Runs()
    assert runs.set_running(GAME, True, moving=False) is True
    first = runs.id
    runs.drop(GAME)
    assert runs.id == first
    assert runs.set_running(GAME, True, moving=False) is True
    second = runs.id
    assert second != first
    runs.clear_running()
    assert runs.id == second
    assert runs.set_running(GAME, True, moving=False) is True
    assert runs.id != second


def test_running_follows_the_game_reports() -> None:
    runs = Runs()
    assert runs.running is False
    runs.set_running(GAME, True, moving=False)
    assert runs.running is True
    runs.stopped()
    assert runs.running is True
    runs.drop(GAME)
    assert runs.running is False
    runs.set_running(GAME, True, moving=False)
    runs.clear_running()
    assert runs.running is False
