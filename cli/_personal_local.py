"""Shared local checks usable before the personal CLI initializes tradingagents."""

import hashlib
import os
import re
import stat
from pathlib import Path


def digest_bytes(data):
    return hashlib.sha256(data).hexdigest()


class PreparationError(ValueError):
    """Only local diagnostic codes may reach the CLI."""


def local_path(value):
    """Check the literal volume before the first file operation, including on Windows."""
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("absolute_local_path_required")
    if os.name == "nt":
        from ctypes import windll

        if (
            not re.fullmatch("[A-Za-z]:", path.drive)
            or windll.kernel32.GetDriveTypeW(path.anchor) != 3
        ):
            raise ValueError("fixed_local_volume_required")
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            break
        if (
            stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & 0x400
            or stat.S_ISREG(info.st_mode)
            and info.st_nlink != 1
        ):
            raise ValueError("linked_local_path")
    return path
