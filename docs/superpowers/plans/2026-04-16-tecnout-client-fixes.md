# TecnoOut Client Fixes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Risolvere tutti i problemi critici, importanti e minori identificati nella revisione di `custom_components/ha_tecnout/tecnout/tecnout_client.py`, introducendo al contempo una base di test unitari (attualmente assente) per validare le correzioni e prevenire regressioni.

**Architecture:** Le modifiche restano confinate nel file `tecnout_client.py` (e nella sua suite di test che verrà creata ex-novo). Nessun cambio di interfaccia pubblica della classe `TecnoOutClient`, così i chiamanti in `coordinator.py` e `config_flow.py` non richiedono modifiche. I fix riguardano: thread-safety del watchdog, robustezza del protocollo di rete (timeout, recv parziali, encoding passphrase), corretta gestione delle risorse, e piccole pulizie (commenti, except troppo ampi, duplicazioni).

**Tech Stack:** Python 3.11+, pycryptodome (AES-CFB), `socket`/`threading` stdlib, pydantic (solo nelle entities, non toccato). Test: `pytest` + `pytest-cov` (già in `requirements.txt`), con `unittest.mock` per mockare socket e thread.

---

## File Structure

**File modificati:**
- `custom_components/ha_tecnout/tecnout/tecnout_client.py` — tutte le correzioni al client

**File creati:**
- `tests/__init__.py` — marker package test radice
- `tests/conftest.py` — fixtures pytest condivise (mock socket, cipher fittizio, client costruito senza side effect)
- `tests/tecnout/__init__.py` — marker package test `tecnout`
- `tests/tecnout/test_tecnout_client.py` — suite unit test completa per `TecnoOutClient`

**Motivazione decomposizione:** tutta la logica di rete/crypto/thread vive in un solo modulo, quindi ha senso tenere un solo file di test dedicato allo stesso modulo. Le fixtures comuni vanno in `conftest.py` per riuso.

---

## Task 1: Scaffolding dell'infrastruttura di test

**Files:**
- Create: `tests/__init__.py`
- Create: `tests/tecnout/__init__.py`
- Create: `tests/conftest.py`

- [ ] **Step 1.1: Creare il package root dei test**

File `tests/__init__.py`:

```python
```

(file vuoto, marker package)

- [ ] **Step 1.2: Creare il sub-package per i test del client**

File `tests/tecnout/__init__.py`:

```python
```

(file vuoto, marker package)

- [ ] **Step 1.3: Creare `conftest.py` con le fixture condivise**

File `tests/conftest.py`:

```python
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
```

- [ ] **Step 1.4: Verificare che pytest riconosca la struttura**

Run: `cd /Users/alessandrocurti/HAProjects/ha-tecnout && python -m pytest tests/ --collect-only -q`

Expected: zero errori di collection, nessun test trovato ancora (o un warning di no tests). Il comando deve terminare con exit code 5 (no tests collected) oppure 0, non con errori di import.

- [ ] **Step 1.5: Commit**

```bash
git add tests/__init__.py tests/tecnout/__init__.py tests/conftest.py
git commit -m "Add test scaffolding for TecnoOut client with shared fixtures"
```

---

## Task 2: Test delle funzioni pure esistenti (baseline)

**Files:**
- Create: `tests/tecnout/test_tecnout_client.py`

Scopo: fissare il comportamento attuale delle funzioni pure prima di toccare il codice, così da accorgerci di eventuali regressioni nei task successivi.

- [ ] **Step 2.1: Scrivere i test baseline per CRC16, BCD user code, format passphrase**

File `tests/tecnout/test_tecnout_client.py`:

```python
"""Unit tests for TecnoOutClient."""
from __future__ import annotations

import pytest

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
        # 0x02 STX alone with modbus CRC
        assert client._calculate_crc16(b"\x02") == b"\x41\x12"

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


class TestFormatPassphrase:
    def test_short_passphrase_padded_to_16_chars(self):
        client = _make_client(passphrase="abc")
        assert client._passphrase == "abc" + "\x00" * 13

    def test_long_passphrase_truncated(self):
        client = _make_client(passphrase="a" * 32)
        assert client._passphrase == "a" * 16

    def test_empty_passphrase_is_all_zeros(self):
        client = _make_client(passphrase="")
        assert client._passphrase == "\x00" * 16
```

- [ ] **Step 2.2: Eseguire i test e verificarne il passaggio**

Run: `cd /Users/alessandrocurti/HAProjects/ha-tecnout && python -m pytest tests/tecnout/test_tecnout_client.py -v`

Expected: tutti i test passano (verde). Se un test fallisce, significa che la comprensione del comportamento corrente è sbagliata — correggere il test prima di procedere.

- [ ] **Step 2.3: Commit**

```bash
git add tests/tecnout/test_tecnout_client.py
git commit -m "Add baseline unit tests for CRC16, BCD code, and passphrase formatting"
```

---

## Task 3: Fix docstring errato in `set_program` (issue #8)

**Files:**
- Modify: `custom_components/ha_tecnout/tecnout/tecnout_client.py:396-405`

Motivazione: fix banale, nessun test richiesto — è solo un commento sbagliato (`prg_id` → `prg_idx`).

- [ ] **Step 3.1: Correggere il docstring**

In `custom_components/ha_tecnout/tecnout/tecnout_client.py`, sostituire:

```python
    def set_program(self, prg_idx: int, prg_status: SetProgramStatusEnum):
        """
        Set the status of a program.

        :param prg_id: The program ID.
        :param prg_status: The status to set.
        :return: The response from the control panel.
        """
        command = 0x10
        return self.send_command(command, struct.pack("HB", prg_idx, prg_status.value))
```

con:

```python
    def set_program(self, prg_idx: int, prg_status: SetProgramStatusEnum):
        """
        Set the status of a program.

        :param prg_idx: The program index.
        :param prg_status: The status to set.
        :return: The response from the control panel.
        """
        command = 0x10
        return self.send_command(command, struct.pack("HB", prg_idx, prg_status.value))
```

- [ ] **Step 3.2: Commit**

```bash
git add custom_components/ha_tecnout/tecnout/tecnout_client.py
git commit -m "Fix wrong parameter name in set_program docstring"
```

---

## Task 4: Fix bare `except` clauses (issue #5)

**Files:**
- Modify: `custom_components/ha_tecnout/tecnout/tecnout_client.py:229-232`
- Modify: `custom_components/ha_tecnout/tecnout/tecnout_client.py:468-471`

Motivazione: `except:` nudo cattura `KeyboardInterrupt` e `SystemExit`, impedendo una terminazione pulita del processo. Sostituire con `except OSError:` che copre tutti gli errori plausibili di `socket.close()`.

- [ ] **Step 4.1: Scrivere il test che verifica che `KeyboardInterrupt` NON sia silenziato in `close()`**

Aggiungere nella classe di test esistente in `tests/tecnout/test_tecnout_client.py`:

```python
from unittest.mock import MagicMock, patch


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
```

