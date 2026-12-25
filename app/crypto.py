"""Encryption at rest for user content (AES-256-GCM).

The key comes from DATA_KEY, or from SECRET_KEY if that is not set, and never enters the database. A copy of the
database alone is unreadable. This is not end-to-end encryption: the running server holds the key, because it has to
read content to extract dates, search and send reminders.
"""
import base64
import json
import os
from functools import lru_cache

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import LargeBinary, Text
from sqlalchemy.types import TypeDecorator

from .config import get_settings


@lru_cache(maxsize=4)
def _cipher(secret: str) -> AESGCM:
    return AESGCM(HKDF(algorithm=SHA256(), length=32, salt=b"docusense-content-v1", info=b"content").derive(secret.encode()))


def seal(data: bytes, column: str) -> bytes:
    """`column` is authenticated too, so a value cannot be moved to another column unnoticed."""
    nonce = os.urandom(12)
    return nonce + _cipher(get_settings().data_secret).encrypt(nonce, data, column.encode())


def unseal(data: bytes, column: str) -> bytes:
    return _cipher(get_settings().data_secret).decrypt(data[:12], data[12:], column.encode())


def seal_text(value: str, column: str) -> str:
    return base64.b64encode(seal(value.encode(), column)).decode()


def unseal_text(value: str, column: str) -> str:
    return unseal(base64.b64decode(value), column).decode()


class EncryptedText(TypeDecorator):
    impl = Text
    cache_ok = True

    def __init__(self, column: str) -> None:
        super().__init__()
        self.column = column

    def process_bind_param(self, value, dialect):
        return None if value is None else seal_text(value, self.column)

    def process_result_value(self, value, dialect):
        return None if value is None else unseal_text(value, self.column)


class EncryptedJSON(EncryptedText):
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return None if value is None else seal_text(json.dumps(value, ensure_ascii=False), self.column)

    def process_result_value(self, value, dialect):
        return None if value is None else json.loads(unseal_text(value, self.column))


class EncryptedBytes(TypeDecorator):
    impl = LargeBinary
    cache_ok = True

    def __init__(self, column: str) -> None:
        super().__init__()
        self.column = column

    def process_bind_param(self, value, dialect):
        return None if value is None else seal(value, self.column)

    def process_result_value(self, value, dialect):
        return None if value is None else unseal(bytes(value), self.column)
