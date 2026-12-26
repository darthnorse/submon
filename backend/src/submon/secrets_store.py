"""Credentials that are stored encrypted, and the key for them.

A column of type `Encrypted` is the only place that encrypts. The key is in a file beside the database, or
where the owner put it, and never in the database or its backups.
"""

import errno
import os
import secrets
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import ClauseElement, Dialect, Engine, LargeBinary, TypeDecorator
from sqlalchemy.sql.operators import OperatorType

from submon.config import Config

KEY_LENGTH = 32
_NONCE_LENGTH = 12
_VERSION = b"\x01"
"""AES-256-GCM: this mark, the nonce, and the encrypted value with its tag."""


class KeyUnusable(Exception):
    """The message can be shown to the owner."""


class Vault:
    """Encrypts and decrypts with one key."""

    def __init__(self, key: bytes) -> None:
        if len(key) != KEY_LENGTH:
            raise ValueError(f"a key has {KEY_LENGTH} bytes")
        self._cipher = AESGCM(key)

    def seal(self, value: str, purpose: str) -> bytes:
        nonce = secrets.token_bytes(_NONCE_LENGTH)
        return _VERSION + nonce + self._cipher.encrypt(nonce, value.encode(), _bound_to(purpose))

    def reveal(self, stored: object, purpose: str) -> str | None:
        """None for all that `seal` did not make with this key for this purpose."""
        if not isinstance(stored, bytes) or not stored.startswith(_VERSION):
            return None
        sealed = stored[len(_VERSION) :]
        nonce, content = sealed[:_NONCE_LENGTH], sealed[_NONCE_LENGTH:]
        try:
            return self._cipher.decrypt(nonce, content, _bound_to(purpose)).decode()
        except InvalidTag, ValueError:
            return None


def _bound_to(purpose: str) -> bytes:
    return _VERSION + purpose.encode()


class _AsStored(LargeBinary):
    """SQLAlchemy's own type fails for a text, which a damaged or older database may have."""

    def result_processor(self, dialect: Dialect, coltype: object) -> None:
        return None


class Encrypted(TypeDecorator[str]):
    """A credential. It reads as None when it cannot be decrypted; a new one can then be stored.

    `purpose` is part of what is encrypted, so it must be another one for each column and never change.
    """

    impl = _AsStored
    cache_ok = True

    class comparator_factory(TypeDecorator.Comparator[str]):
        def operate(self, op: OperatorType, *other: Any, **options: Any) -> Any:
            # SQLAlchemy compares columns with each other to find them in its own mappings.
            if not all(isinstance(each, ClauseElement) for each in other):
                raise TypeError(
                    "Encrypted values cannot be compared in a statement: equal ones differ there."
                )
            return super().operate(op, *other, **options)

    def __init__(self, purpose: str) -> None:
        super().__init__()
        self.purpose = purpose

    def process_bind_param(self, value: str | None, dialect: Dialect) -> bytes | None:
        return None if value is None else _vault_of(dialect).seal(value, self.purpose)

    def process_result_value(self, value: object, dialect: Dialect) -> str | None:
        return _vault_of(dialect).reveal(value, self.purpose)


def give_vault(engine: Engine, vault: Vault) -> None:
    # Of all that belongs to one engine, only the dialect is passed to a column's type.
    engine.dialect.submon_vault = vault  # type: ignore[attr-defined]


def _vault_of(dialect: Dialect) -> Vault:
    vault: Vault | None = getattr(dialect, "submon_vault", None)
    if vault is None:
        raise RuntimeError("the database was opened without the key for its credentials")
    return vault


def prepare_key(config: Config) -> None:
    """Makes the key at the first start. Raises KeyUnusable when there is one that cannot be used.

    Only one process at a time may do this."""
    if config.key_file is None:
        path = config.key_path
        try:
            path.lstat()
        except FileNotFoundError:
            _make_key(path)
        except OSError as error:
            raise _unreadable(config, error) from error
        else:
            if path.is_file() and path.stat().st_mode & 0o077:
                _make_private(path)
    read_key(config)


def read_key(config: Config) -> bytes:
    try:
        with config.key_path.open("rb") as file:
            key = file.read(KEY_LENGTH + 1)
    except OSError as error:
        raise _unreadable(config, error) from error
    if len(key) != KEY_LENGTH:
        raise KeyUnusable(
            f"{_name(config)} is not a key: it must have exactly {KEY_LENGTH} bytes. It was not changed. "
            f"{_way_out(config)}"
        )
    return key


def _make_key(path: Path) -> None:
    # Under its own name only when it is complete: a part of a key would stop every later start.
    partial = path.with_name(f"{path.name}.partial")
    try:
        partial.unlink(missing_ok=True)
        try:
            with os.fdopen(os.open(partial, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
                file.write(secrets.token_bytes(KEY_LENGTH))
                file.flush()
                os.fsync(file.fileno())
            partial.replace(path)
        finally:
            partial.unlink(missing_ok=True)
        folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(folder)
        except OSError as error:
            # Some file systems, such as unRAID's user shares, cannot do this for a folder.
            if error.errno not in (errno.EINVAL, errno.ENOTSUP):
                raise
        finally:
            os.close(folder)
    except OSError as error:
        raise KeyUnusable(f"Cannot make the key file {path}: {error.strerror}.") from error


def _make_private(path: Path) -> None:
    try:
        path.chmod(0o600)
    except OSError as error:
        raise KeyUnusable(
            f"The key file {path} can be read by others, and that could not be changed: {error.strerror}. "
            f"Check its owner and permissions."
        ) from error


def _unreadable(config: Config, error: OSError) -> KeyUnusable:
    return KeyUnusable(f"{_name(config)} cannot be read: {error.strerror}. {_way_out(config)}")


def _name(config: Config) -> str:
    # Whoever opens the page sees this, so it does not say where the owner keeps the file.
    return "The file named by SUBMON_KEY_FILE" if config.key_file else f"The key file {config.key_path}"


def _way_out(config: Config) -> str:
    if config.key_file:
        return "Put the right file there."
    return "Put the right file back, or move it away and sign in to the media server again."