- [ ] **Step 4.2: Eseguire i test e verificare che il primo fallisca**

Run: `python -m pytest tests/tecnout/test_tecnout_client.py::TestCloseDoesNotSwallowKeyboardInterrupt -v`

Expected: `test_keyboard_interrupt_propagates_from_socket_close` FALLISCE perché il `except:` corrente cattura anche `KeyboardInterrupt`.

- [ ] **Step 4.3: Correggere `_internal_reconnect` (righe 229-232)**

In `custom_components/ha_tecnout/tecnout/tecnout_client.py`, sostituire:

```python
            if self._sock:
                try:
                    self._sock.close()
                except:
                    pass  # Ignore errors when closing broken socket
                self._sock = None
```

con:

```python
            if self._sock:
                try:
                    self._sock.close()
                except OSError:
                    pass  # Ignore errors when closing broken socket
                self._sock = None
```

- [ ] **Step 4.4: Correggere `close()` (righe 468-471)**

In `custom_components/ha_tecnout/tecnout/tecnout_client.py`, sostituire:

```python
        with self._lock:
            if self._sock:
                try:
                    self._sock.close()
                except:
                    pass  # Ignore errors when closing broken socket
                self._sock = None
                self._aes_cipher = None
                self._aes_cipher_response = None
```

con:

```python
        with self._lock:
            if self._sock:
                try:
                    self._sock.close()
                except OSError:
                    pass  # Ignore errors when closing broken socket
                self._sock = None
                self._aes_cipher = None
                self._aes_cipher_response = None
```

- [ ] **Step 4.5: Eseguire i test e verificare che tutti passino**

Run: `python -m pytest tests/tecnout/test_tecnout_client.py -v`

Expected: tutti verdi, incluso `test_keyboard_interrupt_propagates_from_socket_close`.

- [ ] **Step 4.6: Commit**

```bash
git add custom_components/ha_tecnout/tecnout/tecnout_client.py tests/tecnout/test_tecnout_client.py
git commit -m "Narrow bare except to OSError in socket cleanup paths"
```

---

## Task 5: Fix reset ridondante di `_watchdog_stop_event` in `close()` (issue #6)

**Files:**
- Modify: `custom_components/ha_tecnout/tecnout/tecnout_client.py:448-477`

Motivazione: la `close()` attualmente chiama `_watchdog_stop_event.set()` all'inizio e `.clear()` alla fine. Il `clear()` finale è pericoloso: se il thread watchdog non ha ancora processato il `set()` quando arriva il `clear()`, non si accorge dello stop. Il reset corretto del flag va fatto in `connect()` prima di avviare un nuovo thread — ed è già lì (riga 192).

- [ ] **Step 5.1: Scrivere il test che verifica che il flag resta set dopo close()**

Aggiungere a `tests/tecnout/test_tecnout_client.py`:

```python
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
```

- [ ] **Step 5.2: Eseguire i test e verificare il fallimento del primo**

Run: `python -m pytest tests/tecnout/test_tecnout_client.py::TestCloseKeepsStopEventSet -v`

Expected: `test_stop_event_remains_set_after_close` FALLISCE perché il codice corrente chiama `.clear()` alla fine di `close()`.

- [ ] **Step 5.3: Rimuovere il reset ridondante**

In `custom_components/ha_tecnout/tecnout/tecnout_client.py`, eliminare le righe finali di `close()`:

```python
        with self._lock:
            if self._sock:
                try:
                    self._sock.close()
                except OSError:
                    pass  # Ignore errors when closing broken socket
                self._sock = None
                self._aes_cipher = None
                self._aes_cipher_response = None
                
        # Reset watchdog event for potential reconnections
        self._watchdog_stop_event.clear()
```

Diventa:

```python
        with self._lock:
            if self._sock:
                try:
                    self._sock.close()
                except OSError:
                    pass  # Ignore errors when closing broken socket
                self._sock = None
                self._aes_cipher = None
                self._aes_cipher_response = None
```

- [ ] **Step 5.4: Eseguire tutti i test**

Run: `python -m pytest tests/tecnout/test_tecnout_client.py -v`

Expected: tutti verdi.

- [ ] **Step 5.5: Commit**

```bash
git add custom_components/ha_tecnout/tecnout/tecnout_client.py tests/tecnout/test_tecnout_client.py
git commit -m "Stop resetting watchdog event in close() to avoid zombie keep-alives"
```

---

## Task 6: Rimuovere assegnazione ridondante di `_watchdog_thread` in `connect()` (issue #11)

**Files:**
- Modify: `custom_components/ha_tecnout/tecnout/tecnout_client.py:186-194`

Motivazione: il blocco `if self._watchdog_thread: self._watchdog_thread = None` è no-op, perché subito dopo la variabile viene comunque riassegnata al nuovo `Thread(...)`.

- [ ] **Step 6.1: Semplificare il blocco `connect()`**

In `custom_components/ha_tecnout/tecnout/tecnout_client.py`, sostituire:

```python
            # Start watchdog thread if interval is configured and thread doesn't exist
            if (self._watchdog_interval is not None and 
                (self._watchdog_thread is None or not self._watchdog_thread.is_alive())):
                # Make sure any old thread is cleaned up
                if self._watchdog_thread:
                    self._watchdog_thread = None
                # Reset the stop event before starting new thread
                self._watchdog_stop_event.clear()
                self._watchdog_thread = threading.Thread(target=self._watchdog_loop, daemon=True)
                self._watchdog_thread.start()
```

con:

```python
            # Start watchdog thread if interval is configured and no thread is alive
            if (self._watchdog_interval is not None and
                (self._watchdog_thread is None or not self._watchdog_thread.is_alive())):
                self._watchdog_stop_event.clear()
                self._watchdog_thread = threading.Thread(target=self._watchdog_loop, daemon=True)
                self._watchdog_thread.start()
```

- [ ] **Step 6.2: Eseguire i test per verificare nessuna regressione**

Run: `python -m pytest tests/tecnout/test_tecnout_client.py -v`

Expected: tutti verdi (inclusi i due test di Task 5).

- [ ] **Step 6.3: Commit**

```bash
git add custom_components/ha_tecnout/tecnout/tecnout_client.py
git commit -m "Remove redundant watchdog thread nil-assignment in connect()"
```

---

## Task 7: Allineare il timeout di `_internal_reconnect` a quello di `connect` (issue #4)

**Files:**
- Modify: `custom_components/ha_tecnout/tecnout/tecnout_client.py:238`

Motivazione: `_internal_reconnect` usa `timeout=0.5`s, troppo breve per reti LAN/WAN reali; fa fallire la riconnessione automatica del watchdog. Usare lo stesso valore di `connect()` (10s), estratto in costante.

- [ ] **Step 7.1: Scrivere il test che verifica l'uso del timeout corretto**

Aggiungere a `tests/tecnout/test_tecnout_client.py`:

```python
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
```

- [ ] **Step 7.2: Eseguire e verificare il fallimento**

Run: `python -m pytest tests/tecnout/test_tecnout_client.py::TestReconnectTimeout -v`

