"""Shared pytest fixtures for TecnoOut tests."""
from __future__ import annotations

import sys
import threading
from typing import Any
from unittest.mock import MagicMock

import pytest

# ---------------------------------------------------------------------------
# Stub out homeassistant so pure-module tests can import custom_components.*
# without a full HA installation.  We inject these before any test collection
# so the package-level __init__ imports don't fail.
# ---------------------------------------------------------------------------
_HA_STUB_MODULES = [
    "homeassistant",
    "homeassistant.const",
    "homeassistant.core",
    "homeassistant.config_entries",
    "homeassistant.exceptions",
    "homeassistant.helpers",
    "homeassistant.helpers.config_validation",
    "homeassistant.helpers.entity",
    "homeassistant.helpers.update_coordinator",
    "homeassistant.helpers.device_registry",
    "homeassistant.helpers.entity_platform",
    "homeassistant.components",
    "homeassistant.components.alarm_control_panel",
    "homeassistant.components.binary_sensor",
    "homeassistant.components.switch",
]
for _mod_name in _HA_STUB_MODULES:
    if _mod_name not in sys.modules:
        sys.modules[_mod_name] = MagicMock()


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
