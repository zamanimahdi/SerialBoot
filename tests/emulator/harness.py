"""Calls single C functions of the firmware libraries on an emulated Cortex-M0+.

The portable libraries (``aes.c``, ``aes_ccm.c``, the software CRC of
``crc32.c``) are compiled with the same compiler and options as the firmware,
linked without any startup code and loaded into a bare CPU model. A test then
calls a function by name, exactly as C code would, and inspects the result.
This checks the code that really runs on the microcontroller, including
everything that depends on the compiler and the instruction set.
"""

from __future__ import annotations

import struct

from elftools.elf.elffile import ELFFile
from unicorn import UC_ARCH_ARM, UC_MODE_MCLASS, UC_MODE_THUMB, Uc, UcError
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_SP,
    UC_CPU_ARM_CORTEX_M0,
)


class CFunctionHarness:
    """A Cortex-M0+ with nothing but memory, loaded with a library image."""

    ROM_BASE = 0x08000000
    ROM_SIZE = 0x10000
    RAM_BASE = 0x20000000
    RAM_SIZE = 0x8000
    #: Bytes kept free for the stack of the called functions.
    STACK_SIZE = 0x1000

    def __init__(self, elf_path) -> None:
        """Loads the image built with ``harness.ld`` (see ``conftest.py``)."""
        uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M0)
        uc.mem_map(self.ROM_BASE, self.ROM_SIZE)
        uc.mem_map(self.RAM_BASE, self.RAM_SIZE)
        self.uc = uc

        self.symbols: dict[str, int] = {}
        with open(elf_path, "rb") as file:
            elf = ELFFile(file)
            for segment in elf.iter_segments():
                if segment["p_type"] == "PT_LOAD" and segment["p_filesz"]:
                    uc.mem_write(segment["p_paddr"], segment.data())
            for symbol in elf.get_section_by_name(".symtab").iter_symbols():
                if symbol.name:
                    self.symbols[symbol.name] = symbol["st_value"]

        # The functions return to this address, where the emulation stops
        self._return_address = self.ROM_BASE + self.ROM_SIZE - 4
        uc.mem_write(self._return_address, b"\xfe\xe7")  # b .

        self._heap_start = (self.symbols["_end"] + 7) & ~7
        self._heap = self._heap_start
        self._stack_top = self.RAM_BASE + self.RAM_SIZE

    # -- memory --------------------------------------------------------------- #

    def reset_heap(self) -> None:
        """Frees everything allocated with :meth:`alloc`."""
        self._heap = self._heap_start

    def alloc(self, content: bytes | int) -> int:
        """Reserves a buffer in the RAM of the target.

        Args:
            content: Initial content, or just the size in bytes (zero filled).

        Returns:
            Address of the buffer.
        """
        data = bytes(content) if isinstance(content, int) else bytes(content)
        address = self._heap
        self._heap = (address + max(len(data), 1) + 7) & ~7
        if self._heap > self._stack_top - self.STACK_SIZE:
            raise MemoryError("the test allocated more than the RAM of the harness")
        self.uc.mem_write(address, data)
        return address

    def read(self, address: int, size: int) -> bytes:
        """Reads memory of the target."""
        return bytes(self.uc.mem_read(address, size))

    def write(self, address: int, data: bytes) -> None:
        """Writes memory of the target."""
        self.uc.mem_write(address, bytes(data))

    # -- calling -------------------------------------------------------------- #

    def call(self, function: str, *arguments: int, max_instructions: int = 20_000_000) -> int:
        """Calls a C function following the ARM procedure call standard.

        Args:
            function: Name of the function.
            arguments: Integer or pointer arguments. The first four go into
                r0..r3, the others onto the stack.
            max_instructions: Safety limit against endless loops.

        Returns:
            The content of r0 after the function returned (its return value).
        """
        uc = self.uc
        address = self.symbols[function]

        stack_arguments = arguments[4:]
        stack_pointer = (self._stack_top - 4 * len(stack_arguments)) & ~7
        if stack_arguments:
            uc.mem_write(stack_pointer, struct.pack(f"<{len(stack_arguments)}I", *[a & 0xFFFFFFFF for a in stack_arguments]))
        for register, value in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3), arguments):
            uc.reg_write(register, value & 0xFFFFFFFF)
        uc.reg_write(UC_ARM_REG_SP, stack_pointer)
        uc.reg_write(UC_ARM_REG_LR, self._return_address | 1)

        try:
            uc.emu_start(address | 1, self._return_address, count=max_instructions)
        except UcError as error:
            raise RuntimeError(f"{function}() crashed: {error}") from None
        return uc.reg_read(UC_ARM_REG_R0)