Expected: FALLISCE con `assert 0.5 >= 10.0`.

- [ ] **Step 7.3: Introdurre costante di timeout e usarla in entrambi i metodi**

In `custom_components/ha_tecnout/tecnout/tecnout_client.py`, aggiungere dopo gli import:

```python
_LOGGER = logging.getLogger(__name__)

_CONNECT_TIMEOUT_SECONDS = 10.0
```

Nel metodo `connect()`, sostituire:

```python
            self._sock = socket.create_connection((self.host, self.port), timeout=10.0)
```

con:

```python
            self._sock = socket.create_connection(
                (self.host, self.port), timeout=_CONNECT_TIMEOUT_SECONDS
            )
```

Nel metodo `_internal_reconnect`, sostituire:

```python
            self._sock = socket.create_connection((self.host, self.port), timeout=0.5)
```

con:

```python
            self._sock = socket.create_connection(
                (self.host, self.port), timeout=_CONNECT_TIMEOUT_SECONDS
            )
```

- [ ] **Step 7.4: Eseguire i test**

Run: `python -m pytest tests/tecnout/test_tecnout_client.py -v`

Expected: tutti verdi.

- [ ] **Step 7.5: Commit**

```bash
git add custom_components/ha_tecnout/tecnout/tecnout_client.py tests/tecnout/test_tecnout_client.py
git commit -m "Align reconnect timeout with initial connect timeout (10s)"
```

---

## Task 8: Cleanup dello stato di cifratura in caso di fallimento di `_init_encryption` (issue #10)

**Files:**
- Modify: `custom_components/ha_tecnout/tecnout/tecnout_client.py:224-240` (`_internal_reconnect`)
- Modify: `custom_components/ha_tecnout/tecnout/tecnout_client.py:178-194` (`connect`)

Motivazione: se `_init_encryption` solleva dopo aver creato il socket, `_sock` resta valorizzato ma `_aes_cipher*` restano `None`. Il successivo `send_command` fallisce con errore confuso. Va fatto cleanup completo in caso di fallimento.

- [ ] **Step 8.1: Scrivere i test**

Aggiungere a `tests/tecnout/test_tecnout_client.py`:

```python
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
```

- [ ] **Step 8.2: Eseguire e verificare il fallimento**

Run: `python -m pytest tests/tecnout/test_tecnout_client.py::TestEncryptionCleanupOnFailure -v`

Expected: entrambi falliscono perché il codice corrente non fa cleanup.

- [ ] **Step 8.3: Avvolgere `_init_encryption` in try/except nel `connect()`**

In `custom_components/ha_tecnout/tecnout/tecnout_client.py`, sostituire il corpo di `connect()`:

```python
    def connect(self):
        """Establish a TCP connection to the Tecnoalarm control panel and initiate encryption."""
        with self._lock:
            self._sock = socket.create_connection(
                (self.host, self.port), timeout=_CONNECT_TIMEOUT_SECONDS
            )
            self._sock.settimeout(None)
            self._init_encryption()
            
            # Start watchdog thread if interval is configured and no thread is alive
            if (self._watchdog_interval is not None and
                (self._watchdog_thread is None or not self._watchdog_thread.is_alive())):
                self._watchdog_stop_event.clear()
                self._watchdog_thread = threading.Thread(target=self._watchdog_loop, daemon=True)
                self._watchdog_thread.start()
```

con:

```python
    def connect(self):
        """Establish a TCP connection to the Tecnoalarm control panel and initiate encryption."""
        with self._lock:
            sock = socket.create_connection(
                (self.host, self.port), timeout=_CONNECT_TIMEOUT_SECONDS
            )
            sock.settimeout(None)
            self._sock = sock
            try:
                self._init_encryption()
            except Exception:
                self._sock = None
                self._aes_cipher = None
                self._aes_cipher_response = None
                try:
                    sock.close()
                except OSError:
                    pass
                raise

            # Start watchdog thread if interval is configured and no thread is alive
            if (self._watchdog_interval is not None and
                (self._watchdog_thread is None or not self._watchdog_thread.is_alive())):
                self._watchdog_stop_event.clear()
                self._watchdog_thread = threading.Thread(target=self._watchdog_loop, daemon=True)
                self._watchdog_thread.start()
```

- [ ] **Step 8.4: Stesso cleanup in `_internal_reconnect`**

In `custom_components/ha_tecnout/tecnout/tecnout_client.py`, sostituire:

```python
    def _internal_reconnect(self):
        """Internal reconnection method used by watchdog to avoid deadlocks."""
        # Close socket and reset connection state without stopping watchdog
        with self._lock:
            if self._sock:
                try:
                    self._sock.close()
                except OSError:
                    pass  # Ignore errors when closing broken socket
                self._sock = None
                self._aes_cipher = None
                self._aes_cipher_response = None
            
            # Recreate connection
            self._sock = socket.create_connection(
                (self.host, self.port), timeout=_CONNECT_TIMEOUT_SECONDS
            )
            self._sock.settimeout(None)
            self._init_encryption()
```

con:

```python
    def _internal_reconnect(self):
        """Internal reconnection method used by watchdog to avoid deadlocks."""
        # Close socket and reset connection state without stopping watchdog
        with self._lock:
            if self._sock:
                try:
                    self._sock.close()
                except OSError:
                    pass  # Ignore errors when closing broken socket
                self._sock = None
                self._aes_cipher = None
                self._aes_cipher_response = None

            sock = socket.create_connection(
                (self.host, self.port), timeout=_CONNECT_TIMEOUT_SECONDS
            )
            sock.settimeout(None)
            self._sock = sock
            try:
                self._init_encryption()
            except Exception:
                self._sock = None
                self._aes_cipher = None
                self._aes_cipher_response = None
                try:
                    sock.close()
                except OSError:
                    pass
                raise
```

- [ ] **Step 8.5: Eseguire i test**

Run: `python -m pytest tests/tecnout/test_tecnout_client.py -v`

Expected: tutti verdi.

- [ ] **Step 8.6: Commit**

```bash
git add custom_components/ha_tecnout/tecnout/tecnout_client.py tests/tecnout/test_tecnout_client.py
git commit -m "Clean up socket and cipher state on encryption init failure"
```

---

## Task 9: Fix della validazione della passphrase in byte invece che in caratteri (issue #3 CRITICO)

**Files:**
- Modify: `custom_components/ha_tecnout/tecnout/tecnout_client.py:55-66` (`_format_passphrase`)
- Modify: `custom_components/ha_tecnout/tecnout/tecnout_client.py:44-48` (storage come bytes)
- Modify: `custom_components/ha_tecnout/tecnout/tecnout_client.py:68-80` (`_init_encryption`)

Motivazione: `len(passphrase)` conta caratteri, non byte. Con caratteri non-ASCII (ad es. una `é`), `encode("utf-8")` produce più di 16 byte e `AES.new()` solleva. Dobbiamo lavorare direttamente su bytes dopo l'encoding.

- [ ] **Step 9.1: Scrivere i test**

