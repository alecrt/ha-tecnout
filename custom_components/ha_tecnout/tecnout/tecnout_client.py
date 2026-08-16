import logging
import socket
import struct
import threading
from typing import Optional

from Crypto.Cipher import AES
from Crypto.Random import get_random_bytes

from .entities import (
    ControlPanelInfo,
    GeneralStatus,
    ProgramStatus,
    SetProgramStatusEnum,
    ZoneDetailedStatus,
    ZoneSetting,
)

_LOGGER = logging.getLogger(__name__)

_CONNECT_TIMEOUT_SECONDS = 10.0
_RECV_TIMEOUT_SECONDS = 30.0

# Response status bytes returned by the control panel (see _receive_response).
_STATUS_ACK = 0x06
_STATUS_NAK = 0x15
_STATUS_BUSY = 0x0F


class TecnoOutClient:
    """TecnoOutClient is a class that allows interfacing with Tecnoalarm control panels using the Tecno Out protocol."""

    def __init__(
        self,
        host,
        port: int,
        user_code: int,
        passphrase: str,
        legacy=False,
        watchdog_interval: Optional[float] = None,
    ) -> None:
        """
        Initialize the TecnoOutClient.

        :param host: The IP address of the Tecnoalarm control panel.
        :param port: The port number to connect to.
        :param user_code: The user code for authentication.
        :param passphrase: The passphrase for encryption (optional).
        :param legacy: Boolean flag for legacy hardware compatibility.
        :param watchdog_interval: Interval for watchdog in seconds (optional).
        """
        self.host = host
        self.port = port
        self.legacy = legacy
        # Watchdog settings to prevent broken pipe errors (in seconds)
        self._watchdog_interval: Optional[float] = watchdog_interval
        self._watchdog_stop_event = threading.Event()
        self._watchdog_thread = None
        self._passphrase_bytes = self._format_passphrase_bytes(
            passphrase.strip() if passphrase else ""
        )
        self._bcd_user_code = self._get_bcd_user_code(user_code)
        self._sock = None
        self._aes_cipher = None
        self._aes_cipher_response = None
        self._lock = threading.Lock()
        # Coarse-grained lock for multi-command transactions (e.g. log reads).
        # Reentrant so nested callers in the same thread don't deadlock.
        self._transaction_lock = threading.RLock()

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

    def _recv_exact(self, n: int, allow_partial: bool = False) -> bytes:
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
                if allow_partial and buf:
                    return bytes(buf)
                raise ConnectionError("Connection closed by remote host")
            buf.extend(chunk)
        return bytes(buf)

    def _receive_response(self):
        """
        Receive a response from the Tecnoalarm control panel.

        The first read normally obtains 16 bytes, but some responses
        (e.g. NAK with no payload) are only 8 bytes long.

        The length field determines the logical message size:
            STX + user(3) + status + length + payload + CRC(2)
            = 8 + length

        Tecnoalarm does not pad the TCP message to a 16-byte boundary.
        """

        if not self._sock:
            raise ConnectionError("You must connect first before receiving responses.")

        if not self._aes_cipher_response:
            raise ConnectionError("AES encryption not initialized.")

        # ------------------------------------------------------------
        # First read.
        #
        # Normal responses provide at least 16 bytes.
        # Short responses (e.g. NAK) may contain only 8 bytes.
        # ------------------------------------------------------------
        encrypted = self._recv_exact(
            16,
            allow_partial=True,
        )

        if len(encrypted) < 8:
            raise ValueError(f"Response too short: received {len(encrypted)} bytes.")

        decrypted = bytearray(
            self._aes_cipher_response.decrypt(encrypted)
        )

        # ------------------------------------------------------------
        # The length byte is at offset 5.
        # ------------------------------------------------------------
        length_field = decrypted[5]

        # Logical message:
        #
        # STX       1 byte
        # USER      3 bytes
        # STATUS    1 byte
        # LENGTH    1 byte
        # PAYLOAD   length bytes
        # CRC       2 bytes
        #
        # Total = 8 + length
        total_logical = 8 + length_field

        # ------------------------------------------------------------
        # If the first read already contains the whole message,
        # this is typically a short 8-byte response.
        #
        # Otherwise read exactly the remaining logical bytes.
        #
        # IMPORTANT:
        # Do NOT round up to a 16-byte boundary.
        # The Tecnoalarm TCP message is not padded to 16 bytes.
        # ------------------------------------------------------------
        remaining = total_logical - len(decrypted)

        if remaining > 0:
            extra_encrypted = self._recv_exact(remaining)
            extra_decrypted = self._aes_cipher_response.decrypt(
                extra_encrypted
            )
            decrypted.extend(extra_decrypted)

        # ------------------------------------------------------------
        # Keep only the logical message.
        # ------------------------------------------------------------
        result = bytes(decrypted[:total_logical])

        self._verify_crc16(result)

        # ------------------------------------------------------------
        # Process status.
        # ------------------------------------------------------------
        status_byte = result[4]

        if status_byte == _STATUS_ACK:
            return result[6:-2]

        if status_byte == _STATUS_NAK:
            raise ValueError("Request was not valid. Received status byte: NAK")

        if status_byte == _STATUS_BUSY:
            raise ValueError(
                "Request valid but control panel busy. "
                "Received status byte: USY"
            )

        raise ValueError(f"Unknown response status byte: {status_byte:#02x}")

    def _calculate_crc16(self, msg: bytes) -> bytes:
        """
        Calculate CRC16 using the Modbus RTU polynomial (0xA001) and return it as 2 bytes in little-endian order.

        :param msg: Input message as bytes.
        :return: CRC16 value as 2 bytes in little-endian order.
        """
        crc = 0xFFFF
        for byte in msg:
            crc ^= byte
            for _ in range(8):
                if crc & 1:
                    crc >>= 1
                    crc ^= 0xA001
                else:
                    crc >>= 1
        return crc.to_bytes(2, byteorder="little")

    def _verify_crc16(self, message: bytes):
        """
        Verify the CRC16 of a received message.

        :param message: The received message including the CRC (last 2 bytes).
        :raises ValueError: If the message is too short or the CRC check fails.
        """
        if len(message) < 2:
            raise ValueError("Message is too short to contain data and CRC.")

        data_to_check = message[:-3] if self.legacy else message[:-2]
        received_crc = message[-2:]

        calculated_crc = self._calculate_crc16(data_to_check)

        if calculated_crc != received_crc:
            raise ValueError("CRC check failed.")

    def _get_bcd_user_code(self, number):
        """
        Convert a given number to BCD format (3 bytes) in little-endian,
        with digits in each byte inverted. Pads with zeros to the end if the code is shorter than 6 digits.

        :param number: The user code number.
        :return: The BCD formatted user code.
        :raises ValueError: If the user code is not between 0 and 999999.

        """
        if not (0 <= number <= 999999):
            raise ValueError("User code must be between 0 and 999999.")

        bcd_str = str(number)
        bcd_str = bcd_str.ljust(6, "0")

        bcd_bytes = [
            (int(bcd_str[i + 1]) << 4) | int(bcd_str[i])
            for i in range(0, len(bcd_str), 2)
        ]

        return bytes(bcd_bytes)

    def _open_encrypted_socket(self) -> None:
        """Open the TCP socket and run the AES handshake, rolling back on failure."""
        sock = socket.create_connection(
            (self.host, self.port), timeout=_CONNECT_TIMEOUT_SECONDS
        )
        sock.settimeout(_RECV_TIMEOUT_SECONDS)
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

    def connect(self):
        """Establish a TCP connection to the Tecnoalarm control panel and initiate encryption."""
        with self._lock:
            self._open_encrypted_socket()

            if self._watchdog_interval is not None and (
                self._watchdog_thread is None or not self._watchdog_thread.is_alive()
            ):
                self._watchdog_stop_event.clear()
                self._watchdog_thread = threading.Thread(
                    target=self._watchdog_loop, daemon=True
                )
                self._watchdog_thread.start()

    def _watchdog_loop(self):
        """Background loop sending periodic keep-alive commands to avoid broken pipes."""
        while not self._watchdog_stop_event.is_set():
            interval = self._watchdog_interval
            if interval is None:
                break

            # Use the event to allow interruption during sleep
            if self._watchdog_stop_event.wait(interval):
                break

            try:
                # Check if we're still connected before sending command
                if self._sock is None:
                    _LOGGER.warning("Watchdog: Socket is None, skipping keep-alive")
                    continue

                # send lightweight keep-alive (general status)
                self.send_command(0x01)
            except Exception as e:
                _LOGGER.warning("Watchdog detected error '%s', attempting reconnect", e)
                try:
                    self._internal_reconnect()
                except Exception as ex:
                    _LOGGER.error("Watchdog failed to reconnect: %s", ex)
                    # On critical failure, stop the watchdog
                    break

    def _internal_reconnect(self):
        """Internal reconnection method used by watchdog to avoid deadlocks."""
        with self._lock:
            if self._sock:
                try:
                    self._sock.close()
                except OSError:
                    pass
                self._sock = None
                self._aes_cipher = None
                self._aes_cipher_response = None

            self._open_encrypted_socket()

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

            stx = 0x02
            length = len(data)
            message = (
                struct.pack("B", stx)
                + self._bcd_user_code
                + struct.pack("B", command)
                + struct.pack("B", length)
                + data
            )
            message += self._calculate_crc16(message[:-1] if self.legacy else message)
            _LOGGER.debug(
                "Sent message: %s", " ".join(f"{byte:02X}" for byte in message)
            )
            message = self._aes_cipher.encrypt(message)
            self._sock.sendall(message)
            return self._receive_response()

    def get_info(self) -> ControlPanelInfo:
        """
        Get the control panel information.

        :return: The control panel information.
        """
        command = 0x28
        response = self.send_command(command)
        return ControlPanelInfo.from_bytes(response)

    def get_general_status(self) -> GeneralStatus:
        """
        Get the general status of the control panel.

        :return: The general status.
        """
        command = 0x01
        response = self.send_command(command)
        return GeneralStatus.from_bytes(response)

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
        # Hold the transaction lock so the watchdog cannot inject a keep-alive
        # between two chunks of the same paginated read.
        with self._transaction_lock:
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
            parse_chunk=lambda resp, start: _ZoneDetailedStatusResponse(
                resp, start
            ).zones,
        )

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
            chunk_size=1,
            parse_chunk=lambda resp, _start: _GenericDescriptionResponse(resp).result,
        )

    def get_zones_setting(self, zones_count: int, zone_from=1):
        """
        Get settings of multiple zones.

        :param zones_count: The number of zones to retrieve.
        :param zone_from: The starting zone number.
        :return: A list of zone settings.
        """

        def _parse(resp: bytes, _start: int):
            return [
                ZoneSetting.from_bytes(resp[i : i + 8]) for i in range(0, len(resp), 8)
            ]

        return self._paginated_fetch(
            command_code=0x20,
            total=zones_count,
            start=zone_from,
            chunk_size=8,
            parse_chunk=_parse,
        )

    def get_programs_status(self, prg_count: int, prg_from=1) -> list[ProgramStatus]:
        """
        Get the status of multiple programs.

        :param prg_count: The number of programs to retrieve.
        :param prg_from: The starting program number.
        :return: A list of program statuses.
        """
        command = 0x03
        response = self.send_command(command, struct.pack("HH", prg_from, prg_count))
        programs = []
        for idx, byte in enumerate(response):
            programs.append(ProgramStatus.from_bytes(byte, idx + prg_from))
        return programs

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
            chunk_size=1,
            parse_chunk=lambda resp, _start: _GenericDescriptionResponse(resp).result,
        )

    def set_program(self, prg_idx: int, prg_status: SetProgramStatusEnum):
        """
        Set the status of a program.

        :param prg_idx: The program index.
        :param prg_status: The status to set.
        :return: The response from the control panel.
        """
        command = 0x10
        return self.send_command(command, struct.pack("HB", prg_idx, prg_status.value))

    def set_zone_isolation(self, zone_number: int, isolate: bool):
        """
        Set the isolation status of a zone.

        :param zone_number: The zone number to modify.
        :param isolate: True to isolate the zone, False to reintegrate it.
        :return: The response from the control panel.
        """
        command = 0x11
        operation = 1 if isolate else 0  # 1 = isolate, 0 = reintegrate
        return self.send_command(command, struct.pack("HB", zone_number, operation))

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

    def close(self):
        """Close the connection to the control panel."""
        # Stop watchdog - signal it to stop
        self._watchdog_stop_event.set()

        # Don't join the watchdog thread if we're being called from within it
        # This prevents the "cannot join current thread" error
        current_thread = threading.current_thread()
        if self._watchdog_thread and self._watchdog_thread != current_thread:
            try:
                self._watchdog_thread.join(
                    timeout=5.0
                )  # Add timeout to prevent hanging
            except Exception as e:
                _LOGGER.warning(f"Error joining watchdog thread: {e}")
            self._watchdog_thread = None
        elif self._watchdog_thread == current_thread:
            # If called from watchdog thread, just mark it for cleanup
            self._watchdog_thread = None

        with self._lock:
            if self._sock:
                try:
                    self._sock.close()
                except OSError:
                    pass  # Ignore errors when closing broken socket
                self._sock = None
                self._aes_cipher = None
                self._aes_cipher_response = None

    def __enter__(self):
        """Enter the runtime context related to this object."""
        self.connect()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        """Exit the runtime context related to this object."""
        self.close()


