"""Unit tests for TecnoOutClient."""
from __future__ import annotations

import pytest
from unittest.mock import MagicMock, patch

from custom_components.ha_tecnout.tecnout.tecnout_client import TecnoOutClient


def _make_client(**overrides) -> TecnoOutClient:
    """Build a client instance without connecting. Overrides let tests tweak ctor args."""
    kwargs = dict(
        host="127.0.0.1",
        port=4000,
        user_code=123456,
        passphrase="secret",
        legacy=False,
        watchdog_interval=None,
    )
    kwargs.update(overrides)
    return TecnoOutClient(**kwargs)


class TestCrc16:
    def test_empty_message_has_known_crc(self):
        client = _make_client()
        assert client._calculate_crc16(b"") == b"\xff\xff"

    def test_crc_matches_modbus_example(self):
        client = _make_client()
        # 0x02 STX alone with modbus CRC (poly 0xA001, init 0xFFFF) → 0x813E little-endian
        assert client._calculate_crc16(b"\x02") == b"\x3e\x81"

    def test_crc_returns_two_bytes(self):
        client = _make_client()
        assert len(client._calculate_crc16(b"hello world")) == 2


class TestBcdUserCode:
    def test_six_digit_code(self):
        client = _make_client(user_code=123456)
        # Digits in each byte are inverted: 12 -> 0x21, 34 -> 0x43, 56 -> 0x65
        assert client._bcd_user_code == b"\x21\x43\x65"

    def test_short_code_padded_with_zeros(self):
        client = _make_client(user_code=12)
        # "12" padded to "120000" -> bytes 0x21, 0x00, 0x00
        assert client._bcd_user_code == b"\x21\x00\x00"

    def test_zero_code(self):
        client = _make_client(user_code=0)
        assert client._bcd_user_code == b"\x00\x00\x00"

    def test_rejects_negative(self):
        with pytest.raises(ValueError):
            _make_client(user_code=-1)

    def test_rejects_too_large(self):
        with pytest.raises(ValueError):
            _make_client(user_code=1_000_000)


class TestFormatPassphraseAscii:
    def test_short_passphrase_padded_to_16_bytes(self):
        client = _make_client(passphrase="abc")
        assert client._passphrase_bytes == b"abc" + b"\x00" * 13

    def test_long_passphrase_truncated(self):
        client = _make_client(passphrase="a" * 32)
        assert client._passphrase_bytes == b"a" * 16

    def test_empty_passphrase_is_all_zeros(self):
        client = _make_client(passphrase="")
        assert client._passphrase_bytes == b"\x00" * 16


class TestCloseDoesNotSwallowKeyboardInterrupt:
    def test_keyboard_interrupt_propagates_from_socket_close(self):
        client = _make_client()
        mock_sock = MagicMock()
        mock_sock.close.side_effect = KeyboardInterrupt()
        client._sock = mock_sock

        with pytest.raises(KeyboardInterrupt):
            client.close()

    def test_oserror_from_socket_close_is_swallowed(self):
        client = _make_client()
        mock_sock = MagicMock()
        mock_sock.close.side_effect = OSError("broken pipe")
        client._sock = mock_sock

        # Should not raise — we tolerate network teardown errors
        client.close()
        assert client._sock is None


class TestCloseKeepsStopEventSet:
    def test_stop_event_remains_set_after_close(self):
        client = _make_client(watchdog_interval=1.0)
        # Simulate a connection already established
        client._sock = MagicMock()

        client.close()

        # After close, the stop event must remain set so any still-running
        # watchdog iteration exits promptly.
        assert client._watchdog_stop_event.is_set()

    def test_connect_clears_stop_event_before_new_watchdog(self):
        client = _make_client(watchdog_interval=1.0)
        client._watchdog_stop_event.set()  # Simulate prior close

        with patch("socket.create_connection") as mock_conn:
            mock_conn.return_value = MagicMock()
            with patch.object(client, "_init_encryption"):
                client.connect()

        assert not client._watchdog_stop_event.is_set()
        client.close()  # cleanup thread


class TestReconnectTimeout:
    def test_internal_reconnect_uses_same_timeout_as_connect(self):
        client = _make_client()
        client._sock = MagicMock()

        with patch("socket.create_connection") as mock_conn:
            mock_conn.return_value = MagicMock()
            with patch.object(client, "_init_encryption"):
                client._internal_reconnect()

        # Verify connection was attempted with generous (>=10s) timeout
        _, kwargs = mock_conn.call_args
        assert kwargs.get("timeout", 0) >= 10.0, (
            f"Reconnect timeout too low: {kwargs.get('timeout')}"
        )


class TestEncryptionCleanupOnFailure:
    def test_connect_cleans_up_socket_when_encryption_init_fails(self):
        client = _make_client()
        mock_sock = MagicMock()

        with patch("socket.create_connection", return_value=mock_sock):
            with patch.object(
                client, "_init_encryption", side_effect=RuntimeError("boom")
            ):
                with pytest.raises(RuntimeError):
                    client.connect()

        assert client._sock is None
        mock_sock.close.assert_called_once()

    def test_internal_reconnect_cleans_up_socket_when_encryption_init_fails(self):
        client = _make_client()
        client._sock = MagicMock()
        new_mock_sock = MagicMock()

        with patch("socket.create_connection", return_value=new_mock_sock):
            with patch.object(
                client, "_init_encryption", side_effect=RuntimeError("boom")
            ):
                with pytest.raises(RuntimeError):
                    client._internal_reconnect()

        assert client._sock is None
        new_mock_sock.close.assert_called_once()


