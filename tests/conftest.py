"""Shared pytest fixtures for TecnoOut tests."""
from __future__ import annotations

import threading
from typing import Any
from unittest.mock import MagicMock

import pytest


class FakeSocket:
    """Deterministic in-memory stand-in for a socket used by TecnoOutClient."""

    def __init__(self, recv_chunks: list[bytes] | None = None) -> None:
        self._recv_chunks: list[bytes] = list(recv_chunks or [])
        self.sent: bytearray = bytearray()
        self.closed: bool = False
        self.timeout: float | None = None

    def sendall(self, data: bytes) -> None:
        if self.closed:
            raise OSError("socket closed")
        self.sent.extend(data)

    def recv(self, bufsize: int) -> bytes:
        if self.closed:
            return b""
        if not self._recv_chunks:
            return b""
        chunk = self._recv_chunks.pop(0)
        if len(chunk) <= bufsize:
            return chunk
        self._recv_chunks.insert(0, chunk[bufsize:])
        return chunk[:bufsize]

    def settimeout(self, value: float | None) -> None:
        self.timeout = value

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def fake_socket_factory():
    """Factory that builds a FakeSocket preloaded with given recv chunks."""

    def _make(recv_chunks: list[bytes] | None = None) -> FakeSocket:
        return FakeSocket(recv_chunks=recv_chunks)

    return _make


@pytest.fixture
def identity_cipher():
    """Cipher that returns input unchanged, useful for bypassing AES in tests."""
    cipher = MagicMock()
    cipher.encrypt.side_effect = lambda b: b
    cipher.decrypt.side_effect = lambda b: b
    return cipher