Aggiungere a `tests/tecnout/test_tecnout_client.py`:

```python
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
```

- [ ] **Step 9.2: Eseguire e verificare il fallimento**

Run: `python -m pytest tests/tecnout/test_tecnout_client.py::TestPassphraseByteLength -v`

Expected: tutti falliscono perché `_passphrase_bytes` non esiste ancora.

- [ ] **Step 9.3: Riscrivere `_format_passphrase` per lavorare in bytes**

In `custom_components/ha_tecnout/tecnout/tecnout_client.py`, sostituire il blocco di inizializzazione in `__init__`:

```python
        self._passphrase = (
            self._format_passphrase(passphrase.strip())
            if passphrase
            else self._format_passphrase("")
        )
```

con:

```python
        self._passphrase_bytes = self._format_passphrase_bytes(
            passphrase.strip() if passphrase else ""
        )
```

Sostituire `_format_passphrase`:

```python
    def _format_passphrase(self, passphrase):
        """
        Format the passphrase to be exactly 16 bytes long.

        :param passphrase: The passphrase to format.
        :return: The formatted passphrase.
        """
        if len(passphrase) > 16:
            return passphrase[:16]
        if len(passphrase) < 16:
            return passphrase.ljust(16, "\0")
        return passphrase
```

con:

```python
    @staticmethod
    def _format_passphrase_bytes(passphrase: str) -> bytes:
        """
        Encode the passphrase to UTF-8 and pad/truncate to exactly 16 bytes
        so it can be used as an AES-128 key.

        Truncation operates on bytes (not chars) to avoid oversized keys when
        the passphrase contains multi-byte characters.

        :param passphrase: The passphrase to format.
        :return: 16-byte AES key.
        """
        encoded = passphrase.encode("utf-8")
        if len(encoded) >= 16:
            return encoded[:16]
        return encoded + b"\x00" * (16 - len(encoded))
```

Aggiornare `_init_encryption` (righe 68-80):

```python
    def _init_encryption(self):
        """Initialize the AES encryption for communication."""
        if self._sock is None:
            raise ConnectionError("Socket is not connected")

        iv = get_random_bytes(16)
        self._sock.sendall(iv)
        self._aes_cipher = AES.new(
            self._passphrase.encode("utf-8"), AES.MODE_CFB, iv=iv, segment_size=128
        )
        self._aes_cipher_response = AES.new(
            self._passphrase.encode("utf-8"), AES.MODE_CFB, iv=iv, segment_size=128
        )
```

con:

```python
    def _init_encryption(self):
        """Initialize the AES encryption for communication."""
        if self._sock is None:
            raise ConnectionError("Socket is not connected")

        iv = get_random_bytes(16)
        self._sock.sendall(iv)
        self._aes_cipher = AES.new(
            self._passphrase_bytes, AES.MODE_CFB, iv=iv, segment_size=128
        )
        self._aes_cipher_response = AES.new(
            self._passphrase_bytes, AES.MODE_CFB, iv=iv, segment_size=128
        )
```

- [ ] **Step 9.4: Aggiornare i test baseline Task 2 che usavano `_passphrase`**

In `tests/tecnout/test_tecnout_client.py`, sostituire la classe `TestFormatPassphrase`:

```python
class TestFormatPassphrase:
    def test_short_passphrase_padded_to_16_chars(self):
        client = _make_client(passphrase="abc")
        assert client._passphrase == "abc" + "\x00" * 13

    def test_long_passphrase_truncated(self):
        client = _make_client(passphrase="a" * 32)
        assert client._passphrase == "a" * 16

    def test_empty_passphrase_is_all_zeros(self):
        client = _make_client(passphrase="")
        assert client._passphrase == "\x00" * 16
```

con:

```python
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
```

- [ ] **Step 9.5: Eseguire i test**

Run: `python -m pytest tests/tecnout/test_tecnout_client.py -v`

Expected: tutti verdi.

- [ ] **Step 9.6: Commit**

```bash
git add custom_components/ha_tecnout/tecnout/tecnout_client.py tests/tecnout/test_tecnout_client.py
git commit -m "Enforce AES key length on bytes instead of chars for multibyte passphrases"
```

---

## Task 10: Aggiungere timeout sul `recv` per prevenire deadlock watchdog/main (issue #1 CRITICO)

**Files:**
- Modify: `custom_components/ha_tecnout/tecnout/tecnout_client.py:178-194` (`connect`, timeout su `settimeout`)
- Modify: `custom_components/ha_tecnout/tecnout/tecnout_client.py:224-240` (`_internal_reconnect`, stesso)
- Modify: `custom_components/ha_tecnout/tecnout/tecnout_client.py:82-117` (`_receive_response`, gestione `socket.timeout`)

Motivazione: con `settimeout(None)` la `recv()` blocca indefinitamente. Se la centrale smette di rispondere, il main thread resta bloccato dentro `send_command` tenendo `self._lock`; il watchdog non riesce ad acquisirlo per inviare keep-alive → deadlock. Soluzione: timeout di read generoso ma finito (30s) sul socket. Un `socket.timeout` durante `recv` viene trasformato in `ConnectionError` per coerenza con la politica attuale.

- [ ] **Step 10.1: Scrivere il test**

Aggiungere a `tests/tecnout/test_tecnout_client.py`:

```python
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
```

- [ ] **Step 10.2: Eseguire e verificare il fallimento**

Run: `python -m pytest tests/tecnout/test_tecnout_client.py::TestRecvTimeout -v`

Expected: il primo fallisce (timeout corrente = `None`), il secondo fallisce (ora solleva `socket.timeout` non catturato).

- [ ] **Step 10.3: Aggiungere costante e applicarla**

In `custom_components/ha_tecnout/tecnout/tecnout_client.py`, aggiungere accanto alla costante esistente:

```python
_CONNECT_TIMEOUT_SECONDS = 10.0
_RECV_TIMEOUT_SECONDS = 30.0
```

Sostituire in `connect()`:

```python
            sock = socket.create_connection(
                (self.host, self.port), timeout=_CONNECT_TIMEOUT_SECONDS
            )
            sock.settimeout(None)
            self._sock = sock
```

con:

```python
            sock = socket.create_connection(
                (self.host, self.port), timeout=_CONNECT_TIMEOUT_SECONDS
            )
            sock.settimeout(_RECV_TIMEOUT_SECONDS)
            self._sock = sock
```

Sostituire in `_internal_reconnect`:

```python
            sock = socket.create_connection(
                (self.host, self.port), timeout=_CONNECT_TIMEOUT_SECONDS
            )
            sock.settimeout(None)
            self._sock = sock
```

con:

```python
            sock = socket.create_connection(
                (self.host, self.port), timeout=_CONNECT_TIMEOUT_SECONDS
            )
            sock.settimeout(_RECV_TIMEOUT_SECONDS)
            self._sock = sock
```

- [ ] **Step 10.4: Aggiungere try/except per `socket.timeout` in `_receive_response`**

Sostituire nel metodo `_receive_response`:

