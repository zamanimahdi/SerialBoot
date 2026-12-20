"""Model of the STM32G030F6 microcontroller for firmware tests without hardware.

The model executes the *real* firmware image (the ELF file produced by the
build) on an emulated Cortex-M0+ core (Unicorn engine) and provides the
peripherals the bootloader uses, modelled after the reference manual RM0454:

* RCC      clock switching (HSI16 / PLL), peripheral clock gates, reset flags
* FLASH    unlock sequence, page erase, double word programming, error flags
* CRC      configurable CRC unit with input / output bit reversal
* USART1   receive / transmit with the timing of the configured baud rate
* GPIO     output latches (LED on PA11, RS-485 direction on PA12)
* SysTick, NVIC, SCB (vector table offset, system reset request)

The model is deliberately strict. Whatever real hardware would silently
ignore or answer with a fault is recorded as a *violation* and makes the test
fail, for example:

* using a peripheral whose clock is not enabled,
* programming Flash that is not erased, or without the PG bit,
* erasing or programming the pages of the bootloader itself,
* transmitting while the RS-485 driver is disabled,
* accessing memory that does not exist (reported as :class:`EmulationError`).

Time is virtual: it advances with the number of executed instructions, so
the tests are deterministic and do not depend on the speed of the PC.
"""

from __future__ import annotations

import random
import struct
from collections import deque
from dataclasses import dataclass, field

from unicorn import UC_ARCH_ARM, UC_HOOK_BLOCK, UC_HOOK_MEM_WRITE, UC_MODE_MCLASS, UC_MODE_THUMB, Uc, UcError
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_PRIMASK,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_R12,
    UC_ARM_REG_SP,
    UC_ARM_REG_XPSR,
    UC_CPU_ARM_CORTEX_M0,
)

MASK32 = 0xFFFFFFFF


class EmulationError(Exception):
    """The firmware crashed: invalid memory access, invalid instruction, ..."""


class PowerCut(Exception):
    """Raised by :meth:`Stm32G030.run` when an injected power failure happened."""


def _reverse_bits(value: int, width: int) -> int:
    """Returns ``value`` with the order of its ``width`` bits reversed."""
    result = 0
    for _ in range(width):
        result = (result << 1) | (value & 1)
        value >>= 1
    return result


# --------------------------------------------------------------------------- #
# Peripherals
# --------------------------------------------------------------------------- #


class Peripheral:
    """Base class: a bank of 32-bit registers with byte and half-word access."""

    name = "?"
    #: Reset values of the registers that do not reset to zero.
    RESET: dict[int, int] = {}

    def __init__(self, mcu: Stm32G030) -> None:
        self.mcu = mcu
        self.regs: dict[int, int] = {}
        self.reset()

    def reset(self) -> None:
        """Puts the peripheral in its reset state."""
        self.regs = {}

    def clock_enabled(self) -> bool:
        """True if the peripheral clock is running (registers accessible)."""
        return True

    def peek32(self, offset: int) -> int:
        """Current value of a register, without side effects."""
        return self.regs.get(offset, self.RESET.get(offset, 0))

    def read32(self, offset: int) -> int:
        """Value returned for a 32-bit read access."""
        return self.peek32(offset)

    def write32(self, offset: int, value: int) -> None:
        """Effect of a 32-bit write access."""
        self.regs[offset] = value & MASK32

    def read(self, offset: int, size: int) -> int:
        """Read access of 1, 2 or 4 bytes."""
        shift = (offset & 3) * 8
        return (self.read32(offset & ~3) >> shift) & ((1 << (8 * size)) - 1)

    def write(self, offset: int, size: int, value: int) -> None:
        """Write access of 1, 2 or 4 bytes."""
        base = offset & ~3
        if size == 4:
            self.write32(base, value)
            return
        shift = (offset & 3) * 8
        mask = ((1 << (8 * size)) - 1) << shift
        self.write32(base, (self.peek32(base) & ~mask) | ((value << shift) & mask))

    def differences_from_reset(self) -> list[str]:
        """Registers whose value differs from the reset value."""
        return [
            f"{self.name}+0x{offset:02X} = 0x{value:08X}"
            for offset, value in sorted(self.regs.items())
            if value != self.RESET.get(offset, 0)
        ]


class Rcc(Peripheral):
    """Reset and clock control."""

    name = "RCC"
    CR, CFGR, PLLCFGR = 0x00, 0x08, 0x0C
    IOPRSTR, AHBRSTR, APBRSTR1, APBRSTR2 = 0x24, 0x28, 0x2C, 0x30
    IOPENR, AHBENR, APBENR1, APBENR2 = 0x34, 0x38, 0x3C, 0x40
    CSR = 0x60
    RESET = {CR: 0x00000500, PLLCFGR: 0x00001000, AHBENR: 0x00000100}

    CSR_RMVF = 1 << 23
    CSR_PINRSTF = 1 << 26
    CSR_PWRRSTF = 1 << 27
    CSR_SFTRSTF = 1 << 28

    HSI_HZ = 16_000_000
    HSE_HZ = 8_000_000

    def __init__(self, mcu: Stm32G030) -> None:
        self.reset_flags = 0  # survive a system reset, cleared by a power-on reset
        super().__init__(mcu)

    def write32(self, offset: int, value: int) -> None:
        if offset == self.CR:
            # The "ready" flags follow the "on" bits immediately
            value &= ~((1 << 10) | (1 << 17) | (1 << 25))
            value |= ((value >> 8) & 1) << 10  # HSION  -> HSIRDY
            value |= ((value >> 16) & 1) << 17  # HSEON  -> HSERDY
            value |= ((value >> 24) & 1) << 25  # PLLON  -> PLLRDY
        elif offset == self.CFGR:
            value = (value & ~(7 << 3)) | ((value & 7) << 3)  # SW -> SWS
        elif offset == self.CSR:
            if value & self.CSR_RMVF:
                self.reset_flags = 0
            value = (value & 1) | ((value & 1) << 1)  # LSION -> LSIRDY
        elif offset == self.AHBRSTR and value & (1 << 12):
            self.mcu.crc.reset()
        super().write32(offset, value)

    def read32(self, offset: int) -> int:
        if offset == self.CSR:
            return self.peek32(offset) | self.reset_flags
        return self.peek32(offset)

    def sysclk(self) -> float:
        """Frequency of the system clock in Hz."""
        source = (self.peek32(self.CFGR) >> 3) & 7
        if source == 0:  # HSISYS
            return self.HSI_HZ / (1 << ((self.peek32(self.CR) >> 11) & 7))
        if source == 1:  # HSE
            return self.HSE_HZ
        if source == 2:  # PLL
            pllcfgr = self.peek32(self.PLLCFGR)
            reference = self.HSE_HZ if (pllcfgr & 3) == 3 else self.HSI_HZ
            divider_m = ((pllcfgr >> 4) & 7) + 1
            multiplier_n = (pllcfgr >> 8) & 0x7F
            divider_r = ((pllcfgr >> 29) & 7) + 1
            return reference / divider_m * multiplier_n / divider_r
        self.mcu.violation(f"RCC: unsupported system clock source {source}")
        return self.HSI_HZ

    def hclk(self) -> float:
        """Frequency of the core / AHB clock in Hz."""
        prescaler = (self.peek32(self.CFGR) >> 8) & 0xF
        divider = 1 if prescaler < 8 else (2, 4, 8, 16, 64, 128, 256, 512)[prescaler - 8]
        return self.sysclk() / divider


