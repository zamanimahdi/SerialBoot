"""Tests of the graphical user interface.

The window is created but never shown; the operations are started the way
the buttons start them and run against a simulated device.
"""

from __future__ import annotations

import json
import time

import pytest
from conftest import make_image
from fake_device import DEFAULT_KEY, FakeBootloader, FakeTransport
from rs485_flasher import crypto, gui
from rs485_flasher.firmware import UpdatePackage

tk = pytest.importorskip("tkinter")


@pytest.fixture
def device() -> FakeBootloader:
    return FakeBootloader()


@pytest.fixture
def errors(monkeypatch) -> list[str]:
    """Collects the error dialogs instead of showing them."""
    shown: list[str] = []
    monkeypatch.setattr(gui.messagebox, "showerror", lambda _title, message, **_options: shown.append(message))
    return shown


@pytest.fixture(scope="module")
def tk_root():
    """One hidden Tk root for all the tests of this file."""
    try:
        root = tk.Tk()
    except tk.TclError as error:  # no display available
        pytest.skip(f"Tk cannot open a window: {error}")
    root.withdraw()
    yield root
    root.destroy()


@pytest.fixture
def make_app(tk_root, tmp_path, device, errors, monkeypatch):
    """Returns a function that opens the (hidden) main window."""
    monkeypatch.setattr(gui, "list_serial_ports", lambda: [("COM7", "USB Serial Port (COM7)")])
    apps: list[gui.FlasherApp] = []

    def make() -> gui.FlasherApp:
        window = tk.Toplevel(tk_root)
        window.withdraw()
        app = gui.FlasherApp(window, transport_factory=lambda port, baudrate, parity: FakeTransport(device),
                             settings_file=tmp_path / "settings.json")
        apps.append(app)
        return app

    yield make
    for app in apps:
        app.close()