```python
        result = self._sock.recv(1024)
        if len(result) == 0:
            raise ConnectionError("Connection closed by remote host")
```

con:

```python
        try:
            result = self._sock.recv(1024)
        except socket.timeout as err:
            raise ConnectionError(
                f"Timed out waiting for response after {_RECV_TIMEOUT_SECONDS}s"
            ) from err
        if len(result) == 0:
            raise ConnectionError("Connection closed by remote host")
```

- [ ] **Step 10.5: Eseguire i test**

Run: `python -m pytest tests/tecnout/test_tecnout_client.py -v`

Expected: tutti verdi.

- [ ] **Step 10.6: Commit**

```bash
git add custom_components/ha_tecnout/tecnout/tecnout_client.py tests/tecnout/test_tecnout_client.py
git commit -m "Add finite recv timeout to prevent watchdog/main-thread deadlock"
```

---

## Task 11: `_recv_exact` robusto contro recv parziali (issue #7)

**Files:**
- Modify: `custom_components/ha_tecnout/tecnout/tecnout_client.py:82-117` (`_receive_response`)

Motivazione: TCP è un flusso di byte; nulla garantisce che una singola `recv(1024)` restituisca l'intero messaggio. Per messaggi piccoli va bene in pratica, ma il bug è latente. Implementiamo una lettura per lunghezza: leggere almeno l'header (primi 16 byte, allineati a CFB-128), estrarre il campo length, leggere il resto.

**Nota importante sul protocollo:** la struttura della risposta è `STX(1) + user_code(3) + ACK(1) + length(1) + payload(N) + CRC(2)` → totale 8+N byte, arrotondato al multiplo di 16 più vicino per CFB-128 (padding applicato dalla centrale o dalla libreria). Leggiamo in due fasi:
1. Primi 16 byte (header decifrabile + eventuale inizio del payload).
2. Bytes rimanenti per arrivare al totale atteso.

- [ ] **Step 11.1: Scrivere i test**

Aggiungere a `tests/tecnout/test_tecnout_client.py`:

```python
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
```

- [ ] **Step 11.2: Eseguire e verificare il fallimento del primo**

Run: `python -m pytest tests/tecnout/test_tecnout_client.py::TestRecvExact -v`

Expected: `test_receive_response_reassembles_split_chunks` fallisce (la recv corrente prende solo il primo byte).

- [ ] **Step 11.3: Implementare `_recv_exact`**

In `custom_components/ha_tecnout/tecnout/tecnout_client.py`, aggiungere il metodo helper PRIMA di `_receive_response`:

```python
    def _recv_exact(self, n: int) -> bytes:
        """
        Read exactly n bytes from the socket, looping until complete or the peer disconnects.

        :param n: Number of bytes to read.
        :return: The n bytes read.
        :raises ConnectionError: If the peer closes the connection before n bytes arrive
                                 or the socket times out.
        """
        if self._sock is None:
            raise ConnectionError("Socket is not connected")

        buf = bytearray()
        while len(buf) < n:
            try:
                chunk = self._sock.recv(n - len(buf))
            except socket.timeout as err:
                raise ConnectionError(
                    f"Timed out waiting for response after {_RECV_TIMEOUT_SECONDS}s"
                ) from err
            if not chunk:
                raise ConnectionError("Connection closed by remote host")
            buf.extend(chunk)
        return bytes(buf)
```

- [ ] **Step 11.4: Riscrivere `_receive_response` usando `_recv_exact`**

Sostituire l'intero corpo di `_receive_response`:

```python
    def _receive_response(self):
        """
        Receive a response from the Tecnoalarm control panel.

        :return: The decrypted response data.
        :raises ConnectionError: If not connected.
        :raises ValueError: If the response is invalid.
        """
        if not self._sock:
            raise ConnectionError("You must connect first before receiving responses.")
        if not self._aes_cipher_response:
            raise ConnectionError("AES encryption not initialized.")

        try:
            result = self._sock.recv(1024)
        except socket.timeout as err:
            raise ConnectionError(
                f"Timed out waiting for response after {_RECV_TIMEOUT_SECONDS}s"
            ) from err
        if len(result) == 0:
            raise ConnectionError("Connection closed by remote host")
        result = self._aes_cipher_response.decrypt(result)
        self._verify_crc16(result)
        _LOGGER.debug(
            "Received response: %s", " ".join(f"{byte:02X}" for byte in result)
        )

        if len(result) < 5:
            raise ValueError("Response is too short to contain a valid status byte.")

        status_byte = result[4]
        if status_byte == 0x06:
            return result[6:-2]
        elif status_byte == 0x15:
            raise ValueError("Request was not valid. Received status byte: NAK")
        elif status_byte == 0x0F:
            raise ValueError(
                "Request valid but control panel busy. Received status byte: USY"
            )
        else:
            raise ValueError(f"Unknown response status byte: {status_byte:#02x}")
```

con:

```python
    def _receive_response(self):
        """
        Receive a response from the Tecnoalarm control panel.

        Reads the response in two stages: first the 16-byte aligned header
        (which contains the length field), then enough additional bytes to
        cover the declared payload plus CRC, padded up to the next 16-byte
        CFB-128 boundary.

        :return: The decrypted response data.
        :raises ConnectionError: If not connected or the peer disconnects.
        :raises ValueError: If the response is invalid.
        """
        if not self._sock:
            raise ConnectionError("You must connect first before receiving responses.")
        if not self._aes_cipher_response:
            raise ConnectionError("AES encryption not initialized.")

        # Stage 1: first AES block (16 bytes) — covers header and part of payload.
        encrypted = self._recv_exact(16)
        decrypted = bytearray(self._aes_cipher_response.decrypt(encrypted))

        length_field = decrypted[5]
        # Total logical message size: STX+user(3)+ACK+len+payload+CRC = 8 + length.
        total_logical = 8 + length_field
        # Round up to the next 16-byte boundary for CFB-128 alignment.
        total_on_wire = ((total_logical + 15) // 16) * 16

        if total_on_wire > 16:
            extra_encrypted = self._recv_exact(total_on_wire - 16)
            decrypted.extend(self._aes_cipher_response.decrypt(extra_encrypted))

        # Trim padding before CRC verification and status parsing.
        result = bytes(decrypted[:total_logical])
        self._verify_crc16(result)
        _LOGGER.debug(
            "Received response: %s", " ".join(f"{byte:02X}" for byte in result)
        )

        if len(result) < 5:
            raise ValueError("Response is too short to contain a valid status byte.")

        status_byte = result[4]
        if status_byte == 0x06:
            return result[6:-2]
        elif status_byte == 0x15:
            raise ValueError("Request was not valid. Received status byte: NAK")
        elif status_byte == 0x0F:
            raise ValueError(
                "Request valid but control panel busy. Received status byte: USY"
            )
        else:
            raise ValueError(f"Unknown response status byte: {status_byte:#02x}")
```

- [ ] **Step 11.5: Aggiornare il test di Task 10 che mockava `recv` direttamente**