class FlashController(Peripheral):
    """Flash interface: unlock, page erase and double word programming."""

    name = "FLASH"
    ACR, KEYR, SR, CR = 0x00, 0x08, 0x10, 0x14
    RESET = {ACR: 0x00040600, CR: 0xC0000000}

    KEY1, KEY2 = 0x45670123, 0xCDEF89AB
    SR_PROGERR, SR_WRPERR, SR_PGAERR, SR_SIZERR, SR_PGSERR = 1 << 3, 1 << 4, 1 << 5, 1 << 6, 1 << 7
    SR_CLEARABLE = 0x0000C3FB
    CR_PG, CR_PER, CR_MER1, CR_STRT, CR_LOCK = 1 << 0, 1 << 1, 1 << 2, 1 << 16, 1 << 31

    #: Duration of the operations (typical values of the data sheet).
    ERASE_TIME = 0.022
    PROGRAM_TIME = 0.000085

    def reset(self) -> None:
        super().reset()
        self._key_step = 0
        self._first_word: tuple[int, bytes] | None = None  # address, previous content

    def clock_enabled(self) -> bool:
        return bool(self.mcu.rcc.peek32(Rcc.AHBENR) & (1 << 8))

    @property
    def locked(self) -> bool:
        return bool(self.peek32(self.CR) & self.CR_LOCK)

    def write32(self, offset: int, value: int) -> None:
        if offset == self.KEYR:
            self._write_key(value)
        elif offset == self.SR:
            # Error flags are cleared by writing 1
            self.regs[self.SR] = self.peek32(self.SR) & ~(value & self.SR_CLEARABLE)
        elif offset == self.CR:
            self._write_control(value)
        else:
            super().write32(offset, value)

    def _write_key(self, value: int) -> None:
        if not self.locked:
            self.mcu.violation("FLASH: key written while the control register is unlocked")
            return
        if self._key_step == 0 and value == self.KEY1:
            self._key_step = 1
        elif self._key_step == 1 and value == self.KEY2:
            self._key_step = 0
            self.regs[self.CR] = self.peek32(self.CR) & ~self.CR_LOCK
        else:
            self._key_step = 0
            self.mcu.violation(f"FLASH: wrong unlock key 0x{value:08X}")

    def _write_control(self, value: int) -> None:
        current = self.peek32(self.CR)
        if current & self.CR_LOCK:
            if value != current:
                self.mcu.violation(f"FLASH: control register written (0x{value:08X}) while locked")
            return

        if value & self.CR_STRT:
            if value & self.CR_MER1:
                self.mcu.violation("FLASH: mass erase requested")
            elif value & self.CR_PER:
                self._erase_page((value >> 3) & 0x7F)
            else:
                self.mcu.violation("FLASH: STRT set without an erase operation selected")
            value &= ~self.CR_STRT  # the bit clears itself when the operation ends

        if not value & self.CR_PG and self._first_word is not None:
            self.mcu.violation("FLASH: PG cleared between the two words of a double word")
            self._first_word = None

        self.regs[self.CR] = value & MASK32

    def _erase_page(self, page: int) -> None:
        mcu = self.mcu
        if self.peek32(self.SR) & self.SR_CLEARABLE & ~1:
            self.regs[self.SR] = self.peek32(self.SR) | self.SR_PGSERR
            mcu.violation("FLASH: erase started while error flags of an earlier operation are set")
            return
        if page >= mcu.FLASH_SIZE // mcu.PAGE_SIZE:
            mcu.violation(f"FLASH: erase of page {page}, which does not exist")
            return
        if page in mcu.protected_pages:
            self.regs[self.SR] = self.peek32(self.SR) | self.SR_WRPERR
            mcu.violation(f"FLASH: erase of page {page}, which belongs to the bootloader")
            return
        if mcu.flash_operation("erase", mcu.FLASH_BASE + page * mcu.PAGE_SIZE):
            mcu.uc.mem_write(mcu.FLASH_BASE + page * mcu.PAGE_SIZE, b"\xFF" * mcu.PAGE_SIZE)
            mcu.stall(self.ERASE_TIME)

    def data_write(self, address: int, size: int, value: int) -> None:
        """A write access to the Flash memory itself (called before it is stored)."""
        mcu = self.mcu
        previous = bytes(mcu.uc.mem_read(address, size))

        if self.locked or not self.peek32(self.CR) & self.CR_PG:
            self.regs[self.SR] = self.peek32(self.SR) | self.SR_PGSERR
            mcu.violation(f"FLASH: write to 0x{address:08X} without unlocking / setting PG")
            return
        if size != 4:
            self.regs[self.SR] = self.peek32(self.SR) | self.SR_SIZERR
            mcu.violation(f"FLASH: {size}-byte write to 0x{address:08X} (only 32-bit writes are allowed)")
            return
        if (address - mcu.FLASH_BASE) // mcu.PAGE_SIZE in mcu.protected_pages:
            self.regs[self.SR] = self.peek32(self.SR) | self.SR_WRPERR
            mcu.violation(f"FLASH: write to 0x{address:08X}, which belongs to the bootloader")
            return

        if self._first_word is None:
            if address % 8:
                self.regs[self.SR] = self.peek32(self.SR) | self.SR_PGAERR
                mcu.violation(f"FLASH: first word of a double word written to 0x{address:08X}")
                return
            self._first_word = (address, previous)
            return

        first_address, first_previous = self._first_word
        self._first_word = None
        if address != first_address + 4:
            self.regs[self.SR] = self.peek32(self.SR) | self.SR_PGAERR
            mcu.violation(f"FLASH: second word written to 0x{address:08X} instead of 0x{first_address + 4:08X}")
            return

        new_first = bytes(mcu.uc.mem_read(first_address, 4))
        new_double_word = new_first + struct.pack("<I", value & MASK32)
        if first_previous + previous != b"\xFF" * 8 and new_double_word != bytes(8):
            self.regs[self.SR] = self.peek32(self.SR) | self.SR_PROGERR
            mcu.violation(f"FLASH: programming 0x{first_address:08X}, which is not erased")
            return

        if mcu.flash_operation("program", first_address):
            mcu.stall(self.PROGRAM_TIME)
        else:
            # Power failed before the double word was programmed: undo it
            mcu.undo_write(first_address, first_previous + previous)


