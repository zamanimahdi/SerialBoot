"""Transport that connects the PC software to the emulated microcontroller.

:class:`EmulatorTransport` has the interface of
``rs485_flasher.transport.SerialTransport``. Instead of a COM port it uses the
UART of a :class:`~tests.emulator.stm32g030.Stm32G030` model, and instead of
waiting it lets the emulated firmware run. The clock is the virtual clock of
the model, so a test takes the same (virtual) time on every PC.

The two ``*_filter`` attributes allow a test to damage or drop data on its
way, like a noisy RS-485 line would.
"""

from __future__ import annotations

from typing import Callable

from .stm32g030 import Stm32G030

Filter = Callable[[bytes], bytes]


class EmulatorTransport:
    """The PC end of the RS-485 line of an emulated device."""

    #: The firmware runs in steps of this many seconds while the PC waits.
    STEP = 0.0005

    def __init__(self, mcu: Stm32G030, *, byte_time: float | None = None) -> None:
        """
        Args:
            mcu: The emulated device.
            byte_time: Duration of one character sent by the PC, in seconds.
                Default: the real duration at 57600 baud, 8E1.
        """
        self.mcu = mcu
        self.byte_time = byte_time
        #: Applied to every request before it reaches the device.
        self.request_filter: Filter | None = None
        #: Applied to everything the device sends before the PC sees it.
        self.response_filter: Filter | None = None
        #: True: the PC also receives everything it sends, like with an
        #: RS-485 adapter whose receiver stays enabled while it transmits.
        self.echo = False
        #: Every request / response that passed, for inspection by tests.
        self.sent: list[bytes] = []
        self.received = bytearray()
        self._echoed = bytearray()

    def write(self, data: bytes) -> None:
        """Sends ``data`` to the device."""
        self.sent.append(bytes(data))
        if self.echo:
            self._echoed += data
        if self.request_filter is not None:
            data = self.request_filter(bytes(data))
        if data:
            self.mcu.uart_send(data, byte_time=self.byte_time)

    def read(self, timeout: float) -> bytes:
        """Runs the firmware until it has sent something or ``timeout`` elapsed."""
        deadline = self.mcu.time + max(timeout, 0.0)
        while True:
            data = self._collect()
            if data or self.mcu.time >= deadline:
                return data
            self.mcu.run(min(self.STEP, deadline - self.mcu.time))

    def _collect(self) -> bytes:
        data = self.mcu.uart_receive()
        if data and self.response_filter is not None:
            data = self.response_filter(data)
        if self._echoed:
            data = bytes(self._echoed) + data
            self._echoed.clear()
        self.received += data
        return data

    def reset_input(self) -> None:
        """Discards what the device has sent so far."""
        self.mcu.uart_receive()
        self._echoed.clear()

    def monotonic(self) -> float:
        """Virtual time of the device in seconds."""
        return self.mcu.time

    def sleep(self, seconds: float) -> None:
        """Lets ``seconds`` of virtual time pass."""
        if seconds > 0:
            self.mcu.run(seconds)

    def close(self) -> None:
        """Nothing to release."""
