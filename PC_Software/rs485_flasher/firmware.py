"""Firmware images and update packages.

Two kinds of objects live here:

:class:`FirmwareImage`
    The plain application as produced by the compiler: a ``.bin`` file, or an
    Intel ``.hex`` file (which also tells the address the program was linked
    for, so a wrong link address is detected before anything is sent).

:class:`UpdatePackage`
    The image cut into records, exactly as it travels over the wire: the
    payload of the START command (image header) and of every DATA command.
    With a key the header and the records are AES-CCM sealed. An encrypted
    package can be stored in a file (``.efw``) and sent later by somebody who
    does not have the key.

Layout of an ``.efw`` file (all integers little endian)::

    offset  size  field
      0      4    magic "EFW1"
      4      1    flags (bit 0: encrypted, always set)
      5      1    AES key length in bytes (16, 24 or 32)
      6      2    record size: firmware bytes per record
      8      4    size of the firmware image in bytes
     12      4    version of the firmware image
     16     11    random nonce of the image
     27      1    reserved (0)
     28      4    CRC-32 of the 28 bytes above
     32     24    sealed image header (16 bytes ciphertext + 8 bytes tag)
     56      ..   sealed records, each: ciphertext + 8 bytes tag
     end     4    CRC-32 of everything before
"""

from __future__ import annotations

import secrets
import struct
from dataclasses import dataclass, field
from pathlib import Path

from . import crypto
from .protocol import (
    IMAGE_HEADER_SIZE,
    IMAGE_MAGIC,
    IMAGE_NONCE_SIZE,
    IMAGE_TAG_SIZE,
    MAX_CHUNK_SIZE,
    crc32,
    format_version,
)

#: Default number of firmware bytes per record (BL_DATA_CHUNK_MAX of the firmware).
DEFAULT_CHUNK_SIZE = 1024

#: Default location of the application in the STM32G030F6 (see Core/Inc/defines.h).
DEFAULT_APP_ADDRESS = 0x08004000
DEFAULT_APP_MAX_SIZE = 0x4000

#: File name extension of an encrypted update package.
PACKAGE_EXTENSION = ".efw"

_PACKAGE_MAGIC = b"EFW1"
_PACKAGE_FLAG_ENCRYPTED = 0x01
_PACKAGE_HEADER = struct.Struct("<4sBBHII11sB")  # 28 bytes, followed by its CRC-32
_SEALED_HEADER_SIZE = IMAGE_HEADER_SIZE + IMAGE_TAG_SIZE


class ImageError(ValueError):
    """The firmware file or the update package cannot be used."""


# --------------------------------------------------------------------------- #
# Plain firmware image
# --------------------------------------------------------------------------- #


def parse_intel_hex(text: str) -> tuple[int, bytes]:
    """Converts the content of an Intel HEX file to a binary image.

    Gaps between the data records are filled with 0xFF, the value of erased
    Flash memory.

    Args:
        text: Content of the ``.hex`` file.

    Returns:
        ``(base_address, data)``: the lowest address used and the bytes from
        there to the highest address used.

    Raises:
        ImageError: If the file is damaged or contains no data.
    """
    memory: dict[int, int] = {}
    upper = 0  # upper address bits, set by record types 02 and 04
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        if not line.startswith(":"):
            raise ImageError(f"Intel HEX line {line_number}: does not start with ':'")
        try:
            record = bytes.fromhex(line[1:])
        except ValueError:
            raise ImageError(f"Intel HEX line {line_number}: invalid hexadecimal digits") from None
        if len(record) < 5 or len(record) != record[0] + 5:
            raise ImageError(f"Intel HEX line {line_number}: wrong record length")
        if sum(record) & 0xFF:
            raise ImageError(f"Intel HEX line {line_number}: wrong checksum")

        count, offset, record_type = record[0], (record[1] << 8) | record[2], record[3]
        data = record[4 : 4 + count]
        if record_type == 0x00:  # data
            address = upper + offset
            for index, byte in enumerate(data):
                memory[address + index] = byte
        elif record_type == 0x01:  # end of file
            break
        elif record_type == 0x02 and count == 2:  # extended segment address
            upper = ((data[0] << 8) | data[1]) << 4
        elif record_type == 0x04 and count == 2:  # extended linear address
            upper = ((data[0] << 8) | data[1]) << 16
        elif record_type in (0x03, 0x05):  # start address: not needed
            continue
        else:
            raise ImageError(f"Intel HEX line {line_number}: unsupported record type {record_type:02X}")

    if not memory:
        raise ImageError("the Intel HEX file contains no data")
    base, top = min(memory), max(memory)
    if top - base >= 16 * 1024 * 1024:
        raise ImageError("the Intel HEX file covers an unreasonably large address range")
    image = bytearray(b"\xFF" * (top - base + 1))
    for address, byte in memory.items():
        image[address - base] = byte
    return base, bytes(image)


