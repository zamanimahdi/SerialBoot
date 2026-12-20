"""Bootloader client: everything needed to update a device.

Typical use::

    from rs485_flasher.firmware import FirmwareImage
    from rs485_flasher.flasher import BootloaderClient, package_for_device
    from rs485_flasher.transport import SerialTransport

    with SerialTransport("COM5") as transport:
        client = BootloaderClient(transport, link_key=link_key, log=print)
        info = client.get_info()
        package = package_for_device(info, FirmwareImage.load("app.bin"), key=key, version=0x010000)
        client.flash(package)

Sequence of an update::

    HELLO      authenticate the device identity, boot number and next index
    GET_INFO   who are you, what do you accept?
    START      image header -> the bootloader erases the application area
    DATA x N   the records of the image, in order
    END        the bootloader verifies the CRC-32 and marks the image valid
    RUN_APP    the bootloader resets and starts the application

The link is half duplex: every request is answered by exactly one response.
A request that gets no answer within its timeout is repeated; the bootloader
returns the cached reply to an identical last frame without executing it again.
"""

from __future__ import annotations

import struct
import threading
from typing import Callable

from .secure import ENVELOPE, WAKE_PREFIX, SecureLink
from .firmware import DEFAULT_CHUNK_SIZE, FirmwareImage, ImageError, UpdatePackage
from .protocol import (
    PROTOCOL_VERSION,
    Command,
    DeviceInfo,
    FrameParser,
    Status,
    encode_request,
    format_version,
    status_text,
)

#: Reply timeouts in seconds. START and END include erasing the Flash.
TIMEOUT_INFO = 0.5
TIMEOUT_START = 6.0
TIMEOUT_DATA = 2.0
TIMEOUT_END = 3.0
TIMEOUT_RUN = 1.0

#: How often a request is sent before the device is declared silent.
DEFAULT_ATTEMPTS = 4

#: Pause between a response and the next request. The bootloader keeps its
#: RS-485 driver enabled for up to 2 ms after the last byte of a response.
INTER_FRAME_DELAY = 0.005

#: Polling period while waiting for a device to be powered up.
WAIT_POLL_TIMEOUT = 0.12


def _command_name(command: int | None) -> str:
    """Name of a command code for messages."""
    if command is None:
        return "HELLO"
    try:
        return Command(command).name
    except ValueError:
        return f"command 0x{command:02X}"


class BootloaderError(Exception):
    """Base class of the errors of an update."""


class NoResponseError(BootloaderError):
    """The device did not answer."""


class DeviceError(BootloaderError):
    """The bootloader answered with an error status."""

    def __init__(self, command: int, status: int, data: bytes = b"") -> None:
        self.command = command
        self.status = status
        self.data = data
        super().__init__(f"{_command_name(command)} failed: {status_text(status)}")


class IncompatibleError(BootloaderError):
    """The firmware or the key does not fit the device."""


class CancelledError(BootloaderError):
    """The user cancelled the operation."""


LogFunction = Callable[[str], None]
ProgressFunction = Callable[[int, int], None]


def check_package(info: DeviceInfo, package: UpdatePackage) -> None:
    """Checks that a package can be sent to the device described by ``info``.

    Raises:
        IncompatibleError: If the device would reject the package.
    """
    if info.protocol_version != PROTOCOL_VERSION:
        raise IncompatibleError(
            f"the bootloader speaks protocol version {info.protocol_version}, "
            f"this program version {PROTOCOL_VERSION}"
        )
    if info.encrypted and not package.encrypted:
        raise IncompatibleError(
            "the bootloader of this device only accepts AES-encrypted firmware: "
            "enter the AES key or use an encrypted package (.efw)"
        )
    if not info.encrypted and package.encrypted:
        raise IncompatibleError(
            "the bootloader of this device was built without AES encryption: "
            "send the plain firmware file without a key"
        )
    if info.encrypted and package.key_bits != info.aes_key_bits:
        raise IncompatibleError(
            f"the device uses an AES-{info.aes_key_bits} key, the firmware was encrypted with an "
            f"AES-{package.key_bits} key"
        )
    if package.image_size > info.app_max_size:
        raise IncompatibleError(
            f"the firmware ({package.image_size} bytes) does not fit in the application area "
            f"of the device ({info.app_max_size} bytes)"
        )
    if package.chunk_size > info.max_chunk:
        raise IncompatibleError(
            f"the package uses records of {package.chunk_size} bytes, the device accepts at most {info.max_chunk}"
        )


