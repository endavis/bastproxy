# BastProxy

[![CI](https://github.com/endavis/bastproxy/actions/workflows/ci.yml/badge.svg)](https://github.com/endavis/bastproxy/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

A powerful, extensible MUD (Multi-User Dungeon) proxy built with Python 3.12+ and asyncio. BastProxy sits between your MUD client and MUD server, providing features like triggers, aliases, logging, and a rich plugin system.

## Features

- **Asynchronous Architecture**: Built on Python's asyncio for efficient handling of multiple connections
- **Plugin System**: Highly modular with hot-reload capabilities
- **Telnet Protocol Support**: GMCP, MSDP, MSSP, MCCP and MXP, each negotiated separately with the MUD and with every client ([ADR-0001](docs/decisions/0001-terminate-mud-telnet-protocols-at-the-proxy.md))
- **Event-Driven**: Comprehensive event system for plugin interaction
- **API Framework**: Centralized API registry for plugin communication
- **Command System**: Flexible command parsing and execution
- **Trigger System**: Pattern matching on MUD output
- **Multiple Clients**: Support for multiple simultaneous client connections
- **Data Tracking**: Comprehensive tracking of data flows and modifications
- **Client Plugins**: [Aliases](docs/client/aliases.md), [actions](docs/client/actions.md), [substitutes](docs/client/substitutes.md), [variables](docs/client/variables.md), [loops](docs/client/loop.md) and a [mapper](docs/client/mapper.md) that work with any client
- **Web Server**: Pages, plugin data and a web client socket served by the proxy ([Web Server](docs/web-server.md)); off by default
- **Notifications**: Plugins can send a [notification](docs/notify.md), for example to a phone through [ntfy](docs/client/ntfy.md)

## Quick Start

### Prerequisites

- Python 3.12 or newer
- uv (for dependency management) or pip

### Installation

1. **Clone the repository**:
   ```bash
   git clone https://github.com/endavis/bastproxy.git
   cd bastproxy
   ```

2. **Install dependencies**:
   ```bash
   uv sync --all-extras
   ```

   Or for development:
   ```bash
   pip install -e ".[dev]"
   ```

### Running BastProxy

`BASTPROXY_HOME` must point at an existing, writable directory. BastProxy keeps its data, plugin settings, user plugins and logs under it, and importing `bastproxy` fails without it. `.envrc` defaults it to `~/bastproxy`.

**Basic usage**:
```bash
uv run bastproxy
```

**As a module**: `python -m bastproxy` is equivalent, and works where the `uv` shim or the console script cannot run. Run it with the Python environment bastproxy is installed in; `BASTPROXY_HOME` must be set.
```bash
python -m bastproxy
```

**With options**:
```bash
uv run bastproxy --port 9999 --IPv4-address localhost
```

**Command-line options**:
- `--port` or `-p`: Port to listen on (default: 9999)
- `--IPv4-address`: IP address to bind to (default: localhost)
- `--profile` or `-pf`: Enable code profiling
- `--quiet` or `-q`: Suppress console output (logs are still written to file)
- `--no-gc-freeze`: Do not freeze startup objects out of the garbage collector (for memory debugging)

### Connecting

1. Start BastProxy with `uv run bastproxy`
2. Connect your MUD client to `localhost:9999`
3. BastProxy will prompt you to configure your MUD connection
4. Once configured, BastProxy connects to your MUD server
5. Run `#bp.core.help.topic` to see the in-proxy guides

## Configuration

Configuration files are stored in `$BASTPROXY_HOME/data/plugins/`. Each plugin maintains its own configuration.

### Core Plugins

- **clients**: Manage clients
- **colors**: Ansi/Xterm color functions
- **commands**: Parse and handle commands
- **errors**: Show and manage errors
- **events**: Handle events
- **fuzzy**: Do fuzzy matching
- **help**: Guides to using the proxy (#bp.core.help.topic)
- **log**: Handles changing and testing of logging configuration
- **mudcmds**: Queue commands to the mud
- **notify**: Send a notification through the registered backends
- **pluginm**: Manage plugins
- **proxy**: Control the proxy
- **settings**: Plugin to handle settings
- **sqldb**: Hold the SQL DB baseclass
- **ssc**: Class to save settings that should not stay in memory
- **timers**: Handle timers
- **triggers**: Handle triggers
- **utils**: Utility functions
- **watch**: Watch for specific commands from clients
- **web**: Serve web pages that plugins publish

### Client Plugins

- **actions**: Run commands when a line of MUD output matches a regex
- **aliases**: Store named aliases and expand them in client input
- **loop**: Run a line a number of times
- **mapper**: Store the map, find paths and walk them
- **ntfy**: Send notifications to a phone through ntfy
- **substitutes**: Rewrite text in MUD output before it reaches the client
- **variables**: Store named values and expand them in client input

### Web Plugins

- **layouts**: Store named web client layouts on the proxy
- **plugins**: Serve plugin settings, commands and help to the web client

## Plugin Development

User plugins go in `$BASTPROXY_HOME/plugins/<package>/<plugin>`; see the [plugin system docs](docs/claude/plugin_system.md#user-plugins).

The [Plugin Developer Guide](docs/plugin-developer-guide.md) covers the plugin file structure, metadata, the `Plugin` export, reloading, hooks and events, commands and triggers.

## Development

### Setup Development Environment

```bash
# Install with development dependencies
uv sync --all-extras

# Or through doit
uv run doit install_dev

# Install pre-commit hooks
uv run doit pre_commit_install
```

### Running Tests

```bash
# Run all tests
uv run doit code_test

# Run with coverage
uv run doit code_coverage

# Run a specific test file
uv run pytest tests/libs/test_persistentdict.py
```

### Code Quality

```bash
# Format code
uv run doit code_format

# Lint code
uv run doit code_lint

# Type checking
uv run doit code_type_check

# Run all checks
uv run doit code_check
```

If `~/bastproxy` does not exist, point `BASTPROXY_HOME` at a directory that does, for example `BASTPROXY_HOME=$PWD uv run doit code_check`.

## Project Structure

```
bastproxy/
├── src/bastproxy/       # The package (entry point: bastproxy:main)
│   ├── libs/           # Core libraries
│   │   ├── api/        # API framework
│   │   ├── asynch/     # Async helpers
│   │   ├── info/       # Info helpers
│   │   ├── net/        # Network handling
│   │   ├── plugins/    # Plugin loading system
│   │   └── records/    # Data tracking
│   └── plugins/        # Plugin directory
│       ├── _baseplugin/  # Base plugin class
│       ├── client/     # Client plugins (aliases, actions, mapper, ...)
│       ├── core/       # Core plugins
│       ├── debug/      # Debug plugins
│       ├── test/       # Test plugins
│       └── web/        # Plugins for the web client
├── tests/              # Test suite
│   ├── libs/           # Tests for libs/
│   └── plugins/        # Tests for plugins/
└── docs/               # Documentation
```

Runtime data is not stored in the repository. It lives under `$BASTPROXY_HOME`: `data/` (plugin data and logs) and `plugins/` (user plugins).

## Contributing

Contributions are welcome! Please read [CONTRIBUTING.md](CONTRIBUTING.md) for details on our code of conduct and the process for submitting pull requests. The full issue, branch, commit and PR workflow is in [.github/CONTRIBUTING.md](.github/CONTRIBUTING.md).

### Quick Contribution Guide

1. Open an issue, or pick an existing one
2. Create a branch for it (`<type>/<issue>-<short-description>`)
3. Make your changes following our [coding standards](CONTRIBUTING.md#coding-standards), with tests
4. Ensure all checks pass (`uv run doit code_check`)
5. Commit in the [conventional format](.github/CONTRIBUTING.md#commit-guidelines), naming the issue with `Addresses #N`
6. Open a pull request

## Credits

The networking code is based on:
- [telnetlib3](https://github.com/jquast/telnetlib3) - Telnet protocol implementation
- [akrios_frontend](https://github.com/bdubyapee/akrios-frontend) - MUD client frontend

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.

## Support

- **Issues**: [GitHub Issues](https://github.com/endavis/bastproxy/issues)
- **Documentation**: [docs/](docs/index.md)

## Acknowledgments

- Original BastProxy concept and design by Bast
- Community contributors and testers
- The MUD community for continued support
