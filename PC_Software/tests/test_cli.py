"""Tests of the command line interface."""

from __future__ import annotations

import pytest
from conftest import APP_ADDRESS, make_image, to_intel_hex
from fake_device import DEFAULT_KEY, FakeBootloader, FakeTransport
from rs485_flasher import cli, crypto
from rs485_flasher.firmware import UpdatePackage


@pytest.fixture
def device(monkeypatch) -> FakeBootloader:
    """A simulated device behind every serial port the command line opens."""
    device = FakeBootloader()
    opened = []

    def open_port(port, baudrate, parity):
        opened.append((port, baudrate, parity))
        return FakeTransport(device)

    monkeypatch.setattr(cli, "SerialTransport", open_port)
    device.opened = opened
    return device


@pytest.fixture
def key_file(tmp_path):
    path = tmp_path / "product.key"
    path.write_text(crypto.key_file_text(DEFAULT_KEY), encoding="utf-8")
    return path


def test_flash_a_binary_file(device, key_file, tmp_path, capsys):
    image = make_image(4000, seed=1)
    (tmp_path / "app.bin").write_bytes(image)

    code = cli.main(["flash", str(tmp_path / "app.bin"), "-p", "COM7", "--key-file", str(key_file),
                     "--fw-version", "1.4.2"])

    output = capsys.readouterr().out
    assert code == 0
    assert bytes(device.memory[:4000]) == image
    assert device.app_version == 0x010402 and device.application_started
    assert device.opened == [("COM7", 57600, "E")]
    assert "Update complete" in output and "100%" in output and "AES-128" in output


def test_flash_a_hex_file_with_inline_key_and_options(device, tmp_path, capsys):
    image = make_image(1000, seed=2)
    (tmp_path / "app.hex").write_text(to_intel_hex(image, APP_ADDRESS), encoding="ascii")

    code = cli.main(["flash", str(tmp_path / "app.hex"), "--port", "COM3", "--baud", "115200", "--parity", "N",
                     "--key", crypto.format_key(DEFAULT_KEY), "--no-run", "--wait", "5"])

    assert code == 0
    assert bytes(device.memory[:1000]) == image
    assert not device.application_started
    assert device.opened == [("COM3", 115200, "N")]
    assert "Waiting up to 5 s" in capsys.readouterr().out


def test_pack_then_flash_the_package_without_key(device, key_file, tmp_path, capsys):
    image = make_image(2500, seed=3)
    (tmp_path / "app.bin").write_bytes(image)

    assert cli.main(["pack", str(tmp_path / "app.bin"), "--key-file", str(key_file), "--fw-version", "2.0"]) == 0
    package_path = tmp_path / "app.efw"
    assert UpdatePackage.load(package_path).decrypt(DEFAULT_KEY) == image
    assert image[:64] not in package_path.read_bytes()

    assert cli.main(["flash", str(package_path), "-p", "COM7"]) == 0
    assert bytes(device.memory[:2500]) == image and device.app_version == 0x020000
    assert "Encrypted package" in capsys.readouterr().out


def test_pack_checks_the_image_and_needs_a_key(key_file, tmp_path, capsys):
    (tmp_path / "wrong.bin").write_bytes(make_image(500, address=0x08000000))
    (tmp_path / "app.bin").write_bytes(make_image(500))

    assert cli.main(["pack", str(tmp_path / "wrong.bin"), "--key-file", str(key_file)]) == 1
    assert "0x08004000" in capsys.readouterr().err
    assert cli.main(["pack", str(tmp_path / "app.bin")]) == 1
    assert "key is required" in capsys.readouterr().err
    # Another layout of the Flash can be given on the command line
    assert cli.main(["pack", str(tmp_path / "wrong.bin"), "--key-file", str(key_file),
                     "--app-address", "0x08000000", "--app-size", "0x8000", "-o", str(tmp_path / "out.efw")]) == 0
    assert (tmp_path / "out.efw").exists()


