"""The page store (#424) and session persistence (#910)."""

import hashlib
import json
import logging
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from bastproxy.plugins.core.web.libs._store import LoginTokens, PageStore, SessionStore


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_add_and_get() -> None:
    store = PageStore()
    token = store.add("plugins.x", "t", b"body")
    page = store.get(token)
    assert page is not None
    assert page.body == b"body"
    assert store.count() == 1


def test_tokens_are_unguessable_and_unique() -> None:
    store = PageStore()
    tokens = {store.add("o", "t", b"") for _ in range(20)}
    assert len(tokens) == 20
    assert all(len(token) >= 43 for token in tokens)


def test_unknown_token_is_none() -> None:
    assert PageStore().get("nope") is None


def test_cap_drops_the_oldest_first() -> None:
    store = PageStore(cap=3)
    tokens = [store.add("o", str(i), b"") for i in range(5)]
    assert store.count() == 3
    assert [store.get(t) is not None for t in tokens] == [False, False, True, True, True]


def test_expiry_drops_old_pages() -> None:
    clock = Clock()
    store = PageStore(ttl=100, clock=clock)
    old = store.add("o", "old", b"")
    clock.now = 60
    new = store.add("o", "new", b"")
    clock.now = 100
    assert store.get(old) is None
    assert store.get(new) is not None
    clock.now = 161
    assert store.get(new) is None
    assert store.count() == 0


def test_view_only_login_token_is_taken_once() -> None:
    logins = LoginTokens()
    view, full = logins.issue(view_only=True), logins.issue()
    assert logins.take(view) is True
    assert logins.take(view) is None
    assert logins.take(full) is False
    assert logins.take("unknown") is None


def test_consume_keeps_its_meaning_for_view_only_tokens() -> None:
    logins = LoginTokens()
    token = logins.issue(view_only=True)
    assert logins.consume(token)
    assert not logins.consume(token)


def test_view_only_flags_are_dropped_with_expired_and_evicted_tokens() -> None:
    clock = Clock()
    logins = LoginTokens(cap=2, clock=clock)
    first = logins.issue(view_only=True)
    logins.issue(view_only=True)
    logins.issue()
    assert logins.take(first) is None
    clock.now = 1000
    logins.issue()
    assert logins._view == set()


def test_is_view_only_is_true_only_for_live_view_sessions() -> None:
    clock = Clock()
    sessions = SessionStore(cap=2, clock=clock)
    view, full = sessions.create(100, view_only=True), sessions.create(100)
    assert sessions.is_view_only(view) is True
    assert sessions.is_view_only(full) is False
    assert sessions.is_view_only(None) is False
    assert sessions.is_view_only("unknown") is False
    sessions.create(100)  # evicts the oldest, the view session
    assert sessions.is_view_only(view) is False
    assert sessions._view == set()


def test_view_only_session_ends_on_expiry_and_on_clear() -> None:
    clock = Clock()
    sessions = SessionStore(clock=clock)
    expiring = sessions.create(100, view_only=True)
    clock.now = 100
    assert sessions.is_view_only(expiring) is False
    cleared = sessions.create(100, view_only=True)
    sessions.clear()
    assert sessions.is_view_only(cleared) is False
    assert sessions._view == set()


def test_lookup_reads_a_session_once() -> None:
    clock = Clock()
    sessions = SessionStore(clock=clock)
    view, full = sessions.create(100, view_only=True), sessions.create(100)
    assert sessions.lookup(view) is True
    assert sessions.lookup(full) is False
    assert sessions.lookup(None) is None
    assert sessions.lookup("unknown") is None
    clock.now = 100
    assert sessions.lookup(view) is None
    assert sessions.lookup(full) is None


# --- session persistence (#910) -------------------------------------------------------------

FILE_NAME = "sessions.json"


def persisted(path: Path) -> list[dict[str, Any]]:
    sessions: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))["sessions"]
    return sessions


def make_store(path: Path, clock: Clock | None = None, cap: int = 20) -> SessionStore:
    store = SessionStore(cap=cap, clock=clock or Clock())
    store.set_persistence(path, enabled=True)
    return store


def entry(token: str, expires: float, *, view_only: bool = False) -> dict[str, Any]:
    digest = hashlib.sha256(token.encode()).hexdigest()
    return {"hash": digest, "expires": expires, "view_only": view_only}


def write_file(path: Path, sessions: list[Any], version: int = 1) -> None:
    path.write_text(json.dumps({"version": version, "sessions": sessions}), encoding="utf-8")


def test_sessions_survive_a_restart_with_their_kind_and_expiry(tmp_path: Path) -> None:
    path = tmp_path / FILE_NAME
    clock = Clock()
    store = make_store(path, clock)
    full = store.create(100)
    view = store.create(100, view_only=True)
    clock.now = 60
    restarted = make_store(path, clock)
    assert restarted.lookup(full) is False
    assert restarted.lookup(view) is True
    assert restarted.is_valid(full)
    assert restarted.is_view_only(view)
    assert not restarted.is_view_only(full)
    # the restart did not extend the expiry
    clock.now = 100
    assert not restarted.is_valid(full)
    assert not restarted.is_valid(view)


