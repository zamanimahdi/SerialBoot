"""A bootloader simulated in Python, for testing the PC software without hardware.

:class:`FakeBootloader` implements the device side of the protocol the same
way the firmware does (``Core/Src/software_update.c``); :class:`FakeTransport`
connects it to the bootloader client in place of a serial port.

(The firmware itself is tested with the real PC software in the folder
``tests`` of the repository, where it runs in a CPU emulator.)
"""

from __future__ import annotations

import struct

from rs485_flasher import crypto, protocol
from rs485_flasher.protocol import Command, DeviceInfo, Frame, FrameParser, Status, crc32, encode_response

DEFAULT_KEY = bytes(range(16))


class FakeBootloader:
    """Device side of the update protocol."""

    def __init__(self, key: bytes | None = DEFAULT_KEY, *, app_address: int = 0x08004000,
                 app_max_size: int = 0x4000, max_chunk: int = 1024) -> None:
        self.key = key
        self.app_address = app_address
        self.app_max_size = app_max_size
        self.max_chunk = max_chunk
        self.memory = bytearray(b"\xFF" * app_max_size)
        self.app_valid = False
        self.app_size = self.app_crc32 = self.app_version = 0
        self.session: dict | None = None
        self.finished_crc: int | None = None
        self.application_started = False
        self.requests: list[Frame] = []

    # -- helpers -------------------------------------------------------------- #

    @property
    def tag_size(self) -> int:
        return protocol.IMAGE_TAG_SIZE if self.key else 0

    def info(self) -> DeviceInfo:
        flags = (protocol.FLAG_ENCRYPTED if self.key else 0) | (protocol.FLAG_APP_VALID if self.app_valid else 0) \
            | (protocol.FLAG_UPDATE_ACTIVE if self.session else 0)
        return DeviceInfo(
            protocol_version=protocol.PROTOCOL_VERSION, bootloader_version=(2, 0), flags=flags,
            aes_key_bits=len(self.key) * 8 if self.key else 0, max_chunk=self.max_chunk,
            app_address=self.app_address, app_max_size=self.app_max_size,
            app_size=self.app_size if self.app_valid else 0, app_crc32=self.app_crc32 if self.app_valid else 0,
            app_version=self.app_version if self.app_valid else 0, uid=bytes(range(12)),
        )

    def install(self, image: bytes, version: int = 0) -> None:
        """Puts a valid application into the device without going through the protocol."""
        self.memory[:] = image + b"\xFF" * (self.app_max_size - len(image))
        self.app_valid, self.app_size, self.app_crc32, self.app_version = True, len(image), crc32(image), version

    # -- protocol --------------------------------------------------------------- #

    def handle(self, frame: Frame) -> bytes:
        """Executes a request and returns the response frame."""
        self.requests.append(frame)
        status, data = self._execute(frame.command, frame.payload)
        return encode_response(frame.command, frame.sequence, bytes([status]) + data)

    def _execute(self, command: int, payload: bytes) -> tuple[int, bytes]:
        if command == Command.GET_INFO:
            return (Status.BAD_LENGTH, b"") if payload else (Status.OK, self.info().to_bytes())
        if command == Command.START:
            return self._start(payload), b""
        if command == Command.DATA:
            status = self._data(payload)
            return status, struct.pack("<H", self.session["next"] if self.session else 0)
        if command == Command.END:
            if payload:
                return Status.BAD_LENGTH, bytes(4)
            status, image_crc = self._end()
            return status, struct.pack("<I", image_crc)
        if command == Command.RUN_APP:
            if payload:
                return Status.BAD_LENGTH, b""
            if not self.app_valid:
                return Status.NO_APPLICATION, b""
            self.application_started = True
            return Status.OK, b""
        return Status.BAD_COMMAND, b""

    def _start(self, payload: bytes) -> int:
        if self.key:
            if len(payload) != protocol.IMAGE_NONCE_SIZE + protocol.IMAGE_HEADER_SIZE + protocol.IMAGE_TAG_SIZE:
                return Status.BAD_LENGTH
            nonce = payload[: protocol.IMAGE_NONCE_SIZE]
            try:
                header = crypto.unseal(self.key, crypto.record_nonce(nonce, 0), payload[protocol.IMAGE_NONCE_SIZE:])
            except ValueError:
                return Status.AUTH_FAILED
        else:
            if len(payload) != protocol.IMAGE_HEADER_SIZE:
                return Status.BAD_LENGTH
            nonce, header = b"", payload

        magic, size, image_crc, version = struct.unpack("<IIII", header)
        if magic != protocol.IMAGE_MAGIC or not 0 < size <= self.app_max_size:
            return Status.BAD_IMAGE

        self.app_valid = False
        self.finished_crc = None
        self.memory[:] = b"\xFF" * self.app_max_size
        self.session = {"nonce": nonce, "size": size, "crc": image_crc, "version": version, "written": 0, "next": 1}
        return Status.OK

    def _data(self, payload: bytes) -> int:
        session = self.session
        if session is None:
            return Status.BAD_STATE
        overhead = protocol.RECORD_INDEX_SIZE + self.tag_size
        if len(payload) <= overhead:
            return Status.BAD_LENGTH
        (index,) = struct.unpack_from("<H", payload)
        size = len(payload) - overhead
        remaining = session["size"] - session["written"]

        if index != 0 and index + 1 == session["next"]:
            return Status.OK  # repetition of the record just programmed
        if index != session["next"]:
            return Status.BAD_SEQUENCE
        if size > self.max_chunk or size > remaining or (size % 8 and size != remaining):
            return Status.BAD_LENGTH

        record = payload[protocol.RECORD_INDEX_SIZE:]
        if self.key:
            try:
                record = crypto.unseal(self.key, crypto.record_nonce(session["nonce"], index), record)
            except ValueError:
                return Status.AUTH_FAILED
        self.memory[session["written"] : session["written"] + size] = record
        session["written"] += size
        session["next"] += 1
        return Status.OK

    def _end(self) -> tuple[int, int]:
        session = self.session
        if session is None:
            if self.finished_crc is not None:
                return Status.OK, self.finished_crc
            return Status.BAD_STATE, 0
        if session["written"] != session["size"]:
            return Status.BAD_STATE, 0
        self.session = None
        image_crc = crc32(bytes(self.memory[: session["size"]]))
        if image_crc != session["crc"]:
            return Status.CRC_MISMATCH, image_crc
        self.app_valid, self.app_size, self.app_crc32, self.app_version = (
            True, session["size"], image_crc, session["version"])
        self.finished_crc = image_crc
        return Status.OK, image_crc


