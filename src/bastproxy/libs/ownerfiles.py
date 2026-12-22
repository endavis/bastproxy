# Project: bastproxy
# Filename: libs/ownerfiles.py
#
# File Description: create directories and files only their owner can use
#
# By: Bast
"""Create directories with mode 0700 and empty files with mode 0600 from the start.

``Path.mkdir(mode=...)`` is masked by the umask and does not apply to the parents it creates,
and a file made by ``open`` gets the default mode until a later ``chmod``. These helpers set the
mode exactly, on every level or file they create, and change nothing that already exists.
"""

# Standard Library
import os
from pathlib import Path

DIR_MODE = 0o700
FILE_MODE = 0o600


def make_owner_dir(path: Path) -> None:
    """Create ``path`` and any missing parents with mode 0700.

    Only the directories this call creates are changed; a directory that already exists keeps
    its mode.

    Args:
        path: The directory to create.

    """
    missing = [p for p in (path, *path.parents) if not p.exists()]
    path.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)
    for created in reversed(missing):
        # mkdir's mode is masked by the umask, so set it exactly
        if created.is_dir():
            created.chmod(DIR_MODE)


def touch_owner_file(path: Path) -> None:
    """Create ``path`` empty with mode 0600 when it does not exist.

    An existing file is left as it is, content and mode. The mode is set on the open file, so
    the file is never wider than 0600, whatever the umask.

    Args:
        path: The file to create.

    """
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE)
    except FileExistsError:
        return
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, FILE_MODE)
    finally:
        os.close(descriptor)
