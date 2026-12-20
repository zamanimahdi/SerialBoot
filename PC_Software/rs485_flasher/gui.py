"""Graphical user interface of the STM32 RS-485 Flasher (Tkinter).

The window offers what the old C# program *RemoteStm32Flasher* did - choose a
COM port and a firmware file, press *Flash* - plus the new functions: the AES
key, the device information, encrypted packages and key generation.

Serial communication runs in a worker thread so the window stays responsive.
The worker never touches a widget: it puts messages into a queue, which the
main thread empties periodically (:meth:`FlasherApp._poll_messages`).
"""

from __future__ import annotations

import json
import os
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from . import __version__, crypto
from .firmware import PACKAGE_EXTENSION, FirmwareImage, ImageError, UpdatePackage, is_package_file
from .secure import read_link
from .flasher import BootloaderClient, BootloaderError, CancelledError, package_for_device
from .protocol import parse_version
from .transport import (
    COMMON_BAUDRATES,
    DEFAULT_BAUDRATE,
    DEFAULT_PARITY,
    PARITY_NAMES,
    SerialTransport,
    TransportError,
    list_serial_ports,
)

APP_TITLE = "STM32 RS-485 Flasher"

FIRMWARE_FILE_TYPES = [
    ("Firmware files", "*.bin *.hex *.efw"),
    ("Binary image", "*.bin"),
    ("Intel HEX", "*.hex"),
    ("Encrypted package", "*.efw"),
    ("All files", "*.*"),
]
KEY_FILE_TYPES = [("Key file", "*.key *.txt"), ("All files", "*.*")]

#: Errors that are reported to the user instead of crashing the program.
USER_ERRORS = (BootloaderError, ImageError, crypto.AesKeyError, crypto.CryptoUnavailableError, TransportError, OSError,
               ValueError)


def settings_path() -> Path:
    """Location of the file that remembers the last used settings."""
    base = os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "RS485Flasher" / "settings.json"


