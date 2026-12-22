# Project: bastproxy
# Filename: plugins/core/sqldb/__init__.py
#
# File Description: a plugin to create a sqlite3 interface
#
# By: Bast
"""this module is a sqlite3 interface.

## Using

Call `plugins.core.sqldb:database.add` from the owning plugin, with plain data. See the
[plugin developer guide](/docs/plugin-developer-guide.md#storing-data-in-sqlite).

```python
    self.mydb = self.api('plugins.core.sqldb:database.add')(
        self.plugin_id,
        'mydb',
        [{'name': 'things', 'sql': THINGS_SQL, 'keyfield': 'thing_id'}],
        version=2,
        migrations={2: 'ALTER TABLE things ADD COLUMN extra TEXT;'},
    )
```

The returned database has its tables created and its migrations applied. Its `{name}.*` APIs
and `db*` commands are registered under the owner, and it is closed when the owner unloads.
The `db*` commands act on one of the owner's databases. With one database they work as
before. With several, pass `--db <name>`, for example `dbselect --db stats select * from things`;
`dbtables` without `--db` lists them all. `baseclass.get` and subclassing `Sqldb` are deprecated.

## Behavior

- The connection opens lazily on first use, and a call after `close()` opens it again.
- Statement methods (`select`, `selectbykeyword`, `modify`, `modifymany`, `modifyscript`)
  log a failure, roll it back and raise `sqlite3.Error`.
- Each upgrade step in `version_functions` runs atomically with its `user_version` bump. A
  failed or missing step raises out of `postinit`.
- A database is backed up before an upgrade. When the backup fails, `postinit` raises
  `RuntimeError` and the file is not changed. A stored version above the code's version is
  logged as a warning and left alone.
- The sqldb plugin closes a plugin's databases when the plugin unloads.
"""

# these 4 are required
PLUGIN_NAME = "SQL DB base class"
PLUGIN_PURPOSE = "Hold the SQL DB baseclass"
PLUGIN_AUTHOR = "Bast"
PLUGIN_VERSION = 1
