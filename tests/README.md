# Testing Infrastructure

This directory contains all tests for the bastproxy project.

## Structure

- `tests/libs/` - Unit tests for library modules
- `tests/plugins/` - Unit tests for plugin modules
- `tests/e2e/` - End-to-end tests: a real proxy process, a fake MUD and raw telnet and web clients (see below)

## Running Tests

### Run all tests:
```bash
pytest
```

### Run with coverage:
```bash
pytest --cov=libs --cov=plugins --cov-report=html
```

### Run specific test categories:
```bash
# Unit tests only
pytest -m unit

# Async tests
pytest -m asyncio

# End-to-end tests only (about 30 seconds)
pytest tests/e2e
```

### Run specific test files:
```bash
pytest tests/libs/test_persistentdict.py
```

### Run with verbose output:
```bash
pytest -v
```

## End-to-End Tests

`tests/e2e/` starts the proxy the way a user does (`python -m bastproxy` from this checkout) on a
throwaway `BASTPROXY_HOME`, free loopback ports and made-up passwords, with a fake MUD on a
loopback port and raw telnet and web socket clients. Nothing is faked inside the proxy, so the
real login, commands, aliases, substitutes, colours and plugin loader run.

- `harness.py` holds `FakeMud`, `TelnetClient`, `WebClient` and `Proxy`. It imports nothing from `bastproxy`.
- The `proxy` fixture (`conftest.py`) is one proxy per pytest process, per worker under pytest-xdist.
  The `fresh_proxy` fixture builds a proxy of its own, for a test that shuts it down or restarts it.
  The `linked` fixture gives a logged-in telnet client and the proxy's connection to the fake MUD.
- No test sleeps for a fixed time or reads until quiet. `wait_for(text)` returns when the text
  arrives and fails at its deadline. To show that something did not arrive, send a marker
  afterwards and check what came before it. The only polling is for the proxy to start and for the
  network data log file, which offers nothing to wait on.
- A test that needs a shared proxy to change (an alias, a substitute) uses a name of its own.
- The package is skipped on Windows, where the proxy cannot start: it installs `SIGHUP` handlers on
  its event loop. The lock-out test needs a second loopback address (`127.0.0.2`) and runs on Linux only.
- If the proxy does not start, its console output is in `proxy-console.log` in the test's home
  directory, under pytest's temporary directory.
- mutmut does not run these tests: `[tool.mutmut]` selects the unit test directories only.

## Writing Tests

### Test File Naming
- Test files must start with `test_` or end with `_test.py`
- Test classes must start with `Test`
- Test functions must start with `test_`

### Using Fixtures
Common fixtures are defined in `conftest.py`:
- `temp_data_dir` - Temporary directory for test data
- `event_loop` - Async event loop for async tests
- `mock_api` - Mock API instance

### Example Test:
```python
def test_example(temp_data_dir):
    """Test description."""
    # Arrange
    data = {"key": "value"}

    # Act
    result = process(data)

    # Assert
    assert result == expected
```

## Coverage Reports

After running tests with coverage, open `htmlcov/index.html` to view the coverage report.

## CI/CD

Tests are automatically run on:
- Push to main branch
- Pull requests
- Before releases