def package_for_device(
    info: DeviceInfo, image: FirmwareImage, *, key: bytes | None = None, version: int = 0
) -> UpdatePackage:
    """Prepares a plain firmware image for the device described by ``info``.

    The image is checked against the application area of the device and cut
    into records of the size the device accepts. It is encrypted with ``key``
    when the bootloader requires encryption.

    Args:
        info: Information block of the device.
        image: The plain firmware image.
        key: AES key of the bootloader; None for a bootloader without encryption.
        version: Version number of the firmware.

    Raises:
        IncompatibleError: If the key does not fit the device.
        ImageError: If the image is not an application for this device.
    """
    image.check(info.app_address, info.app_max_size)

    if info.encrypted:
        if key is None:
            raise IncompatibleError(
                "the bootloader of this device only accepts AES-encrypted firmware: enter the AES key"
            )
        if len(key) * 8 != info.aes_key_bits:
            raise IncompatibleError(
                f"the device uses an AES-{info.aes_key_bits} key, the key given is {len(key) * 8} bits long"
            )
    elif key is not None:
        raise IncompatibleError(
            "the bootloader of this device was built without AES encryption: "
            "remove the key to send the firmware unencrypted"
        )

    chunk_size = min(DEFAULT_CHUNK_SIZE, info.max_chunk) & ~7
    if chunk_size <= 0:
        raise IncompatibleError(f"the device reports an unusable record size ({info.max_chunk})")
    return UpdatePackage.build(image.data, version=version, key=key, chunk_size=chunk_size)


