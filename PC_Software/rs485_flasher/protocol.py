"""Serial protocol of the RS-485 bootloader.

Everything in this module mirrors the firmware headers
``Core/Inc/usart_functions.h`` (frame format, command codes) and
``Core/Inc/software_update.h`` (status codes, image header, information
block). When one side changes, the other one has to follow.

Frame format (both directions)::

    offset  size  field
      0      1    SOF0     0x5A for a request, 0xC3 for a response
      1      1    SOF1     0xA5 for a request, 0x3C for a response
      2      1    CMD      command code
      3      1    SEQ      sequence number, chosen by the PC
      4      2    LEN      size of the payload, little endian
      6     LEN   PAYLOAD
    6+LEN    4    CRC      CRC-32 of CMD..PAYLOAD, little endian

The payload of a response starts with a status byte followed by the data of
the command.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from enum import IntEnum

# --------------------------------------------------------------------------- #
# Constants shared with the firmware
# --------------------------------------------------------------------------- #

#: Start-of-frame bytes of a request (PC -> bootloader).
SOF_REQUEST = bytes((0x5A, 0xA5))
#: Start-of-frame bytes of a response (bootloader -> PC).
SOF_RESPONSE = bytes((0xC3, 0x3C))

#: Size of the frame header (SOF0 .. LEN) and of the CRC that ends a frame.
HEADER_SIZE = 6
CRC_SIZE = 4

#: Version of the protocol implemented by this module (BL_PROTOCOL_VERSION).
PROTOCOL_VERSION = 1

#: Magic number of the image header: the ASCII characters "BLFW".
IMAGE_MAGIC = 0x57464C42
#: Size of the image header: magic, size, CRC-32 and version (4 x uint32).
IMAGE_HEADER_SIZE = 16
#: Size of the random nonce that identifies one encrypted image.
IMAGE_NONCE_SIZE = 11
#: Size of the AES-CCM tag of the image header and of every record.
IMAGE_TAG_SIZE = 8
#: Size of the record index that starts the payload of a DATA command.
RECORD_INDEX_SIZE = 2

#: Size of the device information block returned by GET_INFO.
INFO_SIZE = 40

#: Largest record the protocol itself allows; a device may accept less.
MAX_CHUNK_SIZE = 4096
#: Largest payload a frame parser has to expect.
MAX_PAYLOAD_SIZE = RECORD_INDEX_SIZE + MAX_CHUNK_SIZE + IMAGE_TAG_SIZE

#: Flags of the device information block.
FLAG_ENCRYPTED = 0x01
FLAG_APP_VALID = 0x02
FLAG_UPDATE_ACTIVE = 0x04


class Command(IntEnum):
    """Command codes (BL_CMD_xxx)."""

    GET_INFO = 0x01
    START = 0x02
    DATA = 0x03
    END = 0x04
    RUN_APP = 0x05


class Status(IntEnum):
    """Status codes of a response (bl_status_t)."""

    OK = 0x00
    BAD_COMMAND = 0x01
    BAD_LENGTH = 0x02
    BAD_STATE = 0x03
    AUTH_FAILED = 0x04
    BAD_IMAGE = 0x05
    BAD_SEQUENCE = 0x06
    FLASH_ERROR = 0x07
    CRC_MISMATCH = 0x08
    NO_APPLICATION = 0x09


#: Explanation of every status code, shown to the user.
STATUS_TEXT = {
    Status.OK: "OK",
    Status.BAD_COMMAND: "the bootloader does not know this command",
    Status.BAD_LENGTH: "the payload has the wrong size for this command",
    Status.BAD_STATE: "the command is not allowed in the current state of the bootloader",
    Status.AUTH_FAILED: "AES authentication failed (wrong key or damaged data)",
    Status.BAD_IMAGE: "the image is not acceptable (bad header, wrong size or wrong link address)",
    Status.BAD_SEQUENCE: "unexpected record index",
    Status.FLASH_ERROR: "erasing or programming the Flash memory failed",
    Status.CRC_MISMATCH: "the CRC-32 of the programmed image is wrong",
    Status.NO_APPLICATION: "there is no valid application to start",
}


def status_text(status: int) -> str:
    """Returns a readable explanation of a status code of the bootloader."""
    try:
        return STATUS_TEXT[Status(status)]
    except ValueError:
        return f"unknown status 0x{status:02X}"


def crc32(data: bytes) -> int:
    """Returns the standard CRC-32 (zlib) of ``data``, as used by the bootloader."""
    return zlib.crc32(data) & 0xFFFFFFFF


# --------------------------------------------------------------------------- #
# Frames
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Frame:
    """One decoded frame: command code, sequence number and payload."""

    command: int
    sequence: int
    payload: bytes


def encode_frame(sof: bytes, command: int, sequence: int, payload: bytes = b"") -> bytes:
    """Builds a complete frame.

    Args:
        sof: The two start-of-frame bytes (``SOF_REQUEST`` or ``SOF_RESPONSE``).
        command: Command code.
        sequence: Sequence number, 0..255.
        payload: Payload of the frame.

    Returns:
        The bytes to put on the wire.
    """
    if len(payload) > 0xFFFF:
        raise ValueError("payload too long for one frame")
    body = struct.pack("<BBH", command & 0xFF, sequence & 0xFF, len(payload)) + bytes(payload)
    return bytes(sof) + body + struct.pack("<I", crc32(body))


def encode_request(command: int, sequence: int, payload: bytes = b"") -> bytes:
    """Builds a request frame (PC -> bootloader)."""
    return encode_frame(SOF_REQUEST, command, sequence, payload)


def encode_response(command: int, sequence: int, payload: bytes = b"") -> bytes:
    """Builds a response frame (bootloader -> PC). Used by tests and simulators."""
    return encode_frame(SOF_RESPONSE, command, sequence, payload)


class FrameParser:
    """Extracts frames from a stream of received bytes.

    The parser tolerates everything a real RS-485 line produces in front of or
    between frames: noise bytes, the echo of our own request (many USB/RS-485
    adapters receive what they send) and frames damaged in transit.

    Every position of the buffer that shows the start-of-frame bytes is a
    candidate. A candidate is accepted only when its length field is plausible
    and its CRC is correct. A candidate that is still incomplete does not block
    the candidates behind it, so a start-of-frame pattern that appears by
    chance inside other data can never hide the real frame.
    """

    def __init__(self, sof: bytes = SOF_RESPONSE, max_payload: int = MAX_PAYLOAD_SIZE) -> None:
        """
        Args:
            sof: Start-of-frame bytes of the frames to extract.
            max_payload: Largest payload accepted; longer candidates are skipped.
        """
        self._sof = bytes(sof)
        self._max_payload = max_payload
        self._buffer = bytearray()

    def reset(self) -> None:
        """Forgets all the bytes received so far."""
        self._buffer.clear()

    def feed(self, data: bytes) -> list[Frame]:
        """Adds received bytes and returns the frames completed by them.

        Args:
            data: Bytes read from the serial port (may be empty).

        Returns:
            The valid frames found, in the order of reception.
        """
        self._buffer += data
        frames: list[Frame] = []
        buffer = self._buffer

        search_from = 0
        keep_from: int | None = None  # start of the first candidate that is still incomplete
        while True:
            start = buffer.find(self._sof, search_from)
            if start < 0:
                break
            search_from = start + 1

            if len(buffer) - start < HEADER_SIZE:
                # Header not complete yet
                keep_from = start if keep_from is None else keep_from
                continue

            length = buffer[start + 4] | (buffer[start + 5] << 8)
            if length > self._max_payload:
                continue  # cannot be a frame

            end = start + HEADER_SIZE + length + CRC_SIZE
            if len(buffer) < end:
                # Payload or CRC not complete yet
                keep_from = start if keep_from is None else keep_from
                continue

            body = bytes(buffer[start + 2 : end - CRC_SIZE])
            (received_crc,) = struct.unpack_from("<I", buffer, end - CRC_SIZE)
            if crc32(body) != received_crc:
                continue  # damaged frame or chance match

            frames.append(Frame(command=body[0], sequence=body[1], payload=body[4:]))

            # Everything up to the end of this frame is consumed
            del buffer[:end]
            search_from = 0
            keep_from = None

        if keep_from is not None:
            del buffer[:keep_from]
        elif buffer and buffer[-1] == self._sof[0]:
            # The last byte may be the first half of a start-of-frame
            del buffer[:-1]
        else:
            buffer.clear()

        return frames


# --------------------------------------------------------------------------- #
# Device information block
# --------------------------------------------------------------------------- #


def format_version(version: int) -> str:
    """Formats a 32-bit version number as ``major.minor.patch``.

    The version is stored as ``0x00MMmmpp``; a value that does not fit this
    layout is shown in hexadecimal.
    """
    if version > 0x00FFFFFF:
        return f"0x{version:08X}"
    return f"{(version >> 16) & 0xFF}.{(version >> 8) & 0xFF}.{version & 0xFF}"


def parse_version(text: str) -> int:
    """Converts ``"major.minor.patch"`` (or a plain number) to the 32-bit version.

    Accepted forms: ``"1"``, ``"1.2"``, ``"1.2.3"``, ``"0x00010203"``, ``"66051"``.

    Raises:
        ValueError: If the text is not a version.
    """
    text = text.strip()
    if not text:
        return 0
    if "." in text:
        parts = text.split(".")
        if len(parts) > 3:
            raise ValueError(f"version '{text}' has more than three parts")
        numbers = [int(part, 10) for part in parts] + [0, 0]
        major, minor, patch = numbers[:3]
        if not all(0 <= number <= 255 for number in (major, minor, patch)):
            raise ValueError(f"every part of version '{text}' must be between 0 and 255")
        return (major << 16) | (minor << 8) | patch
    value = int(text, 0)
    if not 0 <= value <= 0xFFFFFFFF:
        raise ValueError(f"version '{text}' does not fit in 32 bits")
    if "x" not in text.lower() and value <= 255:
        return value << 16  # a single small number is the major version
    return value


@dataclass(frozen=True)
class DeviceInfo:
    """Device information block returned by the GET_INFO command."""

    protocol_version: int
    bootloader_version: tuple[int, int]
    flags: int
    aes_key_bits: int
    max_chunk: int
    app_address: int
    app_max_size: int
    app_size: int
    app_crc32: int
    app_version: int
    uid: bytes

    _LAYOUT = struct.Struct("<BBBBHHIIIII12s")

    @classmethod
    def from_bytes(cls, data: bytes) -> DeviceInfo:
        """Decodes the information block.

        Raises:
            ValueError: If the block is too short.
        """
        if len(data) < INFO_SIZE:
            raise ValueError(f"device information block too short ({len(data)} bytes, expected {INFO_SIZE})")
        (protocol, major, minor, flags, key_bits, max_chunk, app_address, app_max_size,
         app_size, app_crc32, app_version, uid) = cls._LAYOUT.unpack_from(data)
        return cls(
            protocol_version=protocol,
            bootloader_version=(major, minor),
            flags=flags,
            aes_key_bits=key_bits,
            max_chunk=max_chunk,
            app_address=app_address,
            app_max_size=app_max_size,
            app_size=app_size,
            app_crc32=app_crc32,
            app_version=app_version,
            uid=bytes(uid),
        )

    def to_bytes(self) -> bytes:
        """Encodes the information block (used by tests and simulators)."""
        return self._LAYOUT.pack(
            self.protocol_version, self.bootloader_version[0], self.bootloader_version[1], self.flags,
            self.aes_key_bits, self.max_chunk, self.app_address, self.app_max_size,
            self.app_size, self.app_crc32, self.app_version, self.uid,
        )

    @property
    def encrypted(self) -> bool:
        """True if the bootloader only accepts AES-CCM encrypted firmware."""
        return bool(self.flags & FLAG_ENCRYPTED)

    @property
    def app_valid(self) -> bool:
        """True if a valid application is installed."""
        return bool(self.flags & FLAG_APP_VALID)

    @property
    def update_active(self) -> bool:
        """True if an update session is in progress."""
        return bool(self.flags & FLAG_UPDATE_ACTIVE)

    def describe(self) -> list[str]:
        """Returns the information as lines of text for the user."""
        lines = [
            f"Bootloader version : {self.bootloader_version[0]}.{self.bootloader_version[1]}"
            f" (protocol {self.protocol_version})",
            f"Device unique ID   : {self.uid.hex().upper()}",
            "Encryption         : "
            + (f"AES-{self.aes_key_bits} CCM required" if self.encrypted else "none (plain firmware)"),
            f"Application area   : 0x{self.app_address:08X}, {self.app_max_size} bytes"
            f" (records of up to {self.max_chunk} bytes)",
        ]
        if self.app_valid and self.app_size:
            lines.append(
                f"Installed firmware : version {format_version(self.app_version)}, {self.app_size} bytes,"
                f" CRC-32 0x{self.app_crc32:08X}"
            )
        elif self.app_valid:
            lines.append("Installed firmware : present (programmed with a debugger, not verified)")
        else:
            lines.append("Installed firmware : none or invalid")
        if self.update_active:
            lines.append("Update session     : in progress")
        return lines