class _ZoneDetailedStatusResponse:
    """Represents the response to the 0x0F command for multiple zones."""

    def __init__(self, response: bytes, zone_from: int) -> None:
        if len(response) % 2 != 0:
            raise ValueError("Response length must be a multiple of 2 bytes.")
        self.zones: list[ZoneDetailedStatus] = self.parse_response(response, zone_from)

    def parse_response(self, response: bytes, zone_from: int):
        zones = []
        for i in range(0, len(response), 2):
            zone_data = response[i : i + 2]
            zones.append(ZoneDetailedStatus.from_bytes(zone_data, zone_from + i // 2))
        return zones

    def __repr__(self):
        return f"<ZoneDetailedStatusResponse zones={len(self.zones)}>"

    def to_dict(self):
        """Returns a list of dictionaries representing all zones detailed statuses."""
        return [zone.model_dump() for zone in self.zones]


class _GenericDescriptionResponse:
    def __init__(self, response: bytes) -> None:
        self.result = self.parse_response(response)

    @staticmethod
    def _clean_ascii_string(data: bytes) -> str:
        return data.decode("ascii").rstrip("\x00")

    def parse_response(self, response: bytes):
        zones = []
        for i in range(0, len(response), 30):
            zone_data = response[i : i + 30]
            zones.append(self._clean_ascii_string(zone_data))
        return zones