class FlasherApp:
    """The main window."""

    def __init__(self, root: tk.Tk | tk.Toplevel, *, transport_factory=SerialTransport,
                 settings_file: Path | None = None) -> None:
        """
        Args:
            root: The window to fill: the Tk root window (or a Toplevel).
            transport_factory: Called as ``factory(port, baudrate=..., parity=...)``
                to open the connection. Replaced by the tests.
            settings_file: File that stores the settings between sessions
                (default: ``%APPDATA%/RS485Flasher/settings.json``).
        """
        self.root = root
        self._transport_factory = transport_factory
        self._settings_file = settings_file if settings_file is not None else settings_path()
        self._messages: queue.Queue = queue.Queue()
        self._worker: threading.Thread | None = None
        self._cancel = threading.Event()

        # -- variables bound to the widgets ------------------------------------ #
        self.port = tk.StringVar()
        self.baudrate = tk.StringVar(value=str(DEFAULT_BAUDRATE))
        self.parity = tk.StringVar(value=PARITY_NAMES[DEFAULT_PARITY])
        self.link_file = tk.StringVar()
        self.wake = tk.BooleanVar(value=False)
        self.stopbits = tk.StringVar(value="1")
        self.wait = tk.BooleanVar(value=False)
        self.wait_seconds = tk.StringVar(value="30")
        self.file = tk.StringVar()
        self.file_info = tk.StringVar(value="No file selected")
        self.fw_version = tk.StringVar(value="1.0.0")
        self.key = tk.StringVar()
        self.key_file = ""
        self.show_key = tk.BooleanVar(value=False)
        self.run_after = tk.BooleanVar(value=True)
        self.status = tk.StringVar(value="Ready")

        root.title(f"{APP_TITLE} {__version__}")
        root.minsize(640, 560)
        self._build_widgets()
        self._load_settings()
        self.refresh_ports()
        self._update_file_info()

        root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._poll_id: str | None = root.after(50, self._poll_messages)

    # ======================================================================= #
    # Widgets
    # ======================================================================= #

    def _build_widgets(self) -> None:
        root = self.root
        root.columnconfigure(0, weight=1)
        root.rowconfigure(5, weight=1)
        pad = {"padx": 8, "pady": 4}

        # -- connection -------------------------------------------------------- #
        frame = ttk.LabelFrame(root, text="Connection")
        frame.grid(row=0, column=0, sticky="ew", **pad)
        frame.columnconfigure(1, weight=1)
        ttk.Label(frame, text="Port").grid(row=0, column=0, sticky="w", **pad)
        self.port_box = ttk.Combobox(frame, textvariable=self.port)
        self.port_box.grid(row=0, column=1, sticky="ew", **pad)
        ttk.Button(frame, text="Refresh", command=self.refresh_ports).grid(row=0, column=2, **pad)
        ttk.Label(frame, text="Baud rate").grid(row=0, column=3, sticky="e", **pad)
        ttk.Combobox(frame, textvariable=self.baudrate, values=[str(b) for b in COMMON_BAUDRATES], width=8).grid(
            row=0, column=4, **pad)
        ttk.Label(frame, text="Parity").grid(row=0, column=5, sticky="e", **pad)
        ttk.Combobox(frame, textvariable=self.parity, values=list(PARITY_NAMES.values()), width=6,
                     state="readonly").grid(row=0, column=6, **pad)
        wait_row = ttk.Frame(frame)
        wait_row.grid(row=1, column=0, columnspan=7, sticky="w", padx=8, pady=(0, 4))
        ttk.Checkbutton(wait_row, text="Wait for the bootloader for", variable=self.wait).pack(side="left")
        ttk.Spinbox(wait_row, textvariable=self.wait_seconds, from_=1, to=600, width=5).pack(side="left", padx=4)
        ttk.Label(wait_row, text="seconds (switch the device on after pressing the button)").pack(side="left")

        ttk.Label(frame, text="Link key").grid(row=2, column=0, **pad)
        ttk.Entry(frame, textvariable=self.link_file).grid(row=2, column=1, sticky="ew", **pad)
        ttk.Button(frame, text="Browse", command=self._browse_link).grid(row=2, column=2, **pad)
        ttk.Checkbutton(frame, text="Wake app", variable=self.wake).grid(row=2, column=3, columnspan=2)
        ttk.Label(frame, text="Stop bits").grid(row=2, column=5)
        ttk.Combobox(frame, textvariable=self.stopbits, values=("1", "2"), width=4,
                     state="readonly").grid(row=2, column=6, **pad)

        # -- firmware ---------------------------------------------------------- #
        frame = ttk.LabelFrame(root, text="Firmware")
        frame.grid(row=1, column=0, sticky="ew", **pad)
        frame.columnconfigure(1, weight=1)
        ttk.Label(frame, text="File").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(frame, textvariable=self.file, state="readonly").grid(row=0, column=1, columnspan=3, sticky="ew", **pad)
        ttk.Button(frame, text="Browse...", command=self.browse_file).grid(row=0, column=4, **pad)
        ttk.Label(frame, textvariable=self.file_info, foreground="#555555").grid(
            row=1, column=1, columnspan=4, sticky="w", padx=8)
        ttk.Label(frame, text="Version").grid(row=2, column=0, sticky="w", **pad)
        ttk.Entry(frame, textvariable=self.fw_version, width=12).grid(row=2, column=1, sticky="w", **pad)
        ttk.Checkbutton(frame, text="Start the application after the update", variable=self.run_after).grid(
            row=2, column=2, columnspan=3, sticky="e", **pad)

        # -- encryption -------------------------------------------------------- #
        frame = ttk.LabelFrame(root, text="AES encryption")
        frame.grid(row=2, column=0, sticky="ew", **pad)
        frame.columnconfigure(1, weight=1)
        ttk.Label(frame, text="Key (hex)").grid(row=0, column=0, sticky="w", **pad)
        self.key_entry = ttk.Entry(frame, textvariable=self.key, show="\u2022")
        self.key_entry.grid(row=0, column=1, sticky="ew", **pad)
        ttk.Checkbutton(frame, text="Show", variable=self.show_key, command=self._toggle_key).grid(row=0, column=2, **pad)
        ttk.Button(frame, text="Load key file...", command=self.load_key_file).grid(row=0, column=3, **pad)
        ttk.Button(frame, text="New key...", command=self.create_key).grid(row=0, column=4, **pad)
        ttk.Label(frame, foreground="#555555",
                  text="Use image.key for BIN/HEX. For an encrypted .efw, only the separate link.key is required.").grid(row=1, column=0, columnspan=5, sticky="w", padx=8,
                                                                   pady=(0, 4))

        # -- actions ----------------------------------------------------------- #
        frame = ttk.Frame(root)
        frame.grid(row=3, column=0, sticky="ew", **pad)
        self.action_buttons = [
            ttk.Button(frame, text="Device info", command=lambda: self.start("info")),
            ttk.Button(frame, text="Flash", command=lambda: self.start("flash")),
            ttk.Button(frame, text="Start application", command=lambda: self.start("run")),
            ttk.Button(frame, text="Create package...", command=self.create_package),
        ]
        for button in self.action_buttons:
            button.pack(side="left", padx=(0, 6))
        self.cancel_button = ttk.Button(frame, text="Cancel", command=self.cancel, state="disabled")
        self.cancel_button.pack(side="right")

        # -- progress ---------------------------------------------------------- #
        frame = ttk.Frame(root)
        frame.grid(row=4, column=0, sticky="ew", **pad)
        frame.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(frame, maximum=100)
        self.progress.grid(row=0, column=0, sticky="ew")
        ttk.Label(frame, textvariable=self.status, width=28, anchor="e").grid(row=0, column=1, padx=(8, 0))

        # -- log --------------------------------------------------------------- #
        frame = ttk.LabelFrame(root, text="Operation log")
        frame.grid(row=5, column=0, sticky="nsew", **pad)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        self.log_box = ScrolledText(frame, height=12, state="disabled", wrap="word", font=("Consolas", 9))
        self.log_box.grid(row=0, column=0, sticky="nsew", padx=4, pady=4)
        ttk.Button(frame, text="Clear", command=self.clear_log).grid(row=1, column=0, sticky="e", padx=4, pady=(0, 4))

    # ======================================================================= #
    # Small actions of the main thread
    # ======================================================================= #

    def log(self, text: str) -> None:
        """Appends a line to the operation log."""
        self.log_box.configure(state="normal")
        self.log_box.insert("end", text + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def clear_log(self) -> None:
        """Empties the operation log."""
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    def refresh_ports(self) -> None:
        """Fills the list of serial ports."""
        try:
            ports = list_serial_ports()
        except Exception as error:  # pyserial missing or the port enumeration failed
            self.log(f"Cannot list the serial ports: {error}")
            ports = []
        self._port_names = {f"{device} - {description}": device for device, description in ports}
        self.port_box.configure(values=list(self._port_names))
        current = self.port.get()
        if current not in self._port_names and current not in self._port_names.values():
            self.port.set(next(iter(self._port_names), ""))
        else:
            # Show the saved port with its description
            for label, device in self._port_names.items():
                if device == current:
                    self.port.set(label)

    def _selected_port(self) -> str:
        """Name of the selected port (the combo box shows 'COM5 - description')."""
        text = self.port.get().strip()
        return self._port_names.get(text, text.split(" - ")[0].strip())

    def _toggle_key(self) -> None:
        self.key_entry.configure(show="" if self.show_key.get() else "\u2022")

    def browse_file(self) -> None:
        """Lets the user choose the firmware file."""
        initial = os.path.dirname(self.file.get()) if self.file.get() else None
        path = filedialog.askopenfilename(parent=self.root, title="Firmware file", filetypes=FIRMWARE_FILE_TYPES,
                                          initialdir=initial)
        if path:
            self.file.set(path)
            self._update_file_info()

    def _update_file_info(self) -> None:
        """Shows size and kind of the selected firmware file."""
        path = self.file.get()
        if not path:
            self.file_info.set("No file selected")
            return
        try:
            if is_package_file(path):
                self.file_info.set("Encrypted package: " + UpdatePackage.load(path).describe())
            else:
                image = FirmwareImage.load(path)
                self.file_info.set(f"{image.size} bytes, CRC-32 0x{image.crc32:08X}")
        except USER_ERRORS as error:
            self.file_info.set(f"Cannot read the file: {error}")

    def load_key_file(self) -> None:
        """Reads the AES key from a key file."""
        path = filedialog.askopenfilename(parent=self.root, title="AES key file", filetypes=KEY_FILE_TYPES)
        if not path:
            return
        try:
            key = crypto.load_key_file(path)
        except USER_ERRORS as error:
            messagebox.showerror(APP_TITLE, str(error), parent=self.root)
            return
        self.key.set(crypto.format_key(key))
        self.key_file = path
        self.log(f"AES-{len(key) * 8} key loaded from {path}")

    def create_key(self) -> None:
        """Creates a new random key and stores it in a key file and, optionally, in aes_key.h."""
        bits = _ask_key_length(self.root)
        if bits is None:
            return
        key_path = filedialog.asksaveasfilename(parent=self.root, title="Save the new key file",
                                                defaultextension=".key", filetypes=KEY_FILE_TYPES)
        if not key_path:
            return
        try:
            key = crypto.generate_key(bits)
            Path(key_path).write_text(crypto.key_file_text(key), encoding="utf-8")
            self.log(f"New AES-{bits} key written to {key_path}")
            if messagebox.askyesno(APP_TITLE, "Also write the C header aes_key.h for the bootloader?\n\n"
                                              "The bootloader must be rebuilt and programmed with the new key.",
                                   parent=self.root):
                header_path = filedialog.asksaveasfilename(parent=self.root, title="Save aes_key.h",
                                                           initialfile="aes_key.h",
                                                           filetypes=[("C header", "*.h"), ("All files", "*.*")])
                if header_path:
                    Path(header_path).write_text(crypto.key_c_header(key), encoding="utf-8")
                    self.log(f"C header written to {header_path}")
        except USER_ERRORS as error:
            messagebox.showerror(APP_TITLE, str(error), parent=self.root)
            return
        self.key.set(crypto.format_key(key))
        self.key_file = key_path

    def create_package(self) -> None:
        """Encrypts the selected firmware file into a package (.efw)."""
        try:
            path = self.file.get()
            if not path:
                raise ImageError("select a firmware file (.bin or .hex) first")
            if is_package_file(path):
                raise ImageError("the selected file is already an encrypted package")
            key = self._key()
            if key is None:
                raise crypto.AesKeyError("enter the AES key to create an encrypted package")
            image = FirmwareImage.load(path)
            image.check()
            package = UpdatePackage.build(image.data, version=parse_version(self.fw_version.get()), key=key)
            output = filedialog.asksaveasfilename(
                parent=self.root, title="Save the encrypted package", defaultextension=PACKAGE_EXTENSION,
                initialfile=Path(path).with_suffix(PACKAGE_EXTENSION).name,
                filetypes=[("Encrypted package", "*" + PACKAGE_EXTENSION)])
            if not output:
                return
            package.save(output)
        except USER_ERRORS as error:
            messagebox.showerror(APP_TITLE, str(error), parent=self.root)
            return
        self.log(f"Package written to {output}: {package.describe()}")

    def _key(self) -> bytes | None:
        """The AES key typed by the user, or None if the field is empty."""
        text = self.key.get().strip()
        return crypto.parse_key(text) if text else None

    # ======================================================================= #
    # Operations that talk to the device (worker thread)
    # ======================================================================= #

    def _browse_link(self) -> None:
        """Select a transport key separately from the firmware encryption key."""
        path = filedialog.askopenfilename(parent=self.root, title="Select link.key", filetypes=KEY_FILE_TYPES)
        if path:
            self.link_file.set(path)

    def start(self, operation: str) -> None:
        """Starts ``"info"``, ``"flash"`` or ``"run"`` in the worker thread."""
        if self._worker is not None and self._worker.is_alive():
            return
        try:
            parameters = self._collect_parameters(operation)
        except USER_ERRORS as error:
            messagebox.showerror(APP_TITLE, str(error), parent=self.root)
            return

        self._save_settings()
        self._cancel.clear()
        self._set_busy(True)
        self.progress.configure(value=0)
        self.status.set("Working...")
        self._worker = threading.Thread(target=self._run_operation, args=(operation, parameters), daemon=True)
        self._worker.start()

    def cancel(self) -> None:
        """Asks the running operation to stop."""
        self._cancel.set()
        self.status.set("Cancelling...")

    def _collect_parameters(self, operation: str) -> dict:
        """Reads and validates the input fields (main thread)."""
        port = self._selected_port()
        if not port:
            raise ValueError("select the serial port of the RS-485 adapter")
        parity = next(letter for letter, name in PARITY_NAMES.items() if name == self.parity.get())
        parameters = {
            "link_key": read_link(self.link_file.get().strip()),
            "wake": self.wake.get(),
            "stopbits": int(self.stopbits.get()),
            "port": port,
            "baudrate": int(self.baudrate.get()),
            "parity": parity,
            "wait": float(self.wait_seconds.get()) if self.wait.get() else 0.0,
        }
        if operation == "flash":
            path = self.file.get()
            if not path:
                raise ImageError("select the firmware file first")
            if is_package_file(path):
                parameters["package"] = UpdatePackage.load(path)
            else:
                parameters["image"] = FirmwareImage.load(path)
                parameters["key"] = self._key()
                parameters["version"] = parse_version(self.fw_version.get())
            parameters["run"] = self.run_after.get()
        return parameters

    def _run_operation(self, operation: str, parameters: dict) -> None:
        """Body of the worker thread. Reports through the message queue only."""
        post = self._messages.put

        def log(text: str) -> None:
            post(("log", text))

        try:
            options = {"stopbits": 2} if parameters["stopbits"] == 2 else {}
            transport = self._transport_factory(parameters["port"], baudrate=parameters["baudrate"],
                                                parity=parameters["parity"], **options)
            try:
                client = BootloaderClient(transport, log=log, cancel_event=self._cancel, link_key=parameters["link_key"])
                if parameters["wake"]:
                    client.wake()
                if parameters["wait"] > 0:
                    log(f"Waiting up to {parameters['wait']:g} s for the bootloader (switch the device on now)...")
                    info = client.wait_for_device(parameters["wait"])
                else:
                    info = client.get_info()
                for line in info.describe():
                    log(line)

                if operation == "flash":
                    package = parameters.get("package")
                    if package is None:
                        package = package_for_device(info, parameters["image"], key=parameters["key"],
                                                     version=parameters["version"])
                    client.flash(package, run=parameters["run"], info=info,
                                 progress=lambda done, total: post(("progress", done, total)))
                    post(("done", True, "Update complete"))
                elif operation == "run":
                    confirmed = client.run_application()
                    log("The application has been started." if confirmed
                        else "The bootloader did not confirm the command.")
                    post(("done", True, "Application started"))
                else:
                    post(("done", True, "Device found"))
            finally:
                transport.close()
        except CancelledError:
            post(("done", False, "Cancelled"))
        except USER_ERRORS as error:
            log(f"Error: {error}")
            post(("done", False, str(error)))
        except Exception as error:  # a bug: report it instead of dying silently in the thread
            log(f"Unexpected error: {error!r}")
            post(("done", False, f"Unexpected error: {error!r}"))

    def _poll_messages(self) -> None:
        """Handles the messages of the worker thread (main thread, every 50 ms)."""
        try:
            while True:
                message = self._messages.get_nowait()
                kind = message[0]
                if kind == "log":
                    self.log(message[1])
                elif kind == "progress":
                    _kind, done, total = message
                    self.progress.configure(value=100 * done / total if total else 100)
                    self.status.set(f"{done} / {total} bytes")
                elif kind == "done":
                    _kind, success, text = message
                    cancelled = text == "Cancelled"
                    self._set_busy(False)
                    self.status.set(text if success or cancelled else "Failed")
                    if not success and not cancelled:
                        messagebox.showerror(APP_TITLE, text, parent=self.root)
        except queue.Empty:
            pass
        self._poll_id = self.root.after(50, self._poll_messages)

    def _set_busy(self, busy: bool) -> None:
        for button in self.action_buttons:
            button.configure(state="disabled" if busy else "normal")
        self.cancel_button.configure(state="normal" if busy else "disabled")

    @property
    def busy(self) -> bool:
        """True while an operation is running."""
        return self._worker is not None and self._worker.is_alive()

    # ======================================================================= #
    # Settings
    # ======================================================================= #

    def _load_settings(self) -> None:
        """Restores the settings of the last session. The key itself is never stored."""
        try:
            data = json.loads(self._settings_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.port.set(data.get("port", ""))
        self.baudrate.set(str(data.get("baudrate", DEFAULT_BAUDRATE)))
        self.parity.set(PARITY_NAMES.get(data.get("parity", DEFAULT_PARITY), PARITY_NAMES[DEFAULT_PARITY]))
        self.link_file.set(data.get("link_file", ""))
        self.stopbits.set(str(data.get("stopbits", 1)))
        self.wait.set(bool(data.get("wait", False)))
        self.wait_seconds.set(str(data.get("wait_seconds", 30)))
        self.file.set(data.get("file", ""))
        self.fw_version.set(data.get("fw_version", "1.0.0"))
        self.run_after.set(bool(data.get("run_after", True)))
        self.key_file = data.get("key_file", "")
        if self.key_file:
            try:
                self.key.set(crypto.format_key(crypto.load_key_file(self.key_file)))
            except USER_ERRORS:
                self.key_file = ""

    def _save_settings(self) -> None:
        """Stores the settings for the next session."""
        data = {
            "port": self._selected_port(),
            "baudrate": self.baudrate.get(),
            "parity": next((letter for letter, name in PARITY_NAMES.items() if name == self.parity.get()),
                           DEFAULT_PARITY),
            "link_file": self.link_file.get(),
            "stopbits": self.stopbits.get(),
            "wait": self.wait.get(),
            "wait_seconds": self.wait_seconds.get(),
            "file": self.file.get(),
            "fw_version": self.fw_version.get(),
            "run_after": self.run_after.get(),
            "key_file": self.key_file,
        }
        try:
            self._settings_file.parent.mkdir(parents=True, exist_ok=True)
            self._settings_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except OSError:
            pass  # not being able to remember the settings is not worth an error message

    def _on_close(self) -> None:
        if self.busy and not messagebox.askyesno(
                APP_TITLE, "An operation is still running. An interrupted update leaves the device without "
                           "a valid application until the update is repeated.\n\nClose anyway?", parent=self.root):
            return
        self.close()

    def close(self) -> None:
        """Stops a running operation, stores the settings and destroys the window."""
        self._cancel.set()
        if self._poll_id is not None:
            self.root.after_cancel(self._poll_id)
            self._poll_id = None
        self._save_settings()
        self.root.destroy()


def _ask_key_length(parent: tk.Misc) -> int | None:
    """Small dialog that asks for the length of a new key. Returns None if cancelled."""
    dialog = tk.Toplevel(parent)
    dialog.title("New AES key")
    dialog.transient(parent)
    dialog.resizable(False, False)
    choice = tk.IntVar(value=128)
    result: list[int | None] = [None]

    ttk.Label(dialog, text="Length of the new key:").pack(anchor="w", padx=12, pady=(12, 4))
    for bits in (128, 192, 256):
        ttk.Radiobutton(dialog, text=f"AES-{bits}", variable=choice, value=bits).pack(anchor="w", padx=24)
    ttk.Label(dialog, foreground="#555555", wraplength=320, justify="left",
              text="The bootloader must be rebuilt with the new key (aes_key.h). Devices that were programmed "
                   "with another key do not accept firmware encrypted with this one.").pack(padx=12, pady=8)

    def accept() -> None:
        result[0] = choice.get()
        dialog.destroy()

    buttons = ttk.Frame(dialog)
    buttons.pack(pady=(0, 12))
    ttk.Button(buttons, text="Create", command=accept).pack(side="left", padx=4)
    ttk.Button(buttons, text="Cancel", command=dialog.destroy).pack(side="left", padx=4)

    dialog.grab_set()
    parent.wait_window(dialog)
    return result[0]


def main() -> None:
    """Opens the main window and runs until it is closed."""
    try:
        # Sharp rendering on high resolution displays (Windows 8.1 and later)
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass

    root = tk.Tk()
    FlasherApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