class TestPassphraseByteLength:
    def test_ascii_passphrase_padded_correctly(self):
        client = _make_client(passphrase="abc")
        # Must be exactly 16 bytes when encoded for AES
        assert len(client._passphrase_bytes) == 16
        assert client._passphrase_bytes.startswith(b"abc")

    def test_multibyte_passphrase_does_not_exceed_16_bytes(self):
        # "é" encodes to 2 bytes in UTF-8, so 10 "é" = 20 bytes pre-truncation
        client = _make_client(passphrase="é" * 10)
        assert len(client._passphrase_bytes) == 16

    def test_multibyte_passphrase_truncated_on_byte_boundary(self):
        # If truncation splits a multi-byte char, encoding should still yield
        # valid 16-byte key; truncation may drop the partial char.
        client = _make_client(passphrase="aéaéaéaéaéaéaéaéaé")  # mix
        assert len(client._passphrase_bytes) == 16

    def test_short_multibyte_passphrase_padded(self):
        client = _make_client(passphrase="é")  # 2 bytes
        assert len(client._passphrase_bytes) == 16
        assert client._passphrase_bytes.startswith("é".encode("utf-8"))
        # Remaining bytes are NUL padding
        assert client._passphrase_bytes[2:] == b"\x00" * 14


class TestRecvTimeout:
    def test_connect_sets_finite_recv_timeout_on_socket(self):
        client = _make_client()
        mock_sock = MagicMock()
        with patch("socket.create_connection", return_value=mock_sock):
            with patch.object(client, "_init_encryption"):
                client.connect()

        # After connect, recv timeout must be set to a finite positive value,
        # NOT None (which would mean blocking-forever).
        timeout_calls = [c.args for c in mock_sock.settimeout.call_args_list]
        # Last settimeout call decides the steady-state timeout.
        last_timeout = timeout_calls[-1][0]
        assert last_timeout is not None
        assert last_timeout > 0

    def test_receive_response_translates_socket_timeout_to_connection_error(self):
        import socket as _socket
        client = _make_client()
        mock_sock = MagicMock()
        mock_sock.recv.side_effect = _socket.timeout("timed out")
        client._sock = mock_sock
        client._aes_cipher_response = MagicMock()

        with pytest.raises(ConnectionError):
            client._receive_response()


class TestRecvExact:
    """Verifies that partial TCP reads are reassembled into complete messages."""

    def _build_plaintext_response(self, payload: bytes) -> bytes:
        """Build an unencrypted TecnoOut ACK response around the given payload."""
        # STX + user_code(3) + ACK(0x06) + length + payload + CRC(2)
        body = bytes([0x02, 0, 0, 0, 0x06, len(payload)]) + payload + b"\xAB\xCD"
        # Pad up to next multiple of 16 for CFB-128 alignment
        pad = (-len(body)) % 16
        return body + b"\x00" * pad

    def test_receive_response_reassembles_split_chunks(self, identity_cipher):
        from tests.conftest import FakeSocket
        payload = b"hello"
        full = self._build_plaintext_response(payload)
        # Split the full response into 1-byte chunks to stress the reassembly loop
        chunks = [bytes([b]) for b in full]

        client = _make_client()
        client._sock = FakeSocket(recv_chunks=chunks)
        client._aes_cipher_response = identity_cipher

        # Override CRC verification (our fake CRC is not a real Modbus CRC)
        with patch.object(client, "_verify_crc16"):
            result = client._receive_response()

        assert result == payload

    def test_receive_response_raises_on_closed_connection(self, identity_cipher):
        from tests.conftest import FakeSocket
        client = _make_client()
        client._sock = FakeSocket(recv_chunks=[])
        client._aes_cipher_response = identity_cipher

        with pytest.raises(ConnectionError):
            client._receive_response()


class TestLogTransactionAtomicity:
    def test_get_log_acquires_transaction_lock(self):
        client = _make_client()
        # Replace send_command with a spy that records lock state on each call
        lock_states: list[bool] = []

        def fake_send_command(cmd, data=b""):
            lock_states.append(client._transaction_lock._is_owned())  # type: ignore[attr-defined]
            return b"" if cmd == 0x06 else b"log_entry_bytes"

        with patch.object(client, "send_command", side_effect=fake_send_command):
            client.get_log(1)

        # Both commands must run while the transaction lock is held by current thread
        assert all(lock_states), f"lock not held for all sub-commands: {lock_states}"

    def test_get_latest_logs_holds_lock_across_all_reads(self):
        client = _make_client()
        lock_states: list[bool] = []

        def fake_send_command(cmd, data=b""):
            lock_states.append(client._transaction_lock._is_owned())  # type: ignore[attr-defined]
            return b"" if cmd == 0x06 else b"L"

        with patch.object(client, "send_command", side_effect=fake_send_command):
            client.get_latest_logs(3)

        # 1 "enable" + 3 "read" = 4 sub-calls, all under the lock
        assert len(lock_states) == 4
        assert all(lock_states)


class TestPaginatedFetch:
    """Regression tests ensuring refactored paginated fetchers keep the same behavior."""

    def test_get_zones_description_requests_expected_chunks(self):
        import struct
        client = _make_client()
        calls: list[tuple[int, int]] = []

        def fake_send(cmd, data):
            zone_from, zone_to = struct.unpack("HH", data)
            calls.append((zone_from, zone_to))
            return b"\x00" * 30 * (zone_to - zone_from + 1)

        with patch.object(client, "send_command", side_effect=fake_send):
            result = client.get_zones_description(zones_count=20)

        # With chunk=8, 20 zones split as 1-8, 9-16, 17-20
        assert calls == [(1, 8), (9, 16), (17, 20)]
        assert len(result) == 20