class FakeTransport:
    """Transport that delivers the requests directly to a :class:`FakeBootloader`."""

    def __init__(self, device: FakeBootloader) -> None:
        self.device = device
        self.clock = 0.0
        self.closed = False
        #: Number of following requests the device does not hear at all.
        self.lose_requests = 0
        #: Number of following responses that get lost on the way back.
        self.lose_responses = 0
        #: Extra bytes delivered in front of every response (echo, noise).
        self.prefix = b""
        #: True: the PC receives its own transmission in front of the response.
        self.echo = False
        self._parser = FrameParser(sof=protocol.SOF_REQUEST)
        self._pending = bytearray()

    def write(self, data: bytes) -> None:
        if self.echo:
            self._pending += data
        for frame in self._parser.feed(data):
            if self.lose_requests:
                self.lose_requests -= 1
                continue
            response = self.device.handle(frame)
            if self.lose_responses:
                self.lose_responses -= 1
                continue
            self._pending += self.prefix + response

    def read(self, timeout: float) -> bytes:
        if self._pending:
            data = bytes(self._pending)
            self._pending.clear()
            return data
        self.clock += max(timeout, 0.0)
        return b""

    def reset_input(self) -> None:
        self._pending.clear()

    def monotonic(self) -> float:
        return self.clock

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            self.clock += seconds

    def close(self) -> None:
        self.closed = True

    def __enter__(self) -> FakeTransport:
        return self

    def __exit__(self, *_exc_info) -> None:
        self.close()