@dataclass(frozen=True)
class FirmwareImage:
    """A plain application image."""

    data: bytes
    #: Address the image was linked for, known for Intel HEX files only.
    base_address: int | None = None
    #: Where the image came from (file name), for messages.
    source: str = ""

    @property
    def size(self) -> int:
        """Size of the image in bytes."""
        return len(self.data)

    @property
    def crc32(self) -> int:
        """CRC-32 of the image, as the bootloader computes it."""
        return crc32(self.data)

    @classmethod
    def load(cls, path: str | Path) -> FirmwareImage:
        """Reads a firmware file: Intel HEX if the name ends in ``.hex``, raw binary otherwise.

        Raises:
            ImageError: If the file is empty or damaged.
            OSError: If the file cannot be read.
        """
        path = Path(path)
        if path.suffix.lower() in (".hex", ".ihex"):
            base, data = parse_intel_hex(path.read_text(encoding="ascii", errors="replace"))
            return cls(data=data, base_address=base, source=str(path))
        data = path.read_bytes()
        if not data:
            raise ImageError(f"{path}: the file is empty")
        return cls(data=data, base_address=None, source=str(path))

    def check(self, app_address: int = DEFAULT_APP_ADDRESS, app_max_size: int = DEFAULT_APP_MAX_SIZE) -> None:
        """Checks that the image is an application for the given Flash area.

        The checks catch the classic mistakes before the device is erased: a
        program linked for the wrong address (for example the default
        0x08000000) or a file that is not a Cortex-M program at all.

        Args:
            app_address: Start of the application area of the device.
            app_max_size: Size of the application area of the device.

        Raises:
            ImageError: If the image does not fit or does not look like an
                application linked for ``app_address``.
        """
        if self.size < 8:
            raise ImageError("the image is too small to contain a vector table")
        if self.size > app_max_size:
            raise ImageError(
                f"the image ({self.size} bytes) does not fit in the application area ({app_max_size} bytes)"
            )
        if self.base_address is not None and self.base_address != app_address:
            raise ImageError(
                f"the HEX file starts at 0x{self.base_address:08X} but the application area of the device "
                f"starts at 0x{app_address:08X}: link the application for that address"
            )
        stack_pointer, reset_handler = struct.unpack_from("<II", self.data)
        if (stack_pointer >> 24) != 0x20 or stack_pointer & 3:
            raise ImageError(
                f"the initial stack pointer 0x{stack_pointer:08X} does not point into the RAM: "
                "this is not an application image"
            )
        if not (reset_handler & 1) or not (app_address <= reset_handler < app_address + app_max_size):
            raise ImageError(
                f"the reset handler 0x{reset_handler:08X} is outside the application area "
                f"0x{app_address:08X}..0x{app_address + app_max_size - 1:08X}: "
                f"the application must be linked for address 0x{app_address:08X}"
            )


# --------------------------------------------------------------------------- #
# Update package
# --------------------------------------------------------------------------- #


def _image_header(image: bytes, version: int) -> bytes:
    """Builds the 16-byte image header: magic, size, CRC-32, version."""
    return struct.pack("<IIII", IMAGE_MAGIC, len(image), crc32(image), version & 0xFFFFFFFF)


