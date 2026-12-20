"""Helpers shared by the firmware tests."""

from __future__ import annotations

import random
import re
import struct
from dataclasses import dataclass
from pathlib import Path

from emulator.stm32g030 import Stm32G030
from emulator.transport import EmulatorTransport
from rs485_flasher.firmware import FirmwareImage, UpdatePackage
from rs485_flasher.flasher import BootloaderClient, package_for_device
from rs485_flasher.protocol import DeviceInfo

ROOT = Path(__file__).resolve().parents[1]

#: Memory map of the bootloader (Core/Inc/defines.h).
SETTINGS_ADDRESS = 0x08003800
APP_ADDRESS = 0x08004000
APP_MAX_SIZE = 0x4000
RAM_END = 0x20002000


def c_defines(header: str) -> dict[str, int]:
    """Returns the numeric ``#define`` constants of a header in ``Core/Inc``.

    Only macros whose value is a single integer literal are returned; this is
    enough to compare the constants of the firmware with those of the PC
    software.
    """
    text = (ROOT / "Core" / "Inc" / header).read_text(encoding="utf-8")
    defines = {}
    for name, value in re.findall(r"^[ \t]*#define[ \t]+(\w+)[ \t]+\(?(0[xX][0-9a-fA-F]+|\d+)[uUlL]*\)?[ \t]*(?:/\*.*)?$",
                                  text, flags=re.M):
        defines[name] = int(value, 0)
    return defines


def make_app(size: int, seed: int = 0, *, address: int = APP_ADDRESS) -> bytes:
    """Builds a minimal but valid application image of exactly ``size`` bytes.

    The image has a plausible vector table and a reset handler that loops
    forever; the rest is random data, different for every ``seed``.
    """
    if size < 12:
        raise ValueError("an application needs at least 12 bytes")
    image = bytearray(random.Random(seed).randbytes(size))
    struct.pack_into("<II", image, 0, RAM_END, (address + 8) | 1)
    image[8:10] = b"\xfe\xe7"  # reset handler:  b .
    return bytes(image)


@dataclass(frozen=True)
class Firmware:
    """One build of the bootloader."""

    name: str
    elf: Path
    #: AES key compiled into the build, None if it was built without AES.
    key: bytes | None


class Bench:
    """An emulated device with the PC software connected to its RS-485 port."""

    def __init__(self, firmware: Firmware, **mcu_options) -> None:
        self.firmware = firmware
        if firmware.name == "secure":
            mcu_options.setdefault("bootloader_pages", 5)
        self.mcu = Stm32G030(**mcu_options)
        self.symbols = self.mcu.load_elf(firmware.elf)
        self.transport = EmulatorTransport(self.mcu)
        self.log: list[str] = []
        self.client = BootloaderClient(self.transport, log=self.log.append)

    # -- power ---------------------------------------------------------------- #

    def power_up(self, settle: float = 0.005) -> None:
        """Switches the device on and lets it initialise for ``settle`` seconds."""
        self.mcu.reset("power")
        if settle:
            self.mcu.run(settle)

    def wait_for_application(self, timeout: float) -> bool:
        """Runs the device until the application gets control."""
        return self.mcu.run(timeout, until=lambda: self.mcu.in_application)

    # -- PC software ---------------------------------------------------------- #

    def package(self, image: bytes, version: int = 0x010000) -> UpdatePackage:
        """Prepares an image the way the PC software does for this device."""
        return package_for_device(self.client.get_info(), FirmwareImage(image), key=self.firmware.key, version=version)

    def install(self, image: bytes, version: int = 0x010000, *, run: bool = False) -> DeviceInfo:
        """Performs a complete update with ``image``."""
        return self.client.flash(self.package(image, version), run=run)

    # -- inspection ----------------------------------------------------------- #

    def app_area(self, size: int = APP_MAX_SIZE) -> bytes:
        """Content of the application area of the Flash."""
        return self.mcu.read_memory(APP_ADDRESS, size)

    def settings(self) -> bytes:
        """Content of the boot settings record."""
        return self.mcu.read_memory(SETTINGS_ADDRESS, 32)

    @property
    def retries(self) -> int:
        """Number of requests the PC software had to repeat."""
        return sum("repeating" in line for line in self.log)