def test_info_and_run(device, capsys):
    assert cli.main(["info", "-p", "COM7"]) == 0
    assert "none or invalid" in capsys.readouterr().out

    assert cli.main(["run", "-p", "COM7"]) == 1
    assert "no valid application" in capsys.readouterr().err

    device.install(make_image(100), version=0x010000)
    assert cli.main(["run", "-p", "COM7"]) == 0
    assert device.application_started


def test_errors_are_reported_with_exit_code_1(device, key_file, tmp_path, capsys):
    (tmp_path / "app.bin").write_bytes(make_image(500))

    assert cli.main(["flash", str(tmp_path / "app.bin"), "-p", "COM7"]) == 1
    assert "enter the AES key" in capsys.readouterr().err
    assert cli.main(["flash", str(tmp_path / "app.bin"), "-p", "COM7", "--key", "1234"]) == 1
    assert "2 bytes long" in capsys.readouterr().err
    assert cli.main(["flash", str(tmp_path / "missing.bin"), "-p", "COM7", "--key-file", str(key_file)]) == 1
    assert "missing.bin" in capsys.readouterr().err
    assert device.session is None and not device.app_valid, "nothing may have been sent"

    with pytest.raises(SystemExit):  # argparse: unknown firmware version
        cli.main(["flash", str(tmp_path / "app.bin"), "-p", "COM7", "--fw-version", "1.2.3.4"])


def test_unopenable_port_is_reported(monkeypatch, tmp_path, capsys):
    (tmp_path / "app.bin").write_bytes(make_image(500))
    assert cli.main(["info", "-p", "NO_SUCH_PORT_42"]) == 1
    assert "NO_SUCH_PORT_42" in capsys.readouterr().err


def test_keygen(tmp_path, capsys):
    key_path, header_path = tmp_path / "new.key", tmp_path / "aes_key.h"

    assert cli.main(["keygen", "--bits", "256", "--key-file", str(key_path), "--c-header", str(header_path)]) == 0
    key = crypto.load_key_file(key_path)
    assert len(key) == 32
    assert crypto.format_key(key) not in capsys.readouterr().out, "the key itself is not printed when it is stored"
    assert "0x%02X" % key[0] in header_path.read_text(encoding="utf-8")

    # Existing keys are not replaced by accident
    assert cli.main(["keygen", "--key-file", str(key_path)]) == 1
    assert "already exists" in capsys.readouterr().err
    assert cli.main(["keygen", "--c-header", str(header_path)]) == 1
    assert "already contains a key" in capsys.readouterr().err
    assert crypto.load_key_file(key_path) == key
    assert cli.main(["keygen", "--key-file", str(key_path), "--c-header", str(header_path), "--force"]) == 0
    assert crypto.load_key_file(key_path) != key

    # The header with the public example key may be replaced without --force
    header_path.write_text("#define BL_AES_KEY_IS_EXAMPLE 1\n", encoding="utf-8")
    assert cli.main(["keygen", "--c-header", str(header_path)]) == 0
    assert "BL_AES_KEY_IS_EXAMPLE" not in header_path.read_text(encoding="utf-8")

    # Without files the key is printed
    capsys.readouterr()
    assert cli.main(["keygen", "--bits", "192"]) == 0
    assert len(crypto.parse_key(capsys.readouterr().out)) == 24


def test_ports(monkeypatch, capsys):
    monkeypatch.setattr(cli, "list_serial_ports", lambda: [("COM3", "USB Serial Port"), ("COM10", "Bluetooth")])
    assert cli.main(["ports"]) == 0
    output = capsys.readouterr().out
    assert "COM3" in output and "USB Serial Port" in output and "COM10" in output

    monkeypatch.setattr(cli, "list_serial_ports", lambda: [])
    assert cli.main(["ports"]) == 0
    assert "No serial port" in capsys.readouterr().out


def test_help_and_version(capsys):
    for arguments in (["--help"], ["flash", "--help"], ["--version"]):
        with pytest.raises(SystemExit) as exit_info:
            cli.main(arguments)
        assert exit_info.value.code == 0
    assert "rs485_flasher" in capsys.readouterr().out