@dataclass
class UpdatePackage:
    """A firmware image prepared for the transfer to the bootloader."""

    #: True if the header and the records are AES-CCM sealed.
    encrypted: bool
    #: Length of the AES key in bits, 0 for a plain package.
    key_bits: int
    #: Firmware bytes per record (the last record may be shorter).
    chunk_size: int
    #: Size of the firmware image in bytes.
    image_size: int
    #: Version of the firmware image.
    image_version: int
    #: Random nonce of the image (all zero for a plain package).
    image_nonce: bytes
    #: Payload of the START command.
    start_payload: bytes
    #: Payload of every DATA command, without the record index.
    records: list[bytes] = field(default_factory=list)

    # -- creation ----------------------------------------------------------- #

    @classmethod
    def build(
        cls,
        image: bytes,
        *,
        version: int = 0,
        key: bytes | None = None,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        nonce: bytes | None = None,
    ) -> UpdatePackage:
        """Cuts an image into records and seals them if a key is given.

        Args:
            image: The plain firmware image.
            version: Version of the firmware, stored by the bootloader.
            key: AES key of the bootloader, or None for a bootloader that was
                built without encryption.
            chunk_size: Firmware bytes per record; a multiple of 8 that the
                bootloader accepts (see ``DeviceInfo.max_chunk``).
            nonce: Nonce of the image. Leave it None: a fresh random nonce is
                then drawn, which the security of AES-CCM depends on. Only
                tests pass a fixed value.

        Raises:
            ImageError: If the image is empty or the record size is invalid.
        """
        if not image:
            raise ImageError("the firmware image is empty")
        if chunk_size <= 0 or chunk_size % 8 or chunk_size > MAX_CHUNK_SIZE:
            raise ImageError(f"the record size must be a multiple of 8 between 8 and {MAX_CHUNK_SIZE}")
        record_count = (len(image) + chunk_size - 1) // chunk_size
        if record_count > 0xFFFF:
            raise ImageError("the image needs more records than the protocol can number")

        header = _image_header(image, version)
        chunks = [image[offset : offset + chunk_size] for offset in range(0, len(image), chunk_size)]

        if key is None:
            return cls(
                encrypted=False, key_bits=0, chunk_size=chunk_size, image_size=len(image),
                image_version=version & 0xFFFFFFFF, image_nonce=bytes(IMAGE_NONCE_SIZE),
                start_payload=header, records=[bytes(chunk) for chunk in chunks],
            )

        if nonce is None:
            nonce = secrets.token_bytes(IMAGE_NONCE_SIZE)
        elif len(nonce) != IMAGE_NONCE_SIZE:
            raise ImageError(f"the image nonce must be {IMAGE_NONCE_SIZE} bytes long")

        # Record 0 is the header, the data records are numbered from 1
        sealed_header = crypto.seal(key, crypto.record_nonce(nonce, 0), header)
        records = [
            crypto.seal(key, crypto.record_nonce(nonce, index), chunk)
            for index, chunk in enumerate(chunks, start=1)
        ]
        return cls(
            encrypted=True, key_bits=len(key) * 8, chunk_size=chunk_size, image_size=len(image),
            image_version=version & 0xFFFFFFFF, image_nonce=bytes(nonce),
            start_payload=bytes(nonce) + sealed_header, records=records,
        )

    # -- inspection --------------------------------------------------------- #

    def describe(self) -> str:
        """Returns a one-line description for the user."""
        kind = f"AES-{self.key_bits} encrypted" if self.encrypted else "plain"
        return (
            f"{self.image_size} bytes, version {format_version(self.image_version)}, {kind}, "
            f"{len(self.records)} records of up to {self.chunk_size} bytes"
        )

    def decrypt(self, key: bytes) -> bytes:
        """Recovers the plain image from the package and verifies it completely.

        Args:
            key: The AES key the package was sealed with (ignored for a plain
                package).

        Returns:
            The plain firmware image.

        Raises:
            ImageError: If the key is wrong or the package is inconsistent.
        """
        try:
            if self.encrypted:
                header = crypto.unseal(key, crypto.record_nonce(self.image_nonce, 0),
                                       self.start_payload[IMAGE_NONCE_SIZE:])
                image = b"".join(
                    crypto.unseal(key, crypto.record_nonce(self.image_nonce, index), record)
                    for index, record in enumerate(self.records, start=1)
                )
            else:
                header = self.start_payload
                image = b"".join(self.records)
        except ValueError as error:
            raise ImageError(str(error)) from None

        magic, size, image_crc, _version = struct.unpack("<IIII", header)
        if magic != IMAGE_MAGIC or size != len(image) or image_crc != crc32(image):
            raise ImageError("the content of the package does not match its header")
        return image

    # -- file format -------------------------------------------------------- #

    def to_bytes(self) -> bytes:
        """Serialises an encrypted package into the ``.efw`` file format.

        Raises:
            ImageError: If the package is not encrypted (a plain package has
                no advantage over the ``.bin`` file it was made from).
        """
        if not self.encrypted:
            raise ImageError("only an encrypted package can be stored in a file")
        head = _PACKAGE_HEADER.pack(
            _PACKAGE_MAGIC, _PACKAGE_FLAG_ENCRYPTED, self.key_bits // 8, self.chunk_size,
            self.image_size, self.image_version, self.image_nonce, 0,
        )
        blob = head + struct.pack("<I", crc32(head))
        blob += self.start_payload[IMAGE_NONCE_SIZE:]
        blob += b"".join(self.records)
        return blob + struct.pack("<I", crc32(blob))

    @classmethod
    def from_bytes(cls, blob: bytes) -> UpdatePackage:
        """Parses the content of an ``.efw`` file.

        Raises:
            ImageError: If the data is not an intact package.
        """
        head_size = _PACKAGE_HEADER.size
        if len(blob) < head_size + 4 + _SEALED_HEADER_SIZE + 4 or blob[:4] != _PACKAGE_MAGIC:
            raise ImageError("this is not an encrypted firmware package (.efw)")
        head = blob[:head_size]
        if struct.unpack_from("<I", blob, head_size)[0] != crc32(head):
            raise ImageError("the header of the package is damaged")
        if struct.unpack_from("<I", blob, len(blob) - 4)[0] != crc32(blob[:-4]):
            raise ImageError("the package is damaged (wrong CRC)")

        _magic, flags, key_bytes, chunk_size, image_size, version, nonce, _reserved = _PACKAGE_HEADER.unpack(head)
        if not flags & _PACKAGE_FLAG_ENCRYPTED or key_bytes not in crypto.VALID_KEY_SIZES:
            raise ImageError("the package has an unsupported format")
        if chunk_size <= 0 or chunk_size % 8 or chunk_size > MAX_CHUNK_SIZE or image_size == 0:
            raise ImageError("the package has an invalid record size or image size")

        position = head_size + 4
        sealed_header = blob[position : position + _SEALED_HEADER_SIZE]
        position += _SEALED_HEADER_SIZE

        records = []
        remaining = image_size
        while remaining:
            size = min(chunk_size, remaining) + IMAGE_TAG_SIZE
            record = blob[position : position + size]
            if len(record) != size or position + size > len(blob) - 4:
                raise ImageError("the package is shorter than its header announces")
            records.append(record)
            position += size
            remaining -= size - IMAGE_TAG_SIZE
        if position != len(blob) - 4:
            raise ImageError("the package is longer than its header announces")

        return cls(
            encrypted=True, key_bits=key_bytes * 8, chunk_size=chunk_size, image_size=image_size,
            image_version=version, image_nonce=bytes(nonce),
            start_payload=bytes(nonce) + sealed_header, records=records,
        )

    def save(self, path: str | Path) -> None:
        """Writes the package to an ``.efw`` file."""
        Path(path).write_bytes(self.to_bytes())

    @classmethod
    def load(cls, path: str | Path) -> UpdatePackage:
        """Reads a package from an ``.efw`` file.

        Raises:
            ImageError: If the file is not an intact package.
            OSError: If the file cannot be read.
        """
        try:
            return cls.from_bytes(Path(path).read_bytes())
        except ImageError as error:
            raise ImageError(f"{path}: {error}") from None


def is_package_file(path: str | Path) -> bool:
    """Tells whether a file is an encrypted update package (by its content)."""
    try:
        with open(path, "rb") as file:
            return file.read(4) == _PACKAGE_MAGIC
    except OSError:
        return False
