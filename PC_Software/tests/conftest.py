"""Fixtures of the unit tests of the PC software.

These tests need neither hardware nor the cross compiler: the bootloader is
replaced by ``fake_device.FakeBootloader``.
"""

from __future__ import annotations

import random
import struct

import pytest
from fake_device import DEFAULT_KEY, FakeBootloader, FakeTransport
from rs485_flasher.flasher import BootloaderClient

APP_ADDRESS = 0x08004000


def make_image(size: int, seed: int = 0, *, address: int = APP_ADDRESS) -> bytes:
    """A firmware image of ``size`` bytes with a valid vector table and random content."""
    image = bytearray(random.Random(seed).randbytes(size))
    struct.pack_into("<II", image, 0, 0x20002000, (address + 8) | 1)
    return bytes(image)


def to_intel_hex(data: bytes, address: int) -> str:
    """Encodes ``data`` as Intel HEX with extended linear address records."""

    def record(record_type: int, offset: int, payload: bytes) -> str:
        body = bytes([len(payload), (offset >> 8) & 0xFF, offset & 0xFF, record_type]) + payload
        return ":" + (body + bytes([-sum(body) & 0xFF])).hex().upper()

    lines = []
    upper = None
    for position in range(0, len(data), 16):
        target = address + position
        if target >> 16 != upper:
            upper = target >> 16
            lines.append(record(0x04, 0, struct.pack(">H", upper)))
        lines.append(record(0x00, target & 0xFFFF, data[position : position + 16]))
    lines.append(record(0x05, 0, struct.pack(">I", address | 1)))
    lines.append(record(0x01, 0, b""))
    return "\n".join(lines) + "\n"


@pytest.fixture
def key() -> bytes:
    return DEFAULT_KEY


@pytest.fixture
def device() -> FakeBootloader:
    """A simulated device with the AES-128 key ``DEFAULT_KEY``."""
    return FakeBootloader()


@pytest.fixture
def transport(device) -> FakeTransport:
    return FakeTransport(device)


@pytest.fixture
def log() -> list[str]:
    return []


@pytest.fixture
def client(transport, log) -> BootloaderClient:
    return BootloaderClient(transport, log=log.append)