class BootloaderClient:
    """Talks to the bootloader over a transport (see :mod:`rs485_flasher.transport`)."""

    def __init__(
        self,
        transport,
        *,
        link_key: bytes | None = None,
        attempts: int = DEFAULT_ATTEMPTS,
        log: LogFunction | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        """
        Args:
            link_key: Independent 32-byte AES-SIV key. None selects legacy framing.
            transport: Open transport to the device.
            attempts: How often a request is sent before giving up.
            log: Called with every progress message (e.g. ``print``).
            cancel_event: When set, the running operation stops with
                :class:`CancelledError` before the next request.
        """
        if link_key is None and getattr(transport, "requires_link_key", False):
            raise BootloaderError("Select link.key before using a serial port (--link-key)")
        self._link = SecureLink(link_key) if link_key is not None else None
        self._transport = transport
        self._attempts = max(1, attempts)
        self._log_function = log
        self._cancel_event = cancel_event
        self._parser = FrameParser()
        self._cursor: bytes | None = None
        self._sequence = 0
        self._last_response_time: float | None = None

    # -- helpers ------------------------------------------------------------ #

    def _log(self, message: str) -> None:
        if self._log_function is not None:
            self._log_function(message)

    def _check_cancelled(self) -> None:
        if self._cancel_event is not None and self._cancel_event.is_set():
            raise CancelledError("cancelled by the user")

    def wake(self) -> None:
        """Send an authenticated application wake request and allow time for reset."""
        if self._link is None:
            raise BootloaderError("Wake requires a link key")
        self._cursor = None
        port = self._transport
        for _ in range(self._attempts):
            self._check_cancelled()
            query = self._link.wake_query()
            port.reset_input()
            port.write(query)
            deadline = port.monotonic() + max(0.5, getattr(port, "reply_timeout", 0.0))
            buffer = bytearray()
            while port.monotonic() < deadline:
                buffer.extend(port.read(max(0, deadline - port.monotonic())))
                while len(buffer) >= 36:
                    start = buffer.find(WAKE_PREFIX + b"\xd1")
                    if start < 0:
                        del buffer[:-3]
                        break
                    del buffer[:start]
                    if len(buffer) < 36:
                        break
                    proof = self._link.wake_proof(query, bytes(buffer[:36]))
                    if proof:
                        port.sleep(INTER_FRAME_DELAY)
                        port.write(proof)
                        port.sleep(0.10)
                        return
                    del buffer[0]
        raise NoResponseError("No authenticated wake reply. Check service mode or connect without Wake.")

    def transact(self, command: int, payload: bytes = b"", *, timeout: float, attempts: int | None = None) -> bytes:
        """Sends a request and returns the data of its response.

        The request is repeated when no valid response arrives in time.

        Args:
            command: Command code.
            payload: Payload of the request.
            timeout: Time to wait for the response, in seconds.
            attempts: Number of transmissions; None uses the default of the client.

        Returns:
            The response payload without the status byte.

        Raises:
            DeviceError: If the bootloader answered with an error status.
            NoResponseError: If no response arrived after all attempts.
            CancelledError: If the operation was cancelled.
        """
        if self._link and self._cursor is None:
            # Keep a retry inside the default 500 ms boot window even when
            # the first query overlaps early startup or journal rotation.
            self._cursor = self._exchange(None, b"", min(timeout, WAIT_POLL_TIMEOUT), attempts)
        try:
            return self._exchange(command, payload, timeout, attempts)
        except NoResponseError:
            # Delivery uncertain. Query again on the next explicit operation.
            self._cursor = None
            raise

    def _exchange(self, command: int | None, payload: bytes, timeout: float, attempts: int | None) -> bytes:
        """Build once and retry identical bytes. None selects read-only HELLO."""
        attempts = self._attempts if attempts is None else max(1, attempts)
        self._sequence = (self._sequence + 1) & 0xFF
        wire_command = ENVELOPE if self._link else command
        body = payload
        if self._link:
            if command is None:
                body = self._link.hello(self._sequence)
            else:
                body = self._link.wrap(self._sequence, command, payload, self._cursor)
        request = encode_request(wire_command, self._sequence, body)
        transport = self._transport
        timeout = max(timeout, getattr(transport, "reply_timeout", 0.0))

        for attempt in range(1, attempts + 1):
            self._check_cancelled()

            # Give the bootloader time to release the bus after its last response
            if self._last_response_time is not None:
                transport.sleep(self._last_response_time + INTER_FRAME_DELAY - transport.monotonic())

            # Anything still in the buffer belongs to an earlier, abandoned exchange
            transport.reset_input()
            self._parser.reset()
            transport.write(request)

            deadline = transport.monotonic() + timeout
            while True:
                remaining = deadline - transport.monotonic()
                if remaining <= 0:
                    break
                for frame in self._parser.feed(transport.read(remaining)):
                    if frame.command != wire_command or frame.sequence != self._sequence or not frame.payload:
                        continue  # not the answer to this request
                    reply = frame.payload
                    if self._link:
                        reply = self._link.unwrap(self._sequence, body, reply)
                        if not reply:
                            continue
                    self._last_response_time = transport.monotonic()
                    if self._link:
                        if command is None:
                            if len(reply) != 20 or not any(reply[12:16]):
                                continue
                            return reply
                        index = int.from_bytes(self._cursor[16:], "little")
                        self._cursor = self._cursor[:16] + (index + 1).to_bytes(4, "little")
                    status = reply[0]
                    if status != Status.OK:
                        raise DeviceError(command, status, reply[1:])
                    return reply[1:]

            if attempt < attempts:
                self._log(f"No response to {_command_name(command)}, repeating ({attempt + 1}/{attempts})")

        raise NoResponseError(f"the device does not answer ({_command_name(command)})")

    # -- single commands ---------------------------------------------------- #

    def get_info(self, *, timeout: float = TIMEOUT_INFO, attempts: int | None = None) -> DeviceInfo:
        """Reads the information block of the device (GET_INFO)."""
        data = self.transact(Command.GET_INFO, timeout=timeout, attempts=attempts)
        try:
            return DeviceInfo.from_bytes(data)
        except ValueError as error:
            raise BootloaderError(str(error)) from None

    def wait_for_device(self, timeout: float) -> DeviceInfo:
        """Polls until a bootloader answers, e.g. while the user powers the device up.

        After a reset the bootloader listens for a short time (BL_BOOT_WAIT_MS)
        before it starts the application. The poll catches this window.

        Args:
            timeout: Total time to wait, in seconds.

        Raises:
            NoResponseError: If no bootloader answered in time.
        """
        deadline = self._transport.monotonic() + timeout
        while True:
            try:
                return self.get_info(timeout=WAIT_POLL_TIMEOUT, attempts=1)
            except NoResponseError:
                if self._transport.monotonic() >= deadline:
                    raise NoResponseError(f"no bootloader answered within {timeout:g} s") from None

    def start(self, package: UpdatePackage) -> None:
        """Opens an update session (START). The bootloader erases the application area."""
        self.transact(Command.START, package.start_payload, timeout=TIMEOUT_START)

    def send_record(self, index: int, record: bytes) -> int:
        """Sends one record of the image (DATA).

        Args:
            index: Index of the record, counted from 1.
            record: Payload of the record, as stored in the package.

        Returns:
            The index the bootloader expects next.
        """
        data = self.transact(Command.DATA, struct.pack("<H", index) + record, timeout=TIMEOUT_DATA)
        if len(data) < 2:
            raise BootloaderError("malformed response to DATA")
        return struct.unpack_from("<H", data)[0]

    def finish(self) -> int:
        """Closes the update session (END).

        Returns:
            The CRC-32 the bootloader computed over the programmed image.
        """
        data = self.transact(Command.END, timeout=TIMEOUT_END)
        if len(data) < 4:
            raise BootloaderError("malformed response to END")
        return struct.unpack_from("<I", data)[0]

    def run_application(self) -> bool:
        """Makes the bootloader start the application (RUN_APP).

        Returns:
            True if the bootloader confirmed the command; False if it did not
            answer, which usually means that it had already left.

        Raises:
            DeviceError: If there is no valid application.
        """
        try:
            self.transact(Command.RUN_APP, timeout=TIMEOUT_RUN, attempts=2)
            return True
        except NoResponseError:
            return False

    # -- complete update ---------------------------------------------------- #

    def flash(
        self,
        package: UpdatePackage,
        *,
        run: bool = True,
        progress: ProgressFunction | None = None,
        info: DeviceInfo | None = None,
    ) -> DeviceInfo:
        """Runs a complete update.

        Args:
            package: The prepared image, see :func:`package_for_device` or
                :meth:`UpdatePackage.load`.
            run: Start the application when the update succeeded.
            progress: Called as ``progress(bytes_done, bytes_total)``.
            info: Information block of the device if it was already read.

        Returns:
            The information block of the device after the update.

        Raises:
            BootloaderError: If the update failed. Unless the error occurred
                before START was accepted, the device then has no valid
                application and stays in the bootloader until the update is
                repeated.
        """
        if info is None:
            info = self.get_info()
        check_package(info, package)

        total = package.image_size
        if progress is not None:
            progress(0, total)

        self._log(f"Starting the update: {package.describe()}")
        self._log("Erasing the application area...")
        self.start(package)

        done = 0
        overhead = len(package.records[0]) - min(package.chunk_size, total)  # size of the tag, if any
        for index, record in enumerate(package.records, start=1):
            next_index = self.send_record(index, record)
            if next_index != index + 1:
                raise BootloaderError(
                    f"the bootloader expects record {next_index} after record {index}: the transfer is out of step"
                )
            done += len(record) - overhead
            if progress is not None:
                progress(done, total)

        self._log("Verifying the programmed image...")
        image_crc = self.finish()

        result = self.get_info()
        if not result.app_valid:
            raise BootloaderError("the bootloader does not report a valid application after the update")
        self._log(
            f"Update complete: version {format_version(result.app_version)}, {result.app_size} bytes, "
            f"CRC-32 0x{image_crc:08X}"
        )

        if run:
            if self.run_application():
                self._log("The application has been started.")
            else:
                self._log("The bootloader did not confirm the start command; it has probably already left.")
        return result


__all__ = [
    "BootloaderClient",
    "BootloaderError",
    "CancelledError",
    "DeviceError",
    "ImageError",
    "IncompatibleError",
    "NoResponseError",
    "check_package",
    "package_for_device",
]