def test_the_file_holds_hashes_only(tmp_path: Path) -> None:
    path = tmp_path / FILE_NAME
    store = make_store(path)
    token = store.create(100)
    text = path.read_text(encoding="utf-8")
    assert token not in text
    assert persisted(path)[0]["hash"] == hashlib.sha256(token.encode()).hexdigest()
    assert not store.is_valid(persisted(path)[0]["hash"])


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file mode bits")
def test_the_file_is_owner_only(tmp_path: Path) -> None:
    path = tmp_path / FILE_NAME
    make_store(path).create(100)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_no_temporary_file_is_left_after_a_save(tmp_path: Path) -> None:
    path = tmp_path / FILE_NAME
    store = make_store(path)
    store.create(100)
    store.clear()
    assert sorted(p.name for p in tmp_path.iterdir()) == [FILE_NAME]


def test_load_drops_expired_and_malformed_entries(tmp_path: Path) -> None:
    path = tmp_path / FILE_NAME
    good = entry("made-up-good", 500)
    write_file(
        path,
        [
            good,
            entry("made-up-expired", 0),
            {**entry("made-up-short", 500), "hash": "abc"},
            {**entry("made-up-upper", 500), "hash": "A" * 64},
            {**entry("made-up-string", 500), "expires": "500"},
            {**entry("made-up-bool", 500), "expires": True},
            {**entry("made-up-nan", 500), "expires": float("nan")},
            {**entry("made-up-view", 500), "view_only": "yes"},
            {"hash": good["hash"]},
            "not-a-dict",
            None,
        ],
    )
    store = make_store(path, Clock())
    assert store.count() == 1
    assert store.is_valid("made-up-good")
    assert [e["hash"] for e in persisted(path)] == [good["hash"]]


@pytest.mark.parametrize(
    "content",
    ["", "not json", "[]", '{"version": 2, "sessions": []}', '{"version": 1, "sessions": 3}'],
)
def test_a_bad_file_gives_an_empty_store(
    tmp_path: Path, content: str, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / FILE_NAME
    path.write_text(content, encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        store = make_store(path)
    assert store.count() == 0
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_a_missing_file_gives_an_empty_store(tmp_path: Path) -> None:
    assert make_store(tmp_path / FILE_NAME).count() == 0


def test_the_cap_is_applied_on_load_keeping_the_newest(tmp_path: Path) -> None:
    path = tmp_path / FILE_NAME
    write_file(path, [entry(f"made-up-{n}", 500) for n in range(5)])
    store = make_store(path, cap=3)
    assert store.count() == 3
    assert not store.is_valid("made-up-1")
    assert store.is_valid("made-up-2")
    assert store.is_valid("made-up-4")
    assert len(persisted(path)) == 3


def test_expiry_prunes_the_file(tmp_path: Path) -> None:
    path = tmp_path / FILE_NAME
    clock = Clock()
    store = make_store(path, clock)
    store.create(10)
    store.create(100)
    assert len(persisted(path)) == 2
    clock.now = 10
    assert store.count() == 1
    assert len(persisted(path)) == 1


def test_the_cap_evicts_from_the_file(tmp_path: Path) -> None:
    path = tmp_path / FILE_NAME
    store = make_store(path, cap=2)
    for _ in range(3):
        store.create(100)
    assert len(persisted(path)) == 2


def test_clear_empties_the_file(tmp_path: Path) -> None:
    path = tmp_path / FILE_NAME
    store = make_store(path)
    store.create(100)
    assert store.clear() == 1
    assert path.exists()
    assert persisted(path) == []
    assert make_store(path).count() == 0


def test_persistence_off_removes_the_file_and_writes_nothing(tmp_path: Path) -> None:
    path = tmp_path / FILE_NAME
    store = make_store(path)
    token = store.create(100)
    store.set_persistence(path, enabled=False)
    assert not path.exists()
    assert store.is_valid(token)
    store.create(100)
    store.clear()
    assert not path.exists()


def test_without_persistence_nothing_is_written(tmp_path: Path) -> None:
    store = SessionStore(clock=Clock())
    store.create(100)
    store.clear()
    assert list(tmp_path.iterdir()) == []


def test_turning_persistence_on_keeps_the_sessions_held_in_memory(tmp_path: Path) -> None:
    path = tmp_path / FILE_NAME
    write_file(path, [entry("made-up-file", 500)])
    store = SessionStore(clock=Clock())
    held = store.create(100)
    store.set_persistence(path, enabled=True)
    assert store.is_valid(held)
    assert store.is_valid("made-up-file")
    assert len(persisted(path)) == 2


def test_a_second_set_persistence_changes_nothing(tmp_path: Path) -> None:
    path = tmp_path / FILE_NAME
    store = make_store(path)
    token = store.create(100, view_only=True)
    before = path.read_text(encoding="utf-8")
    store.set_persistence(path, enabled=True)
    assert path.read_text(encoding="utf-8") == before
    assert store.count() == 1
    assert store.is_view_only(token)


def test_a_write_failure_is_logged_not_raised(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, not a directory", encoding="utf-8")
    store = SessionStore(clock=Clock())
    with caplog.at_level(logging.ERROR):
        store.set_persistence(blocker / FILE_NAME, enabled=True)
        token = store.create(100)
    assert store.is_valid(token)
    assert any(r.levelno == logging.ERROR for r in caplog.records)