Il test `test_receive_response_translates_socket_timeout_to_connection_error` di Task 10 ora passa attraverso `_recv_exact`. Verificare che continui a funzionare — `_recv_exact` trasforma `socket.timeout` in `ConnectionError`, quindi il test deve restare valido. Se fallisce, sostituirlo con:

```python
    def test_receive_response_translates_socket_timeout_to_connection_error(self):
        import socket as _socket
        client = _make_client()
        mock_sock = MagicMock()
        mock_sock.recv.side_effect = _socket.timeout("timed out")
        client._sock = mock_sock
        client._aes_cipher_response = MagicMock()

        with pytest.raises(ConnectionError):
            client._receive_response()
```

- [ ] **Step 11.6: Eseguire tutti i test**

Run: `python -m pytest tests/tecnout/test_tecnout_client.py -v`

Expected: tutti verdi.

- [ ] **Step 11.7: Commit**

```bash
git add custom_components/ha_tecnout/tecnout/tecnout_client.py tests/tecnout/test_tecnout_client.py
git commit -m "Read responses via length-aware recv loop to handle partial TCP reads"
```

---

## Task 12: Atomicità delle sequenze multi-comando `get_log`/`get_latest_logs` (issue #2 CRITICO)

**Files:**
- Modify: `custom_components/ha_tecnout/tecnout/tecnout_client.py:23-53` (aggiungere `_transaction_lock`)
- Modify: `custom_components/ha_tecnout/tecnout/tecnout_client.py:419-446` (`get_log`, `get_latest_logs`)

Motivazione: `get_log` invia 0x06 (enable log mode) e poi 0x07 (read log) in due chiamate separate a `send_command`. Tra di esse il lock del socket viene rilasciato: il watchdog può inserire un keep-alive 0x01 che interrompe la sequenza di protocollo. Serve un secondo lock ri-entrante ("transaction lock") che esterna gli script multi-comando dall'attività di altri thread.

Nota: non possiamo usare `self._lock` (che è già acquisito dentro `send_command`) perché non è re-entrant. Usiamo un secondo lock (`threading.RLock`) che viene acquisito dal chiamante esterno prima della sequenza e rilasciato dopo, bloccando il watchdog per tutta la durata.

- [ ] **Step 12.1: Scrivere i test**

Aggiungere a `tests/tecnout/test_tecnout_client.py`:

```python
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
```

- [ ] **Step 12.2: Eseguire e verificare il fallimento**

Run: `python -m pytest tests/tecnout/test_tecnout_client.py::TestLogTransactionAtomicity -v`