def run_to_completion(app: gui.FlasherApp, timeout: float = 20.0) -> None:
    """Processes the events of the window until the running operation has finished."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.root.update()
        if not app.busy and app._messages.empty() and str(app.cancel_button["state"]) == "disabled":
            return
        time.sleep(0.01)
    raise AssertionError("the operation did not finish")


def log_text(app: gui.FlasherApp) -> str:
    return app.log_box.get("1.0", "end")


def test_flash_a_firmware_file(make_app, device, errors, tmp_path):
    image = make_image(6000, seed=1)
    (tmp_path / "app.bin").write_bytes(image)
    app = make_app()
    app.file.set(str(tmp_path / "app.bin"))
    app.key.set(crypto.format_key(DEFAULT_KEY))
    app.fw_version.set("3.1.0")

    app.start("flash")
    assert str(app.action_buttons[1]["state"]) == "disabled", "no second operation while one is running"
    run_to_completion(app)

    assert errors == []
    assert bytes(device.memory[:6000]) == image
    assert device.app_version == 0x030100 and device.application_started
    assert "Update complete" in log_text(app) and "AES-128" in log_text(app)
    assert app.status.get() == "Update complete"
    assert float(app.progress["value"]) == 100
    assert str(app.action_buttons[1]["state"]) == "normal"


def test_flash_an_encrypted_package_without_key(make_app, device, errors, tmp_path):
    image = make_image(2000, seed=2)
    UpdatePackage.build(image, version=5, key=DEFAULT_KEY).save(tmp_path / "app.efw")
    app = make_app()
    app.file.set(str(tmp_path / "app.efw"))
    app._update_file_info()
    app.run_after.set(False)

    assert "Encrypted package" in app.file_info.get()
    app.start("flash")
    run_to_completion(app)

    assert errors == []
    assert bytes(device.memory[:2000]) == image
    assert not device.application_started


def test_device_info_and_start_application(make_app, device, errors):
    app = make_app()
    app.start("info")
    run_to_completion(app)
    assert "Bootloader version" in log_text(app) and app.status.get() == "Device found"

    app.start("run")
    run_to_completion(app)
    assert errors and "no valid application" in errors[-1]
    assert app.status.get() == "Failed"

    device.install(make_image(100))
    app.start("run")
    run_to_completion(app)
    assert device.application_started and app.status.get() == "Application started"


def test_input_errors_are_shown_before_anything_is_sent(make_app, device, errors, tmp_path):
    app = make_app()

    app.start("flash")
    assert "select the firmware file" in errors[-1] and not app.busy

    (tmp_path / "app.bin").write_bytes(make_image(500))
    app.file.set(str(tmp_path / "app.bin"))
    app.key.set("12 34")
    app.start("flash")
    assert "2 bytes long" in errors[-1]

    app.key.set("")
    app.fw_version.set("one")
    app.start("flash")
    assert len(errors) == 3

    app.fw_version.set("1.0.0")
    app.port.set("")
    app.start("info")
    assert "serial port" in errors[-1]
    assert device.requests == []

    # Without the key the bootloader's requirement is reported by the worker
    app.port.set("COM7")
    app.start("flash")
    run_to_completion(app)
    assert "enter the AES key" in errors[-1]
    assert device.session is None


def test_settings_are_remembered_but_never_the_key(make_app, device, errors, tmp_path, monkeypatch):
    key_path = tmp_path / "product.key"
    key_path.write_text(crypto.key_file_text(DEFAULT_KEY), encoding="utf-8")
    (tmp_path / "app.bin").write_bytes(make_image(800))

    app = make_app()
    monkeypatch.setattr(gui.filedialog, "askopenfilename", lambda **_options: str(key_path))
    app.load_key_file()
    assert app.key.get() == crypto.format_key(DEFAULT_KEY)
    app.file.set(str(tmp_path / "app.bin"))
    app.baudrate.set("115200")
    app.parity.set("None")
    app.fw_version.set("4.5.6")
    app.start("info")
    run_to_completion(app)

    stored = (tmp_path / "settings.json").read_text(encoding="utf-8")
    assert crypto.format_key(DEFAULT_KEY) not in stored
    assert json.loads(stored)["port"] == "COM7"

    second = make_app()
    assert second.port.get().startswith("COM7")
    assert (second.baudrate.get(), second.parity.get(), second.fw_version.get()) == ("115200", "None", "4.5.6")
    assert second.file.get() == str(tmp_path / "app.bin")
    assert "800 bytes" in second.file_info.get()
    assert second.key.get() == crypto.format_key(DEFAULT_KEY), "the key is read again from the remembered key file"


def test_create_package(make_app, errors, tmp_path, monkeypatch):
    image = make_image(1500, seed=3)
    (tmp_path / "app.bin").write_bytes(image)
    app = make_app()
    monkeypatch.setattr(gui.filedialog, "asksaveasfilename", lambda **_options: str(tmp_path / "out.efw"))

    app.create_package()
    assert "select a firmware file" in errors[-1]

    app.file.set(str(tmp_path / "app.bin"))
    app.create_package()
    assert "enter the AES key" in errors[-1]

    app.key.set(crypto.format_key(DEFAULT_KEY))
    app.fw_version.set("2.3")
    app.create_package()
    package = UpdatePackage.load(tmp_path / "out.efw")
    assert package.decrypt(DEFAULT_KEY) == image and package.image_version == 0x020300
    assert "Package written" in log_text(app)


def test_cancel_stops_the_update(make_app, device, errors, tmp_path):
    (tmp_path / "app.bin").write_bytes(make_image(16000, seed=4))
    app = make_app()
    app.file.set(str(tmp_path / "app.bin"))
    app.key.set(crypto.format_key(DEFAULT_KEY))

    app.start("flash")
    app.cancel()
    run_to_completion(app)

    assert errors == [], "cancelling is not an error"
    assert not device.app_valid
    assert app.status.get() == "Cancelled"


def test_show_key_and_clear_log(make_app):
    app = make_app()
    assert app.key_entry.cget("show") == "\u2022"
    app.show_key.set(True)
    app._toggle_key()
    assert app.key_entry.cget("show") == ""

    app.log("first line")
    assert "first line" in log_text(app)
    app.clear_log()
    assert log_text(app).strip() == ""
