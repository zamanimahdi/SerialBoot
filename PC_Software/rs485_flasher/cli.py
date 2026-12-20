"""Command line interface of the STM32 RS-485 Flasher.

Examples::

    python -m rs485_flasher ports
    python -m rs485_flasher info  -p COM5 --link-key link.key
    python -m rs485_flasher flash app.bin -p COM5 --link-key link.key --key-file product.key --fw-version 1.2.0
    python -m rs485_flasher flash app.efw -p COM5 --link-key link.key --wait 30
    python -m rs485_flasher pack  app.bin -o app.efw --key-file product.key --fw-version 1.2.0
    python provision.py

Without any argument (or with ``gui``) the graphical user interface starts.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__, crypto
from .firmware import (
    DEFAULT_APP_ADDRESS,
    DEFAULT_APP_MAX_SIZE,
    DEFAULT_CHUNK_SIZE,
    PACKAGE_EXTENSION,
    FirmwareImage,
    ImageError,
    UpdatePackage,
    is_package_file,
)
from .flasher import BootloaderClient, BootloaderError, package_for_device
from .secure import read_link
from .protocol import DeviceInfo, parse_version
from .transport import DEFAULT_BAUDRATE, DEFAULT_PARITY, SerialTransport, TransportError, list_serial_ports

#: Recognize headers from older examples.
EXAMPLE_KEY_MARKER = "BL_AES_KEY_IS_EXAMPLE"


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _integer(text: str) -> int:
    """argparse type: a decimal or 0x-prefixed hexadecimal number."""
    try:
        return int(text, 0)
    except ValueError:
        raise argparse.ArgumentTypeError(f"'{text}' is not a number") from None


def _firmware_version(text: str) -> int:
    """argparse type: a firmware version such as 1.2.3."""
    try:
        return parse_version(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _load_key(args: argparse.Namespace) -> bytes | None:
    """Returns the AES key given on the command line, or None."""
    if getattr(args, "key", None):
        return crypto.parse_key(args.key)
    if getattr(args, "key_file", None):
        return crypto.load_key_file(args.key_file)
    return None


def _print_progress(done: int, total: int) -> None:
    """Draws a one-line progress bar."""
    width = 40
    filled = width * done // total if total else width
    percent = 100 * done // total if total else 100
    sys.stdout.write(f"\r  [{'#' * filled}{'.' * (width - filled)}] {percent:3d}%  {done}/{total} bytes")
    if done >= total:
        sys.stdout.write("\n")
    sys.stdout.flush()


def _connect(client: BootloaderClient, wait: float) -> DeviceInfo:
    """Reads the information block, optionally waiting for the device to appear."""
    if wait > 0:
        print(f"Waiting up to {wait:g} s for the bootloader (switch the device on now)...")
        info = client.wait_for_device(wait)
    else:
        info = client.get_info()
    for line in info.describe():
        print(f"  {line}")
    return info


def _open(args: argparse.Namespace) -> SerialTransport:
    options = {"stopbits": 2} if args.stopbits == 2 else {}
    return SerialTransport(args.port, baudrate=args.baud, parity=args.parity, **options)


def _client(transport, args):
    """Open the requested protocol explicitly and optionally wake the running app."""
    client = BootloaderClient(transport, link_key=read_link(args.link_key), log=print)
    if args.wake:
        client.wake()
    return client


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #


def command_ports(_args: argparse.Namespace) -> int:
    """Lists the serial ports."""
    ports = list_serial_ports()
    if not ports:
        print("No serial port found.")
    for device, description in ports:
        print(f"{device:10s} {description}")
    return 0


def command_info(args: argparse.Namespace) -> int:
    """Shows the information block of the device."""
    with _open(args) as transport:
        _connect(_client(transport, args), args.wait)
    return 0


def command_flash(args: argparse.Namespace) -> int:
    """Sends a firmware file to the device."""
    key = _load_key(args)
    package: UpdatePackage | None = None
    image: FirmwareImage | None = None

    if is_package_file(args.file):
        package = UpdatePackage.load(args.file)
        print(f"Encrypted package {args.file}: {package.describe()}")
        if key is not None:
            print("Note: the package is already encrypted, the key is not used.")
    else:
        image = FirmwareImage.load(args.file)
        print(f"Firmware {args.file}: {image.size} bytes, CRC-32 0x{image.crc32:08X}")

    with _open(args) as transport:
        client = _client(transport, args)
        info = _connect(client, args.wait)
        if package is None:
            package = package_for_device(info, image, key=key, version=args.fw_version)
        client.flash(package, run=not args.no_run, progress=_print_progress, info=info)
    return 0


def command_run(args: argparse.Namespace) -> int:
    """Makes the bootloader start the application."""
    with _open(args) as transport:
        client = _client(transport, args)
        _connect(client, args.wait)
        if client.run_application():
            print("The application has been started.")
        else:
            print("The bootloader did not confirm the command.")
    return 0


def command_pack(args: argparse.Namespace) -> int:
    """Encrypts a firmware file into an update package."""
    key = _load_key(args)
    if key is None:
        raise crypto.AesKeyError("an AES key is required to create a package (--key or --key-file)")

    image = FirmwareImage.load(args.file)
    image.check(args.app_address, args.app_size)
    package = UpdatePackage.build(image.data, version=args.fw_version, key=key, chunk_size=args.chunk)

    output = Path(args.output) if args.output else Path(args.file).with_suffix(PACKAGE_EXTENSION)
    package.save(output)
    print(f"{output}: {package.describe()}")
    print("The package can be sent with the 'flash' command; the key is not needed for that.")
    return 0


def command_keygen(args: argparse.Namespace) -> int:
    """Creates a new AES key, the key file and the C header for the bootloader."""
    key_file = Path(args.key_file) if args.key_file else None
    header = Path(args.c_header) if args.c_header else None

    if key_file is not None and key_file.exists() and not args.force:
        raise crypto.AesKeyError(f"{key_file} already exists; use --force to replace it")
    if header is not None and header.exists() and not args.force:
        if EXAMPLE_KEY_MARKER not in header.read_text(encoding="utf-8", errors="replace"):
            raise crypto.AesKeyError(
                f"{header} already contains a key of its own; use --force to replace it "
                "(devices programmed with the old key will no longer accept new firmware)"
            )

    key = crypto.generate_key(args.bits)
    if key_file is not None:
        key_file.write_text(crypto.key_file_text(key), encoding="utf-8")
        print(f"Key file written: {key_file}")
    if header is not None:
        header.write_text(crypto.key_c_header(key), encoding="utf-8")
        print(f"C header written: {header}  (rebuild and program the bootloader)")
    if key_file is None and header is None:
        print(crypto.format_key(key))
    else:
        print(f"AES-{args.bits} key created. Keep the key file secret and make a backup of it.")
    return 0


def command_gui(_args: argparse.Namespace) -> int:
    """Starts the graphical user interface."""
    from .gui import main as gui_main

    gui_main()
    return 0


# --------------------------------------------------------------------------- #
# Argument parser
# --------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    """Creates the argument parser of the program."""
    parser = argparse.ArgumentParser(
        prog="rs485_flasher",
        description="PC software of the STM32 RS-485 bootloader (AES-CCM encrypted firmware update).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="command")

    serial_options = argparse.ArgumentParser(add_help=False)
    serial_options.add_argument("--link-key", help="32-byte AES-SIV link key file (required for secure boards)")
    serial_options.add_argument("--wake", action="store_true", help="request service mode before connecting")
    serial_options.add_argument("--stopbits", type=int, choices=[1, 2], default=1)
    serial_options.add_argument("-p", "--port", required=True, help="serial port, e.g. COM5")
    serial_options.add_argument("-b", "--baud", type=int, default=DEFAULT_BAUDRATE,
                                help=f"baud rate (default {DEFAULT_BAUDRATE})")
    serial_options.add_argument("--parity", choices=["N", "E", "O"], default=DEFAULT_PARITY,
                                help=f"parity: None, Even or Odd (default {DEFAULT_PARITY})")
    serial_options.add_argument("--wait", type=float, default=0.0, metavar="SECONDS",
                                help="wait this long for the bootloader to appear, e.g. while the device is "
                                     "switched off and on again")

    key_options = argparse.ArgumentParser(add_help=False)
    key_group = key_options.add_mutually_exclusive_group()
    key_group.add_argument("--key", metavar="HEX", help="AES key as hexadecimal digits")
    key_group.add_argument("--key-file", metavar="FILE", help="text file that contains the AES key")

    version_options = argparse.ArgumentParser(add_help=False)
    version_options.add_argument("--fw-version", type=_firmware_version, default=0, metavar="X.Y.Z",
                                 help="version of the firmware, stored in the device (default 0.0.0)")

    sub = commands.add_parser("ports", help="list the serial ports")
    sub.set_defaults(handler=command_ports)

    sub = commands.add_parser("info", parents=[serial_options], help="show the information block of the device")
    sub.set_defaults(handler=command_info)

    sub = commands.add_parser("flash", parents=[serial_options, key_options, version_options],
                              help="send a firmware file (.bin, .hex or encrypted .efw) to the device")
    sub.add_argument("file", help="firmware file")
    sub.add_argument("--no-run", action="store_true", help="do not start the application after the update")
    sub.set_defaults(handler=command_flash)

    sub = commands.add_parser("run", parents=[serial_options], help="leave the bootloader and start the application")
    sub.set_defaults(handler=command_run)

    sub = commands.add_parser("pack", parents=[key_options, version_options],
                              help="encrypt a firmware file into a package (.efw) that can be sent without the key")
    sub.add_argument("file", help="firmware file (.bin or .hex)")
    sub.add_argument("-o", "--output", metavar="FILE", help=f"package file (default: same name with {PACKAGE_EXTENSION})")
    sub.add_argument("--chunk", type=_integer, default=DEFAULT_CHUNK_SIZE, metavar="BYTES",
                     help=f"firmware bytes per record (default {DEFAULT_CHUNK_SIZE})")
    sub.add_argument("--app-address", type=_integer, default=DEFAULT_APP_ADDRESS, metavar="ADDRESS",
                     help=f"start of the application area (default 0x{DEFAULT_APP_ADDRESS:08X})")
    sub.add_argument("--app-size", type=_integer, default=DEFAULT_APP_MAX_SIZE, metavar="BYTES",
                     help=f"size of the application area (default 0x{DEFAULT_APP_MAX_SIZE:X})")
    sub.set_defaults(handler=command_pack)

    sub = commands.add_parser("keygen", help="create a new AES key")
    sub.add_argument("--bits", type=int, choices=[128, 192, 256], default=128, help="key length (default 128)")
    sub.add_argument("--key-file", metavar="FILE", help="write the key to this text file (for the PC software)")
    sub.add_argument("--c-header", metavar="FILE", help="write aes_key.h (for the bootloader) to this file")
    sub.add_argument("--force", action="store_true", help="replace existing files")
    sub.set_defaults(handler=command_keygen)

    sub = commands.add_parser("gui", help="start the graphical user interface (default)")
    sub.set_defaults(handler=command_gui)

    return parser


def main(argv: list[str] | None = None) -> int:
    """Entry point of the command line interface.

    Args:
        argv: Arguments without the program name; None uses ``sys.argv``.

    Returns:
        Exit code: 0 on success, 1 on error.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        args = parser.parse_args(["gui"])

    try:
        return args.handler(args)
    except (BootloaderError, ImageError, crypto.AesKeyError, crypto.CryptoUnavailableError, TransportError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130


__all__ = ["build_parser", "main"]