Expected: falliscono (l'attributo `_transaction_lock` non esiste).

- [ ] **Step 12.3: Aggiungere il transaction lock in `__init__`**

In `custom_components/ha_tecnout/tecnout/tecnout_client.py`, all'interno di `__init__`, aggiungere dopo l'inizializzazione di `_lock`:

```python
        self._sock = None
        self._aes_cipher = None
        self._aes_cipher_response = None
        self._lock = threading.Lock()
```

Diventa:

```python
        self._sock = None
        self._aes_cipher = None
        self._aes_cipher_response = None
        self._lock = threading.Lock()
        # Coarse-grained lock for multi-command transactions (e.g. log reads).
        # Reentrant so nested callers in the same thread don't deadlock.
        self._transaction_lock = threading.RLock()
```

- [ ] **Step 12.4: Avvolgere `get_log` e `get_latest_logs`**

In `custom_components/ha_tecnout/tecnout/tecnout_client.py`, sostituire:

```python
    def get_log(self, log_number: int):
        """
        Get a specific log entry.

        :param log_number: The log entry number.
        :return: The log entry as a string.
        """
        command = 0x06
        self.send_command(command)
        command = 0x07
        response = self.send_command(command, struct.pack("H", log_number))
        return response.decode("utf-8")

    def get_latest_logs(self, logs_count: int):
        """
        Get the latest log entries.

        :param logs_count: The number of log entries to retrieve.
        :return: A list of log entries as strings.
        """
        command = 0x06
        self.send_command(command)
        command = 0x07
        responses = []
        for log_number in range(1, logs_count + 1):
            response = self.send_command(command, struct.pack("H", log_number))
            responses.append(response.decode("utf-8"))
        return responses
```

con:

```python
    def get_log(self, log_number: int):
        """
        Get a specific log entry.

        Holds the transaction lock for the whole 0x06→0x07 sequence so that
        the watchdog cannot inject a keep-alive between the two commands.

        :param log_number: The log entry number.
        :return: The log entry as a string.
        """
        with self._transaction_lock:
            self.send_command(0x06)
            response = self.send_command(0x07, struct.pack("H", log_number))
            return response.decode("utf-8")

    def get_latest_logs(self, logs_count: int):
        """
        Get the latest log entries.

        Holds the transaction lock for the whole 0x06→N×0x07 sequence so that
        the watchdog cannot inject a keep-alive between the sub-commands.

        :param logs_count: The number of log entries to retrieve.
        :return: A list of log entries as strings.
        """
        with self._transaction_lock:
            self.send_command(0x06)
            responses = []
            for log_number in range(1, logs_count + 1):
                response = self.send_command(0x07, struct.pack("H", log_number))
                responses.append(response.decode("utf-8"))
            return responses
```

- [ ] **Step 12.5: Far acquisire il transaction lock anche al watchdog (`send_command` interno)**

Se il watchdog invia keep-alive mentre `get_log` tiene il transaction lock, deve attendere. `send_command` deve acquisire `_transaction_lock` prima di `_lock`. Modificare `send_command`:

Sostituire:

```python
    def send_command(self, command: int, data: bytes = b""):
        """
        Send a command to the Tecnoalarm control panel.

        :param command: The command byte.
        :param data: Optional data to send with the command.
        :return: The response from the control panel.
        :raises ConnectionError: If not connected.
        """
        with self._lock:
            if not self._sock:
                raise ConnectionError("You must connect first before sending commands.")
            if not self._aes_cipher:
                raise ConnectionError("AES encryption not initialized.")
            ...
```

con:

```python
    def send_command(self, command: int, data: bytes = b""):
        """
        Send a command to the Tecnoalarm control panel.

        Acquires the transaction lock (reentrant, so multi-command sequences
        can hold it) around the low-level socket lock, so concurrent callers
        such as the watchdog wait their turn.

        :param command: The command byte.
        :param data: Optional data to send with the command.
        :return: The response from the control panel.
        :raises ConnectionError: If not connected.
        """
        with self._transaction_lock, self._lock:
            if not self._sock:
                raise ConnectionError("You must connect first before sending commands.")
            if not self._aes_cipher:
                raise ConnectionError("AES encryption not initialized.")
            ...
```

(Mantenere il resto del corpo del metodo identico.)

- [ ] **Step 12.6: Eseguire i test**

Run: `python -m pytest tests/tecnout/test_tecnout_client.py -v`

Expected: tutti verdi.

- [ ] **Step 12.7: Commit**

```bash
git add custom_components/ha_tecnout/tecnout/tecnout_client.py tests/tecnout/test_tecnout_client.py
git commit -m "Serialize multi-command log sequences with reentrant transaction lock"
```

---

## Task 13: DRY del chunking di paginazione (issue #9)

**Files:**
- Modify: `custom_components/ha_tecnout/tecnout/tecnout_client.py:292-394` (helper + riuso in get_zones_* e get_programs_description)

Motivazione: quattro metodi (`get_zones_detail`, `get_zones_description`, `get_zones_setting`, `get_programs_description`) replicano lo stesso schema di paginazione. Estrarre un helper riduce il rischio di regressioni a cascata.

- [ ] **Step 13.1: Scrivere un test di regressione sul comportamento attuale**

Aggiungere a `tests/tecnout/test_tecnout_client.py`:

```python
class TestPaginatedFetch:
    """Regression tests ensuring refactored paginated fetchers keep the same behavior."""

    def test_get_zones_description_requests_expected_chunks(self):
        client = _make_client()
        calls: list[tuple[int, int]] = []

        def fake_send(cmd, data):
            zone_from, zone_to = struct.unpack("HH", data)
            calls.append((zone_from, zone_to))
            return b"\x00" * 30 * (zone_to - zone_from + 1)

        import struct  # local import keeps test cell hermetic
        with patch.object(client, "send_command", side_effect=fake_send):
            result = client.get_zones_description(zones_count=20)

        # With chunk=8, 20 zones split as 1-8, 9-16, 17-20
        assert calls == [(1, 8), (9, 16), (17, 20)]
        assert len(result) == 20
```

Nota: l'import `struct` dentro la funzione è intenzionale per evitare refactor dei test globali.

- [ ] **Step 13.2: Eseguire e verificare il passaggio**

Run: `python -m pytest tests/tecnout/test_tecnout_client.py::TestPaginatedFetch -v`

Expected: PASSA (il test documenta il comportamento attuale che vogliamo preservare).

- [ ] **Step 13.3: Introdurre l'helper `_paginated_fetch`**

In `custom_components/ha_tecnout/tecnout/tecnout_client.py`, aggiungere come metodo privato PRIMA di `get_zones_detail`:

```python
    def _paginated_fetch(
        self,
        command_code: int,
        total: int,
        start: int,
        chunk_size: int,
        parse_chunk,
    ):
        """
        Paginate a range-based request over the Tecnoalarm protocol.

        :param command_code: The command byte to send.
        :param total: Total number of items to fetch.
        :param start: 1-based index of the first item.
        :param chunk_size: Max items per protocol request.
        :param parse_chunk: Callable(bytes, int) -> Iterable, where the int
                            is the starting index of that chunk.
        :return: Flat list of all parsed items in order.
        """
        result = []
        remaining = total
        cursor = start
        while remaining > 0:
            count = min(remaining, chunk_size)
            end = cursor + count - 1
            response = self.send_command(
                command_code, struct.pack("HH", cursor, end)
            )
            result.extend(parse_chunk(response, cursor))
            remaining -= count
            cursor = end + 1
        return result
```

- [ ] **Step 13.4: Riscrivere i quattro metodi di paginazione usando l'helper**

Sostituire `get_zones_detail`:

```python
    def get_zones_detail(
        self, zones_count: int, zone_from=1
    ) -> list[ZoneDetailedStatus]:
        """
        Get detailed status of multiple zones.

        :param zones_count: The number of zones to retrieve.
        :param zone_from: The starting zone number.
        :return: A list of detailed zone statuses.
        """
        chunk = 32
        all_zones = []
        command_code = 0x0F
        while zones_count > 0:
            chunk_size = min(zones_count, chunk)
            zone_to = zone_from + chunk_size - 1
            response = self.send_command(
                command_code, struct.pack("HH", zone_from, zone_to)
            )
            all_zones.extend(_ZoneDetailedStatusResponse(response, zone_from).zones)
            zones_count -= chunk_size
            zone_from = zone_to + 1
        return all_zones
```

con:

```python
    def get_zones_detail(
        self, zones_count: int, zone_from=1
    ) -> list[ZoneDetailedStatus]:
        """
        Get detailed status of multiple zones.

        :param zones_count: The number of zones to retrieve.
        :param zone_from: The starting zone number.
        :return: A list of detailed zone statuses.
        """
        return self._paginated_fetch(
            command_code=0x0F,
            total=zones_count,
            start=zone_from,
            chunk_size=32,
            parse_chunk=lambda resp, start: _ZoneDetailedStatusResponse(resp, start).zones,
        )
```

Sostituire `get_zones_description`:

```python
    def get_zones_description(self, zones_count: int, zone_from=1) -> list[str]:
        """
        Get descriptions of multiple zones.

        :param zones_count: The number of zones to retrieve.
        :param zone_from: The starting zone number.
        :return: A list of zone descriptions.
        """
        all_zones = []
        command_code = 0x21
        while zones_count > 0:
            chunk_size = min(zones_count, 8)
            zone_to = zone_from + chunk_size - 1
            response = self.send_command(
                command_code, struct.pack("HH", zone_from, zone_to)
            )
            all_zones.extend(_GenericDescriptionResponse(response).result)
            zones_count -= chunk_size
            zone_from = zone_to + 1
        return all_zones
```

con:

```python
    def get_zones_description(self, zones_count: int, zone_from=1) -> list[str]:
        """
        Get descriptions of multiple zones.

        :param zones_count: The number of zones to retrieve.
        :param zone_from: The starting zone number.
        :return: A list of zone descriptions.
        """
        return self._paginated_fetch(
            command_code=0x21,
            total=zones_count,
            start=zone_from,
            chunk_size=8,
            parse_chunk=lambda resp, _start: _GenericDescriptionResponse(resp).result,
        )
```

Sostituire `get_zones_setting`:

```python
    def get_zones_setting(self, zones_count: int, zone_from=1):
        """
        Get settings of multiple zones.

        :param zones_count: The number of zones to retrieve.
        :param zone_from: The starting zone number.
        :return: A list of zone settings.
        """
        all_zones = []
        command_code = 0x20
        while zones_count > 0:
            chunk_size = min(zones_count, 8)
            zone_to = zone_from + chunk_size - 1
            response = self.send_command(
                command_code, struct.pack("HH", zone_from, zone_to)
            )
            for i in range(0, len(response), 8):
                zone_data = response[i : i + 8]
                all_zones.append(ZoneSetting.from_bytes(zone_data))
            zones_count -= chunk_size
            zone_from = zone_to + 1
        return all_zones
```

con:

```python
    def get_zones_setting(self, zones_count: int, zone_from=1):
        """
        Get settings of multiple zones.

        :param zones_count: The number of zones to retrieve.
        :param zone_from: The starting zone number.
        :return: A list of zone settings.
        """
        def _parse(resp: bytes, _start: int):
            return [
                ZoneSetting.from_bytes(resp[i : i + 8])
                for i in range(0, len(resp), 8)
            ]

        return self._paginated_fetch(
            command_code=0x20,
            total=zones_count,
            start=zone_from,
            chunk_size=8,
            parse_chunk=_parse,
        )
```

Sostituire `get_programs_description`:

```python
    def get_programs_description(self, prg_count: int, prg_from=1) -> list[str]:
        """
        Get descriptions of multiple programs.

        :param prg_count: The number of programs to retrieve.
        :param prg_from: The starting program number.
        :return: A list of program descriptions.
        """
        command_code = 0x22
        all_prgs = []
        while prg_count > 0:
            chunk_size = min(prg_count, 8)
            zone_to = prg_from + chunk_size - 1
            response = self.send_command(
                command_code, struct.pack("HH", prg_from, zone_to)
            )
            all_prgs.extend(_GenericDescriptionResponse(response).result)
            prg_count -= chunk_size
            prg_from = zone_to + 1
        return all_prgs
```

con:

```python
    def get_programs_description(self, prg_count: int, prg_from=1) -> list[str]:
        """
        Get descriptions of multiple programs.

        :param prg_count: The number of programs to retrieve.
        :param prg_from: The starting program number.
        :return: A list of program descriptions.
        """
        return self._paginated_fetch(
            command_code=0x22,
            total=prg_count,
            start=prg_from,
            chunk_size=8,
            parse_chunk=lambda resp, _start: _GenericDescriptionResponse(resp).result,
        )
```

- [ ] **Step 13.5: Eseguire i test**

Run: `python -m pytest tests/tecnout/test_tecnout_client.py -v`

Expected: tutti verdi, incluso `TestPaginatedFetch` che documenta il comportamento invariato.

- [ ] **Step 13.6: Commit**

```bash
git add custom_components/ha_tecnout/tecnout/tecnout_client.py tests/tecnout/test_tecnout_client.py
git commit -m "Extract _paginated_fetch helper to DRY zone/program range requests"
```

---

## Task 14: Smoke test di integrazione sul coordinator

**Files:**
- Nessuna modifica al codice sorgente

Scopo: dopo tutte le modifiche, confermare che l'interfaccia pubblica di `TecnoOutClient` usata in `coordinator.py` e `config_flow.py` è rimasta stabile.

- [ ] **Step 14.1: Verificare che gli import e i simboli pubblici usati esternamente esistano ancora**

Run:

```bash
cd /Users/alessandrocurti/HAProjects/ha-tecnout && \
python -c "
from custom_components.ha_tecnout.tecnout.tecnout_client import TecnoOutClient
assert hasattr(TecnoOutClient, 'connect')
assert hasattr(TecnoOutClient, 'close')
assert hasattr(TecnoOutClient, 'get_info')
assert hasattr(TecnoOutClient, 'get_general_status')
assert hasattr(TecnoOutClient, 'get_zones_detail')
assert hasattr(TecnoOutClient, 'get_zones_description')
assert hasattr(TecnoOutClient, 'get_programs_status')
assert hasattr(TecnoOutClient, 'get_programs_description')
assert hasattr(TecnoOutClient, 'set_program')
assert hasattr(TecnoOutClient, 'set_zone_isolation')
print('Public API intact')
"
```

Expected output: `Public API intact`

- [ ] **Step 14.2: Controllo finale di linting / formattazione**

Run:

```bash
cd /Users/alessandrocurti/HAProjects/ha-tecnout && \
python -m ruff check custom_components/ha_tecnout/tecnout/tecnout_client.py && \
python -m black --check custom_components/ha_tecnout/tecnout/tecnout_client.py
```

Expected: nessun errore. Se `black --check` fallisce, eseguire `python -m black custom_components/ha_tecnout/tecnout/tecnout_client.py` e committare la riformattazione.

- [ ] **Step 14.3: Eseguire tutta la suite di test una volta finale con coverage**

Run:

```bash
cd /Users/alessandrocurti/HAProjects/ha-tecnout && \
python -m pytest tests/ -v --cov=custom_components/ha_tecnout/tecnout --cov-report=term-missing
```

Expected: tutti verdi. La coverage di `tecnout_client.py` deve essere ≥75% (obiettivo realistico considerando che alcune parti — watchdog loop, retry branch — sono difficili da coprire senza integration test).

- [ ] **Step 14.4: Commit finale di eventuali riformattazioni**

Se `black` ha prodotto modifiche nello step 14.2:

```bash
git add custom_components/ha_tecnout/tecnout/tecnout_client.py
git commit -m "Apply black formatting after refactor"
```

Altrimenti saltare.

---

## Self-Review

**Spec coverage:**
- Issue #1 (deadlock watchdog/main, timeout recv) → Task 10
- Issue #2 (race in get_log / get_latest_logs) → Task 12
- Issue #3 (passphrase byte length) → Task 9
- Issue #4 (reconnect timeout 0.5s) → Task 7
- Issue #5 (bare except) → Task 4
- Issue #6 (clear stop event in close) → Task 5
- Issue #7 (recv parziali) → Task 11
- Issue #8 (docstring set_program) → Task 3
- Issue #9 (duplicazione chunking) → Task 13
- Issue #10 (cleanup encryption on failure) → Task 8
- Issue #11 (watchdog_thread = None ridondante) → Task 6

Tutti i punti della revisione hanno un task dedicato.

**Placeholder scan:** nessun "TBD", "handle edge cases", "similar to Task N" nel piano — tutti gli step contengono codice completo.

**Type consistency:**
- Costante `_CONNECT_TIMEOUT_SECONDS` introdotta in Task 7, riusata in Task 8 e 10 (nome invariato).
- `_RECV_TIMEOUT_SECONDS` introdotta in Task 10 e riferita in Task 11 (nome invariato).
- `_passphrase_bytes` introdotto in Task 9 e riferito in Task 9 stesso (non usato altrove).
- `_transaction_lock` introdotto in Task 12 e riferito nei test dello stesso task.
- `_recv_exact` introdotto in Task 11 e riferito nello stesso task.
- `_paginated_fetch` introdotto in Task 13 e riferito nello stesso task.

Nessuna incongruenza di naming tra task.

**Test isolation:** ogni task aggiunge una classe `TestXxx` nuova; non c'è riscrittura di test di task precedenti se non lo step esplicitato (Task 9 Step 9.4 sostituisce `TestFormatPassphrase` con `TestFormatPassphraseAscii` per adeguarsi al nuovo attributo — documentato).

**Ordine di esecuzione:** i task sono ordinati dal rischio più basso (docstring, bare except, reset evento, assegnazione ridondante) al rischio più alto (transaction lock, chunking refactor), così un eventuale bug introdotto viene individuato su un dominio piccolo.

---

## Execution Handoff

**Plan complete and saved to `docs/superpowers/plans/2026-04-16-tecnout-client-fixes.md`. Two execution options:**

**1. Subagent-Driven (recommended)** - I dispatch a fresh subagent per task, review between tasks, fast iteration

**2. Inline Execution** - Execute tasks in this session using executing-plans, batch execution with checkpoints

**Which approach?**
