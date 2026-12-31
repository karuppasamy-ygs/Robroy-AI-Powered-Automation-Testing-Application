"""Encrypts the admin logins before they are written to disk.

Encryption = the file is unreadable without a second file, the key. The key is kept outside the
project folder, so a copy, a backup or an accidental commit of the project does not reveal any login.
"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .settings import settings


@lru_cache(maxsize=4)
def _cipher(key_file: Path) -> Fernet:
    if not key_file.exists():
        key_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(Fernet.generate_key())
    elif key_file.stat().st_mode & 0o077:
        key_file.chmod(0o600)  # nobody but the server user may read the key
    return Fernet(key_file.read_bytes().strip())


def lock(username: str, password: str) -> str:
    return _cipher(settings.key_file).encrypt(json.dumps([username, password]).encode()).decode()


def unlock(token: str) -> tuple[str, str]:
    """('', '') when the key does not fit: the login then has to be entered again."""
    try:
        username, password = json.loads(_cipher(settings.key_file).decrypt(token.encode()))
        return username, password
    except (InvalidToken, ValueError):
        return "", ""