class CrcUnit(Peripheral):
    """CRC calculation unit."""

    name = "CRC"
    DR, IDR, CR, INIT, POL = 0x00, 0x04, 0x08, 0x10, 0x14
    RESET = {DR: MASK32, INIT: MASK32, POL: 0x04C11DB7}

    def reset(self) -> None:
        super().reset()
        self.value = MASK32

    def clock_enabled(self) -> bool:
        return bool(self.mcu.rcc.peek32(Rcc.AHBENR) & (1 << 12))

    def write(self, offset: int, size: int, value: int) -> None:
        if (offset & ~3) != self.DR:
            super().write(offset, size, value)
            return
        if offset != self.DR:
            self.mcu.violation("CRC: data written to an unaligned address of the data register")
            return

        control = self.peek32(self.CR)
        if (control >> 3) & 3:
            self.mcu.violation("CRC: polynomial sizes other than 32 bits are not modelled")
        reverse_input = (control >> 5) & 3
        bits = 8 * size
        if reverse_input == 1:  # by byte
            value = sum(_reverse_bits((value >> (8 * i)) & 0xFF, 8) << (8 * i) for i in range(size))
        elif reverse_input == 2:  # by half-word
            if size == 1:
                self.mcu.violation("CRC: byte write with half-word input reversal")
            value = sum(_reverse_bits((value >> (16 * i)) & 0xFFFF, 16) << (16 * i) for i in range(size // 2))
        elif reverse_input == 3:  # by word
            if size != 4:
                self.mcu.violation("CRC: byte or half-word write with word input reversal")
            value = _reverse_bits(value, bits)

        polynomial = self.peek32(self.POL)
        crc = self.value
        for bit in range(bits - 1, -1, -1):
            feedback = ((crc >> 31) ^ (value >> bit)) & 1
            crc = (crc << 1) & MASK32
            if feedback:
                crc ^= polynomial
        self.value = crc

    def read32(self, offset: int) -> int:
        if offset == self.DR:
            return _reverse_bits(self.value, 32) if self.peek32(self.CR) & (1 << 7) else self.value
        return self.peek32(offset)

    def write32(self, offset: int, value: int) -> None:
        if offset == self.CR:
            if value & 1:  # RESET: reload the initial value (the bit clears itself)
                self.value = self.peek32(self.INIT)
            value &= ~1
        super().write32(offset, value)


class Gpio(Peripheral):
    """General purpose I/O port (output latch only)."""

    MODER, IDR, ODR, BSRR, BRR = 0x00, 0x10, 0x14, 0x18, 0x28

    def __init__(self, mcu: Stm32G030, name: str, enable_bit: int, moder_reset: int) -> None:
        self.name = name
        self._enable_bit = enable_bit
        self.RESET = {self.MODER: moder_reset}
        super().__init__(mcu)

    def clock_enabled(self) -> bool:
        return bool(self.mcu.rcc.peek32(Rcc.IOPENR) & (1 << self._enable_bit))

    @property
    def output(self) -> int:
        """Content of the output data register."""
        return self.peek32(self.ODR)

    def read32(self, offset: int) -> int:
        if offset == self.IDR:
            return self.output  # the pins follow the output latch
        return self.peek32(offset)

    def write32(self, offset: int, value: int) -> None:
        if offset == self.BSRR:
            self._set_output((self.output | (value & 0xFFFF)) & ~(value >> 16))
        elif offset == self.BRR:
            self._set_output(self.output & ~(value & 0xFFFF))
        elif offset == self.ODR:
            self._set_output(value & 0xFFFF)
        else:
            super().write32(offset, value)

    def _set_output(self, value: int) -> None:
        previous = self.output
        self.regs[self.ODR] = value & 0xFFFF
        if value != previous:
            self.mcu.gpio_changed(self, previous, value)


class Usart(Peripheral):
    """USART1 in asynchronous mode."""

    name = "USART1"
    CR1, CR2, CR3, BRR, RQR, ISR, ICR, RDR, TDR = 0x00, 0x04, 0x08, 0x0C, 0x18, 0x1C, 0x20, 0x24, 0x28

    PE, FE, NE, ORE, RXNE, TC, TXE = 1 << 0, 1 << 1, 1 << 2, 1 << 3, 1 << 5, 1 << 6, 1 << 7
    TEACK, REACK = 1 << 21, 1 << 22
    CR1_UE, CR1_RE, CR1_TE, CR1_RXNEIE = 1 << 0, 1 << 2, 1 << 3, 1 << 5

    def reset(self) -> None:
        super().reset()
        self.flags = 0  # PE, FE, NE, ORE, RXNE
        self.rdr = 0
        self.tx_busy_until = 0.0

    def clock_enabled(self) -> bool:
        return bool(self.mcu.rcc.peek32(Rcc.APBENR2) & (1 << 14))

    # -- configuration -------------------------------------------------------- #

    @property
    def enabled(self) -> bool:
        return bool(self.peek32(self.CR1) & self.CR1_UE)

    def baudrate(self) -> float:
        """Configured baud rate (oversampling by 16)."""
        divider = self.peek32(self.BRR)
        return self.mcu.rcc.hclk() / divider if divider else 0.0

    def frame_bits(self) -> int:
        """Bits per character on the wire: start + data (+ parity) + stop."""
        control = self.peek32(self.CR1)
        word_length = 9 if control & (1 << 12) else 8
        return 1 + word_length + 1

    def byte_time(self) -> float:
        """Duration of one character in seconds."""
        baudrate = self.baudrate()
        return self.frame_bits() / baudrate if baudrate else 0.0

    # -- register access ------------------------------------------------------ #

    def read(self, offset: int, size: int) -> int:
        if (offset & ~3) == self.RDR:
            self.flags &= ~self.RXNE
            return self.rdr & ((1 << (8 * size)) - 1)
        return super().read(offset, size)

    def read32(self, offset: int) -> int:
        if offset == self.ISR:
            control = self.peek32(self.CR1)
            status = self.flags | self.TXE
            if self.mcu.time >= self.tx_busy_until:
                status |= self.TC
            if control & self.CR1_UE and control & self.CR1_TE:
                status |= self.TEACK
            if control & self.CR1_UE and control & self.CR1_RE:
                status |= self.REACK
            return status
        return self.peek32(offset)

    def write(self, offset: int, size: int, value: int) -> None:
        if (offset & ~3) == self.TDR:
            self._transmit(value & 0xFF)
            return
        super().write(offset, size, value)

    def write32(self, offset: int, value: int) -> None:
        if offset == self.ICR:
            self.flags &= ~(value & (self.PE | self.FE | self.NE | self.ORE))
        elif offset == self.RQR:
            if value & (1 << 3):  # RXFRQ: flush the received data
                self.flags &= ~self.RXNE
        else:
            super().write32(offset, value)

    # -- data ----------------------------------------------------------------- #

    def _transmit(self, byte: int) -> None:
        mcu = self.mcu
        control = self.peek32(self.CR1)
        if not (control & self.CR1_UE and control & self.CR1_TE):
            mcu.violation("USART1: data written while the transmitter is disabled")
            return
        if not mcu.rs485_driver_enabled:
            mcu.violation("USART1: byte transmitted while the RS-485 driver is disabled")
        start = max(mcu.time, self.tx_busy_until)
        self.tx_busy_until = start + (self.byte_time() if mcu.uart_realtime else 0.0)
        mcu.byte_transmitted(self.tx_busy_until, byte)

    def receive(self, byte: int, errors: int = 0) -> None:
        """A character arrives on the RX pin."""
        mcu = self.mcu
        control = self.peek32(self.CR1)
        if not (control & self.CR1_UE and control & self.CR1_RE):
            return  # receiver off: the character is lost
        if mcu.rs485_driver_enabled:
            mcu.rx_dropped_while_transmitting += 1
            return  # the transceiver is transmitting: its receiver is disabled
        if self.flags & self.RXNE:
            self.flags |= self.ORE  # the previous character was not read in time
            mcu.rx_overruns += 1
            return
        self.rdr = byte
        self.flags |= self.RXNE | (errors & (self.PE | self.FE | self.NE))

    def interrupt_active(self) -> bool:
        """Level of the interrupt line to the NVIC."""
        control = self.peek32(self.CR1)
        return bool(control & self.CR1_UE and control & self.CR1_RXNEIE and self.flags & (self.RXNE | self.ORE))


class Ignored(Peripheral):
    """A peripheral whose registers are plain storage (PWR, SYSCFG, IWDG, ...)."""

    def __init__(self, mcu: Stm32G030, name: str) -> None:
        self.name = name
        super().__init__(mcu)


# --------------------------------------------------------------------------- #
# The microcontroller
# --------------------------------------------------------------------------- #


@dataclass
class AppEntry:
    """State of the machine at the moment the application got control."""

    pc: int
    stack_pointer: int
    vector_table: int
    interrupts_masked: bool
    time: float
    #: Everything that differs from the state after a reset (must be empty).
    hardware_differences: list[str] = field(default_factory=list)


class Stm32G030:
    """STM32G030F6: 32 KB Flash, 8 KB RAM, Cortex-M0+."""

    FLASH_BASE = 0x08000000
    FLASH_SIZE = 0x8000
    PAGE_SIZE = 0x800
    RAM_BASE = 0x20000000
    RAM_SIZE = 0x2000
    SYSTEM_MEMORY = 0x1FFF7000
    UID_ADDRESS = 0x1FFF7590
    FLASH_SIZE_ADDRESS = 0x1FFF75E0

    #: 96-bit unique device identifier of the emulated chip.
    UID = bytes.fromhex("3100 2A00 0E50 4D4B 3632 3220".replace(" ", ""))

    SYSTICK_EXCEPTION = 15
    USART1_IRQ = 27

    #: Instructions executed between two looks at the clock and the interrupts.
    SLICE = 400

    def __init__(
        self,
        *,
        app_address: int = 0x08004000,
        bootloader_pages: int = 7,
        cycles_per_instruction: int = 8,
        uart_realtime: bool = True,
        seed: int = 1,
    ) -> None:
        """
        Args:
            app_address: Start of the application; code running at or above
                this address is "the application".
            bootloader_pages: Number of Flash pages that hold the bootloader
                and must never be erased or programmed by the firmware.
            cycles_per_instruction: Clock cycles charged per instruction. The
                real average is about 2; with a higher value the emulated CPU is
                slower than the real one, which makes the timing tests harder
                to pass and the emulation faster.
            uart_realtime: True: transmitting a character takes the time given
                by the baud rate. False: characters are transmitted instantly.
            seed: Seed of the random content of the RAM after a power-up.
        """
        self.app_address = app_address
        self.protected_pages = range(bootloader_pages)
        self.cycles_per_instruction = cycles_per_instruction
        self.uart_realtime = uart_realtime
        self._random = random.Random(seed)

        # -- observable state ------------------------------------------------ #
        self.time = 0.0  # seconds since the creation of the model
        self.cycles = 0  # core clock cycles since the last reset
        self.violations: list[str] = []
        self.events: list[tuple] = []  # ("reset", kind, time), ("app_entry", time), ("led"/"dir", level, time)
        self.reset_count = 0
        self.app_entry: AppEntry | None = None
        self.rx_overruns = 0
        self.rx_dropped_while_transmitting = 0
        self.watchdog_reloads = 0
        self.watchdog_max_gap = 0.0  # longest time between two reloads since the last reset
        self._watchdog_reload_time = 0.0
        self.flash_operations = 0
        #: Raise :class:`PowerCut` instead of executing Flash operation number N (1-based).
        self.power_cut_at_operation: int | None = None
        self.strict = True

        # -- CPU and memory -------------------------------------------------- #
        uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M0)
        self.uc = uc
        uc.mem_map(self.FLASH_BASE, self.FLASH_SIZE)
        uc.mem_write(self.FLASH_BASE, b"\xFF" * self.FLASH_SIZE)
        uc.mem_map(self.RAM_BASE, self.RAM_SIZE)
        uc.mem_map(self.SYSTEM_MEMORY, 0x1000)
        uc.mem_write(self.UID_ADDRESS, self.UID)
        uc.mem_write(self.FLASH_SIZE_ADDRESS, struct.pack("<I", self.FLASH_SIZE // 1024))

        # -- peripherals ----------------------------------------------------- #
        self.rcc = Rcc(self)
        self.flash = FlashController(self)
        self.crc = CrcUnit(self)
        self.gpioa = Gpio(self, "GPIOA", 0, 0xEBFFFFFF)
        self.gpiob = Gpio(self, "GPIOB", 1, 0xFFFFFFFF)
        self.usart1 = Usart(self)
        self._peripherals: dict[int, Peripheral] = {
            0x40021000: self.rcc,
            0x40022000: self.flash,
            0x40023000: self.crc,
            0x50000000: self.gpioa,
            0x50000400: self.gpiob,
            0x40013800: self.usart1,
            0x40003000: Ignored(self, "IWDG"),
            0x40007000: Ignored(self, "PWR"),
            0x40010000: Ignored(self, "SYSCFG"),
        }
        uc.mmio_map(0x40000000, 0x30000, self._mmio_read, 0x40000000, self._mmio_write, 0x40000000)
        uc.mmio_map(0x50000000, 0x2000, self._mmio_read, 0x50000000, self._mmio_write, 0x50000000)
        uc.mmio_map(0xE000E000, 0x1000, self._scs_read, None, self._scs_write, None)
        uc.hook_add(UC_HOOK_MEM_WRITE, self._flash_write_hook,
                    begin=self.FLASH_BASE, end=self.FLASH_BASE + self.FLASH_SIZE - 1)
        self._app_hook = None

        # -- system control space --------------------------------------------- #
        self._reset_core_peripherals()

        # -- UART lines -------------------------------------------------------- #
        self._rx_queue: deque[tuple[float, int, int]] = deque()  # arrival time, character, error flags
        self._rx_scheduled_until = 0.0
        self._tx_log: deque[tuple[float, int]] = deque()  # end of transmission, character
        self.transmitted = bytearray()  # every character ever transmitted

        self._stop = False
        self._reset_request = False
        self._power_cut = False
        self._pending_undo: tuple[int, bytes] | None = None
        self._stall_seconds = 0.0
        self._active: list[tuple[int, int]] = []  # exception number, priority

    # ======================================================================= #
    # Loading and inspecting memory
    # ======================================================================= #

    def load_flash(self, address: int, data: bytes) -> None:
        """Programs the Flash directly, like a debug probe would."""
        if not (self.FLASH_BASE <= address and address + len(data) <= self.FLASH_BASE + self.FLASH_SIZE):
            raise ValueError("data outside the Flash memory")
        self.uc.mem_write(address, bytes(data))

    def erase_flash(self, address: int | None = None, size: int | None = None) -> None:
        """Erases a range of the Flash directly (default: the whole Flash)."""
        address = self.FLASH_BASE if address is None else address
        size = self.FLASH_BASE + self.FLASH_SIZE - address if size is None else size
        self.uc.mem_write(address, b"\xFF" * size)

    def read_memory(self, address: int, size: int) -> bytes:
        """Reads Flash or RAM."""
        return bytes(self.uc.mem_read(address, size))

    def write_memory(self, address: int, data: bytes) -> None:
        """Writes RAM (or Flash, without any check)."""
        self.uc.mem_write(address, bytes(data))

    def load_elf(self, path) -> dict[str, int]:
        """Programs the loadable segments of an ELF file into the Flash.

        Returns:
            The symbol table of the file: name -> address.
        """
        from elftools.elf.elffile import ELFFile

        symbols: dict[str, int] = {}
        with open(path, "rb") as file:
            elf = ELFFile(file)
            for segment in elf.iter_segments():
                if segment["p_type"] == "PT_LOAD" and segment["p_filesz"]:
                    self.load_flash(segment["p_paddr"], segment.data())
            table = elf.get_section_by_name(".symtab")
            if table is not None:
                for symbol in table.iter_symbols():
                    if symbol.name:
                        symbols[symbol.name] = symbol["st_value"]
        return symbols

    # ======================================================================= #
    # Reset
    # ======================================================================= #

    def reset(self, kind: str = "power") -> None:
        """Resets the microcontroller.

        Args:
            kind: ``"power"``: power-on reset, the RAM gets random content;
                ``"pin"``: reset pin, the RAM keeps its content;
                ``"software"``: reset requested by the firmware.
        """
        if kind == "power":
            self.uc.mem_write(self.RAM_BASE, self._random.randbytes(self.RAM_SIZE))
            self.rcc.reset_flags = Rcc.CSR_PWRRSTF | Rcc.CSR_PINRSTF
        elif kind == "pin":
            self.rcc.reset_flags |= Rcc.CSR_PINRSTF
        elif kind == "software":
            self.rcc.reset_flags |= Rcc.CSR_SFTRSTF | Rcc.CSR_PINRSTF
        else:
            raise ValueError(f"unknown reset kind '{kind}'")

        for peripheral in self._peripherals.values():
            peripheral.reset()
        self._reset_core_peripherals()
        # Characters that were completely sent before the reset still reach the
        # other end; a character that was being sent is cut off
        self._tx_log = deque(entry for entry in self._tx_log if entry[0] <= self.time)
        self._active = []
        self._reset_request = False
        self._power_cut = False
        self._pending_undo = None
        self._stall_seconds = 0.0
        self.cycles = 0
        self.app_entry = None
        self.watchdog_max_gap = 0.0
        self._watchdog_reload_time = self.time
        self.reset_count += 1
        self.events.append(("reset", kind, self.time))

        uc = self.uc
        stack_pointer, reset_handler = struct.unpack("<II", self.read_memory(self.FLASH_BASE, 8))
        for register in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R12):
            uc.reg_write(register, 0)
        uc.reg_write(UC_ARM_REG_SP, stack_pointer)
        uc.reg_write(UC_ARM_REG_LR, MASK32)
        uc.reg_write(UC_ARM_REG_PC, reset_handler & ~1)
        uc.reg_write(UC_ARM_REG_XPSR, 0x01000000)
        uc.reg_write(UC_ARM_REG_PRIMASK, 0)
        uc.ctl_flush_tb()

        if self._app_hook is None:
            self._app_hook = uc.hook_add(UC_HOOK_BLOCK, self._application_block_hook,
                                         begin=self.app_address, end=self.FLASH_BASE + self.FLASH_SIZE - 1)

    def _reset_core_peripherals(self) -> None:
        self.systick_ctrl = 0
        self.systick_load = 0
        self._systick_wrap_at = 0
        self._systick_countflag = False
        self._systick_pending = False
        self.nvic_enable = 0
        self.nvic_pending = 0
        self._nvic_priority = [0] * 8
        self._shpr = {0xD1C: 0, 0xD20: 0}
        self.vtor = 0
        self._scb = {}

    # ======================================================================= #
    # Running
    # ======================================================================= #

    @property
    def in_application(self) -> bool:
        """True once the application got control after the last reset."""
        return self.app_entry is not None

    @property
    def rs485_driver_enabled(self) -> bool:
        """Level of the RS-485 direction pin PA12 (high = transmit)."""
        return bool(self.gpioa.output & (1 << 12))

    @property
    def led_on(self) -> bool:
        """Level of the LED pin PA11."""
        return bool(self.gpioa.output & (1 << 11))

    def run(self, duration: float | None = None, *, until=None) -> bool:
        """Executes the firmware.

        Args:
            duration: Virtual time to run, in seconds (None: no time limit).
            until: Optional callable; the run stops as soon as it returns True.

        Returns:
            True if ``until`` became true, False if the time ran out.

        Raises:
            EmulationError: If the firmware crashed.
            PowerCut: If the injected power failure happened (the model must
                then be reset with ``reset("power")``).
        """
        if duration is None and until is None:
            raise ValueError("either a duration or a stop condition is required")
        deadline = None if duration is None else self.time + duration
        while True:
            if until is not None and until():
                return True
            if deadline is not None and self.time >= deadline:
                return False
            self._run_slice()

    def _run_slice(self) -> None:
        uc = self.uc
        self._process_time_events()
        self._deliver_interrupt()

        pc = uc.reg_read(UC_ARM_REG_PC)
        try:
            uc.emu_start(pc | 1, 0, count=self.SLICE)
        except UcError as error:
            fault_pc = uc.reg_read(UC_ARM_REG_PC)
            if self._active and fault_pc >= 0xFFFFFFF0:
                self._exception_return()  # the handler returned with EXC_RETURN
            else:
                raise EmulationError(
                    f"CPU fault ({error}) at pc=0x{fault_pc:08X}, started from 0x{pc:08X}, "
                    f"sp=0x{uc.reg_read(UC_ARM_REG_SP):08X}, lr=0x{uc.reg_read(UC_ARM_REG_LR):08X}"
                ) from None

        if self._pending_undo is not None:
            address, content = self._pending_undo
            self._pending_undo = None
            uc.mem_write(address, content)

        executed = self.SLICE * self.cycles_per_instruction
        hclk = self.rcc.hclk()
        stall_cycles = int(self._stall_seconds * hclk)
        self._stall_seconds = 0.0
        self.cycles += executed + stall_cycles
        self.time += (executed + stall_cycles) / hclk

        if self._power_cut:
            raise PowerCut(f"power failed at Flash operation {self.flash_operations + 1}")
        if self._reset_request:
            self.reset("software")

    def stall(self, seconds: float) -> None:
        """The CPU is stalled for ``seconds`` (Flash erase / program)."""
        self._stall_seconds += seconds

    # ======================================================================= #
    # Callbacks of the peripherals
    # ======================================================================= #

    def violation(self, message: str) -> None:
        """Records something real hardware would not have tolerated."""
        self.violations.append(f"[{self.time * 1000:10.3f} ms] {message}")

    def assert_clean(self) -> None:
        """Fails the test if the firmware misused the hardware."""
        if self.violations:
            raise AssertionError("the firmware misused the hardware:\n  " + "\n  ".join(self.violations))

    def gpio_changed(self, port: Gpio, previous: int, value: int) -> None:
        if port is self.gpioa:
            changed = previous ^ value
            if changed & (1 << 11):
                self.events.append(("led", bool(value & (1 << 11)), self.time))
            if changed & (1 << 12):
                self.events.append(("dir", bool(value & (1 << 12)), self.time))

    def byte_transmitted(self, end_time: float, byte: int) -> None:
        self._tx_log.append((end_time, byte))
        self.transmitted.append(byte)

    def flash_operation(self, kind: str, address: int) -> bool:
        """Counts a Flash operation; returns False if the power fails instead."""
        if self.power_cut_at_operation is not None and self.flash_operations + 1 >= self.power_cut_at_operation:
            self._power_cut = True
            self.uc.emu_stop()
            return False
        self.flash_operations += 1
        return True

    def undo_write(self, address: int, content: bytes) -> None:
        """Restores Flash content once the instruction in progress has finished."""
        self._pending_undo = (address, content)

    # ======================================================================= #
    # UART lines (the far end of the RS-485 bus)
    # ======================================================================= #

    def uart_send(self, data: bytes, *, byte_time: float | None = None, errors: int = 0) -> None:
        """Puts characters on the RX line of the device.

        Args:
            data: Characters to send; they follow each other without a gap.
            byte_time: Duration of one character; default: 11 bits at 57600 baud.
            errors: USART error flags (Usart.PE / FE / NE) to attach to every character.
        """
        if byte_time is None:
            byte_time = 11 / 57600
        start = max(self.time, self._rx_scheduled_until)
        for byte in data:
            start += byte_time
            self._rx_queue.append((start, byte, errors))
        self._rx_scheduled_until = start

    def uart_receive(self) -> bytes:
        """Returns the characters the device has completely transmitted so far."""
        received = bytearray()
        while self._tx_log and self._tx_log[0][0] <= self.time:
            received.append(self._tx_log.popleft()[1])
        return bytes(received)

    @property
    def uart_idle(self) -> bool:
        """True if no character is on its way in either direction."""
        return not self._rx_queue and not self._tx_log

    # ======================================================================= #
    # Time, SysTick and interrupts
    # ======================================================================= #

    def _process_time_events(self) -> None:
        # SysTick: a 24-bit down counter clocked by the core clock
        if self.systick_ctrl & 1:
            period = self.systick_load + 1
            while self.cycles >= self._systick_wrap_at:
                self._systick_countflag = True
                if self.systick_ctrl & 2:
                    self._systick_pending = True
                self._systick_wrap_at += period

        # Characters arriving on the RX line
        while self._rx_queue and self._rx_queue[0][0] <= self.time:
            _arrival, byte, errors = self._rx_queue.popleft()
            self.usart1.receive(byte, errors)

    def _deliver_interrupt(self) -> None:
        if self.uc.reg_read(UC_ARM_REG_PRIMASK) & 1:
            return

        best: tuple[int, int] | None = None  # priority, exception number
        if self._systick_pending:
            best = ((self._shpr[0xD20] >> 30) & 3, self.SYSTICK_EXCEPTION)

        pending = self.nvic_pending
        if self.usart1.interrupt_active():
            pending |= 1 << self.USART1_IRQ
        pending &= self.nvic_enable
        irq = 0
        while pending:
            if pending & 1:
                priority = (self._nvic_priority[irq // 4] >> (8 * (irq % 4) + 6)) & 3
                if best is None or (priority, irq + 16) < best:
                    best = (priority, irq + 16)
            pending >>= 1
            irq += 1

        if best is None:
            return
        priority, number = best
        if self._active and priority >= self._active[-1][1]:
            return  # an exception of the same or a higher priority is running

        if number == self.SYSTICK_EXCEPTION:
            self._systick_pending = False
        else:
            self.nvic_pending &= ~(1 << (number - 16))
        self._exception_entry(number, priority)

    def _exception_entry(self, number: int, priority: int) -> None:
        uc = self.uc
        stack_pointer = uc.reg_read(UC_ARM_REG_SP)
        xpsr = (uc.reg_read(UC_ARM_REG_XPSR) | 0x01000000) & ~(1 << 9)
        frame_pointer = stack_pointer - 32
        if frame_pointer & 4:  # the frame is aligned on 8 bytes
            frame_pointer -= 4
            xpsr |= 1 << 9
        frame = struct.pack(
            "<8I",
            uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1), uc.reg_read(UC_ARM_REG_R2),
            uc.reg_read(UC_ARM_REG_R3), uc.reg_read(UC_ARM_REG_R12), uc.reg_read(UC_ARM_REG_LR),
            uc.reg_read(UC_ARM_REG_PC), xpsr,
        )
        try:
            uc.mem_write(frame_pointer, frame)
        except UcError:
            raise EmulationError(f"stack overflow: exception frame at 0x{frame_pointer:08X}") from None

        vector_base = self.vtor if self.vtor else self.FLASH_BASE
        (handler,) = struct.unpack("<I", self.read_memory(vector_base + 4 * number, 4))
        uc.reg_write(UC_ARM_REG_SP, frame_pointer)
        uc.reg_write(UC_ARM_REG_LR, 0xFFFFFFF1 if self._active else 0xFFFFFFF9)
        uc.reg_write(UC_ARM_REG_PC, handler & ~1)
        self._active.append((number, priority))

    def _exception_return(self) -> None:
        uc = self.uc
        stack_pointer = uc.reg_read(UC_ARM_REG_SP)
        r0, r1, r2, r3, r12, lr, pc, xpsr = struct.unpack("<8I", self.read_memory(stack_pointer, 32))
        stack_pointer += 32
        if xpsr & (1 << 9):
            stack_pointer += 4
        uc.reg_write(UC_ARM_REG_R0, r0)
        uc.reg_write(UC_ARM_REG_R1, r1)
        uc.reg_write(UC_ARM_REG_R2, r2)
        uc.reg_write(UC_ARM_REG_R3, r3)
        uc.reg_write(UC_ARM_REG_R12, r12)
        uc.reg_write(UC_ARM_REG_LR, lr)
        uc.reg_write(UC_ARM_REG_SP, stack_pointer)
        uc.reg_write(UC_ARM_REG_XPSR, (xpsr & ~(1 << 9)) | 0x01000000)
        uc.reg_write(UC_ARM_REG_PC, pc & ~1)
        self._active.pop()

    # ======================================================================= #
    # Memory mapped I/O
    # ======================================================================= #

    def _find_peripheral(self, address: int, access: str) -> Peripheral | None:
        peripheral = self._peripherals.get(address & ~0x3FF)
        if peripheral is None:
            if self.strict and not self.in_application:
                self.violation(f"{access} of unknown peripheral register 0x{address:08X}")
            return None
        if not peripheral.clock_enabled():
            if self.strict and not self.in_application:
                self.violation(f"{access} of {peripheral.name} register 0x{address:08X} while its clock is off")
            return None
        return peripheral

    def _mmio_read(self, _uc, offset: int, size: int, base: int) -> int:
        address = base + offset
        peripheral = self._find_peripheral(address, "read")
        return peripheral.read(address & 0x3FF, size) if peripheral is not None else 0

    def _mmio_write(self, _uc, offset: int, size: int, value: int, base: int) -> None:
        address = base + offset
        peripheral = self._find_peripheral(address, "write")
        if peripheral is None:
            return
        if peripheral.name == "IWDG" and (address & 0x3FF) == 0 and (value & 0xFFFF) == 0xAAAA:
            self.watchdog_reloads += 1
            self.watchdog_max_gap = max(self.watchdog_max_gap, self.time - self._watchdog_reload_time)
            self._watchdog_reload_time = self.time
        peripheral.write(address & 0x3FF, size, value & ((1 << (8 * size)) - 1))

    def _flash_write_hook(self, _uc, _access, address: int, size: int, value: int, _user) -> None:
        self.flash.data_write(address, size, value & ((1 << (8 * size)) - 1))

    def _application_block_hook(self, uc, address: int, _size: int, _user) -> None:
        if self.app_entry is None:
            self.app_entry = AppEntry(
                pc=address,
                stack_pointer=uc.reg_read(UC_ARM_REG_SP),
                vector_table=self.vtor,
                interrupts_masked=bool(uc.reg_read(UC_ARM_REG_PRIMASK) & 1),
                time=self.time,
                hardware_differences=self.hardware_differences(),
            )
            self.events.append(("app_entry", self.time))
        # The hook is only needed for the first block; it slows the application down
        if self._app_hook is not None:
            uc.hook_del(self._app_hook)
            self._app_hook = None

    def hardware_differences(self) -> list[str]:
        """Everything that differs from the state right after a reset."""
        differences: list[str] = []
        for peripheral in (self.rcc, self.flash, self.crc, self.gpioa, self.gpiob, self.usart1):
            differences += peripheral.differences_from_reset()
        if self.systick_ctrl:
            differences.append(f"SysTick CTRL = 0x{self.systick_ctrl:X}")
        if self.nvic_enable:
            differences.append(f"NVIC enabled interrupts = 0x{self.nvic_enable:08X}")
        if self.nvic_pending or self._systick_pending or self.usart1.interrupt_active():
            differences.append("an interrupt is pending")
        if self._active:
            differences.append("the jump was made from an exception handler")
        return differences

    # -- system control space: SysTick, NVIC, SCB ------------------------------ #

    def _scs_read(self, _uc, offset: int, size: int, _user) -> int:
        shift = (offset & 3) * 8
        return (self._scs_read32(offset & ~3) >> shift) & ((1 << (8 * size)) - 1)

    def _scs_read32(self, offset: int) -> int:
        if offset == 0x010:  # SysTick CTRL: reading clears COUNTFLAG
            value = self.systick_ctrl | (0x10000 if self._systick_countflag else 0)
            self._systick_countflag = False
            return value
        if offset == 0x014:
            return self.systick_load
        if offset == 0x018:  # SysTick VAL
            if not self.systick_ctrl & 1:
                return 0
            return max(0, min(self.systick_load, self._systick_wrap_at - self.cycles))
        if offset in (0x100, 0x180):
            return self.nvic_enable
        if offset in (0x200, 0x280):
            return self.nvic_pending
        if 0x400 <= offset < 0x420:
            return self._nvic_priority[(offset - 0x400) // 4]
        if offset == 0xD00:  # CPUID: Cortex-M0+
            return 0x410CC601
        if offset == 0xD04:  # ICSR
            return (1 << 26) if self._systick_pending else 0
        if offset == 0xD08:
            return self.vtor
        if offset == 0xD0C:  # AIRCR
            return 0xFA050000
        if offset in self._shpr:
            return self._shpr[offset]
        return self._scb.get(offset, 0)

    def _scs_write(self, uc, offset: int, size: int, value: int, _user) -> None:
        if size != 4:
            shift = (offset & 3) * 8
            mask = ((1 << (8 * size)) - 1) << shift
            value = (self._scs_read32(offset & ~3) & ~mask) | ((value << shift) & mask)
            offset &= ~3
        value &= MASK32

        if offset == 0x010:  # SysTick CTRL
            if value & 1 and not self.systick_ctrl & 1:
                self._systick_wrap_at = self.cycles + self.systick_load + 1
            self.systick_ctrl = value & 7
        elif offset == 0x014:
            self.systick_load = value & 0xFFFFFF
        elif offset == 0x018:  # any write clears the counter and COUNTFLAG
            self._systick_countflag = False
            self._systick_wrap_at = self.cycles + self.systick_load + 1
        elif offset == 0x100:
            self.nvic_enable |= value
        elif offset == 0x180:
            self.nvic_enable &= ~value
        elif offset == 0x200:
            self.nvic_pending |= value
        elif offset == 0x280:
            self.nvic_pending &= ~value
        elif 0x400 <= offset < 0x420:
            self._nvic_priority[(offset - 0x400) // 4] = value
        elif offset == 0xD04:  # ICSR
            if value & (1 << 25):
                self._systick_pending = False
            if value & (1 << 26):
                self._systick_pending = True
        elif offset == 0xD08:
            self.vtor = value & 0xFFFFFF80
        elif offset == 0xD0C:  # AIRCR
            if (value >> 16) == 0x05FA and value & (1 << 2):
                self._reset_request = True
                uc.emu_stop()
        elif offset in self._shpr:
            self._shpr[offset] = value
        else:
            self._scb[offset] = value
