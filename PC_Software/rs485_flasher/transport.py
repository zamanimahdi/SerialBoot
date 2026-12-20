"""Serial port access.

The bootloader client (:mod:`rs485_flasher.flasher`) does not use the serial
port directly. It works with a *transport*, an object with these methods:

``write(data)``         sends bytes
``read(timeout)``       waits up to ``timeout`` seconds and returns the bytes
                        received so far (an empty result means timeout)
``reset_input()``       discards everything received and not yet read
``monotonic()``         current time in seconds
``sleep(seconds)``      waits
``close()``             releases the port

:class:`SerialTransport` is the implementation for a real COM port. The
automated tests use another implementation that connects the client to the
firmware running in an emulator.
"""

from __future__ import annotations

import time

#: Settings of the UART of the bootloader (MX_USART1_UART_Init): 57600 baud, 8E1.
DEFAULT_BAUDRATE = 57600
DEFAULT_PARITY = "E"

#: Baud rates offered by the user interfaces.
COMMON_BAUDRATES = (9600, 19200, 38400, 57600, 115200)

#: Names of the parity settings: letter used by pyserial -> text for the user.
PARITY_NAMES = {"N": "None", "E": "Even", "O": "Odd"}


class TransportError(OSError):
    """The serial port cannot be opened or stopped working."""


def list_serial_ports() -> list[tuple[str, str]]:
    """Lists the serial ports of the PC.

    Returns:
        ``(device, description)`` pairs, e.g. ``("COM5", "USB Serial Port (COM5)")``,
        sorted by port name.
    """
    from serial.tools import list_ports

    def sort_key(port):
        digits = "".join(character for character in port.device if character.isdigit())
        return (port.device.rstrip("0123456789"), int(digits) if digits else 0)

    return [(port.device, port.description or port.device) for port in sorted(list_ports.comports(), key=sort_key)]


class SerialTransport:
    """Transport over a serial port (a USB/RS-485 adapter), based on pyserial."""

    requires_link_key = True

    def __init__(self, port: str, baudrate: int = DEFAULT_BAUDRATE, parity: str = DEFAULT_PARITY, stopbits: int = 1) -> None:
        """Opens the port with 8 data bits and one or two stop bits.

        Args:
            port: Name of the port, e.g. ``"COM5"``.
            baudrate: Baud rate; must match the UART of the bootloader.
            stopbits: One or two stop bits.
            parity: ``"N"``, ``"E"`` or ``"O"``; must match the UART of the bootloader.

        Raises:
            TransportError: If the port cannot be opened.
        """
        import serial

        if not 1200 <= baudrate <= 1000000:
            raise TransportError("baud rate must be between 1200 and 1000000")
        self.reply_timeout = 0.08 + 804 / baudrate
        if parity not in PARITY_NAMES:
            raise ValueError("parity must be 'N', 'E' or 'O'")
        try:
            self._serial = serial.Serial(
                port=port,
                baudrate=baudrate,
                bytesize=serial.EIGHTBITS,
                parity=parity,
                stopbits=stopbits,
                timeout=0.1,
                write_timeout=max(5.0, 13000 / baudrate),
            )
        except (serial.SerialException, OSError, ValueError) as error:
            raise TransportError(f"cannot open {port}: {error}") from error
        self._errors = (serial.SerialException, OSError)
        self.port = port

    def write(self, data: bytes) -> None:
        """Sends ``data`` and waits until it has left the PC."""
        try:
            self._serial.write(data)
            self._serial.flush()
        except self._errors as error:
            raise TransportError(f"cannot write to {self.port}: {error}") from error

    def read(self, timeout: float) -> bytes:
        """Returns the bytes received within ``timeout`` seconds (empty on timeout).

        The call returns as soon as at least one byte is available, together
        with everything else that has arrived by then.
        """
        try:
            self._serial.timeout = max(timeout, 0.0)
            data = self._serial.read(1)
            if data:
                waiting = self._serial.in_waiting
                if waiting:
                    data += self._serial.read(waiting)
            return data
        except self._errors as error:
            raise TransportError(f"cannot read from {self.port}: {error}") from error

    def reset_input(self) -> None:
        """Discards the bytes received and not yet read."""
        try:
            self._serial.reset_input_buffer()
        except self._errors as error:
            raise TransportError(f"cannot access {self.port}: {error}") from error

    def monotonic(self) -> float:
        """Current time in seconds (monotonic clock)."""
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        """Waits for ``seconds``."""
        if seconds > 0:
            time.sleep(seconds)

    def close(self) -> None:
        """Closes the port."""
        try:
            self._serial.close()
        except self._errors:
            pass

    def __enter__(self) -> SerialTransport:
        return self

    def __exit__(self, *_exc_info) -> None:
        self.close()
