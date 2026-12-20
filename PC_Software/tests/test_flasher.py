"""Tests of the bootloader client against a simulated device."""

from __future__ import annotations

import dataclasses
import threading

import pytest
from conftest import make_image
from fake_device import FakeBootloader, FakeTransport
from rs485_flasher import protocol
from rs485_flasher.firmware import FirmwareImage, ImageError, UpdatePackage
from rs485_flasher.flasher import (
    BootloaderClient,
    BootloaderError,
    CancelledError,
    DeviceError,
    IncompatibleError,
    NoResponseError,
    check_package,
    package_for_device,
)
from rs485_flasher.protocol import Command, Status, encode_response

# --------------------------------------------------------------------------- #
# Complete update
# --------------------------------------------------------------------------- #


def test_encrypted_update(client, device, key, log):
    image = make_image(5000, seed=1)
    progress = []
    info = client.get_info()
    package = package_for_device(info, FirmwareImage(image), key=key, version=0x010200)

    result = client.flash(package, progress=lambda done, total: progress.append((done, total)))

    assert bytes(device.memory[:5000]) == image
    assert result.app_valid and result.app_version == 0x010200 and result.app_crc32 == protocol.crc32(image)
    assert device.application_started
    assert progress[0] == (0, 5000) and progress[-1] == (5000, 5000)
    assert [done for done, _ in progress] == sorted(done for done, _ in progress)
    assert any("Update complete" in line for line in log)
    # Nothing but ciphertext went over the wire
    wire = b"".join(frame.payload for frame in device.requests)
    assert image[100:164] not in wire


def test_plain_update():
    device = FakeBootloader(key=None)
    client = BootloaderClient(FakeTransport(device))
    image = make_image(3000, seed=2)

    package = package_for_device(client.get_info(), FirmwareImage(image), version=5)
    client.flash(package, run=False)

    assert not package.encrypted
    assert bytes(device.memory[:3000]) == image
    assert not device.application_started


def test_update_from_a_package_file_needs_no_key(client, device, key, tmp_path):
    image = make_image(2000, seed=3)
    UpdatePackage.build(image, version=7, key=key).save(tmp_path / "app.efw")

    client.flash(UpdatePackage.load(tmp_path / "app.efw"))
    assert bytes(device.memory[:2000]) == image and device.app_version == 7


def test_package_is_cut_to_the_record_size_of_the_device(key):
    device = FakeBootloader(max_chunk=260)  # not a multiple of 8: the PC software rounds down
    client = BootloaderClient(FakeTransport(device))
    image = make_image(1000, seed=4)

    package = package_for_device(client.get_info(), FirmwareImage(image), key=key)
    assert package.chunk_size == 256
    client.flash(package)
    assert bytes(device.memory[:1000]) == image


# --------------------------------------------------------------------------- #
# Errors reported by the device
# --------------------------------------------------------------------------- #


def test_wrong_key_is_reported(client, device):
    device.install(make_image(500, seed=5), version=1)
    package = package_for_device(client.get_info(), FirmwareImage(make_image(600, seed=6)), key=bytes(16))

    with pytest.raises(DeviceError) as error:
        client.flash(package)
    assert error.value.status == Status.AUTH_FAILED and error.value.command == Command.START
    assert "wrong key" in str(error.value)
    assert device.app_valid, "the installed application must survive"


def test_incompatible_combinations_are_refused_before_anything_is_sent(client, device, key):
    info = client.get_info()
    image = FirmwareImage(make_image(1000))
    sent = len(device.requests)

    with pytest.raises(IncompatibleError, match="enter the AES key"):
        package_for_device(info, image, key=None)
    with pytest.raises(IncompatibleError, match="AES-128"):
        package_for_device(info, image, key=bytes(32))
    with pytest.raises(ImageError):
        package_for_device(info, FirmwareImage(make_image(1000, address=0x08000000)), key=key)
    with pytest.raises(IncompatibleError, match="only accepts AES-encrypted"):
        client.flash(UpdatePackage.build(image.data), info=info)
    with pytest.raises(IncompatibleError, match="AES-256"):
        client.flash(UpdatePackage.build(image.data, key=bytes(32)), info=info)
    with pytest.raises(IncompatibleError, match="records of 2048"):
        client.flash(UpdatePackage.build(image.data, key=key, chunk_size=2048), info=info)
    assert len(device.requests) == sent

    plain_info = FakeBootloader(key=None).info()
    with pytest.raises(IncompatibleError, match="without AES"):
        package_for_device(plain_info, image, key=key)
    with pytest.raises(IncompatibleError, match="without AES"):
        check_package(plain_info, UpdatePackage.build(image.data, key=key))

    small_info = FakeBootloader(app_max_size=512).info()
    with pytest.raises(IncompatibleError, match="does not fit"):
        check_package(small_info, UpdatePackage.build(image.data, key=key))


def test_other_protocol_version_is_refused(client, device, key):
    newer = dataclasses.replace(device.info(), protocol_version=9)
    with pytest.raises(IncompatibleError, match="protocol version 9"):
        client.flash(UpdatePackage.build(make_image(100), key=key), info=newer)
    assert device.requests == []


def test_run_without_application(client):
    with pytest.raises(DeviceError) as error:
        client.run_application()
    assert error.value.status == Status.NO_APPLICATION


# --------------------------------------------------------------------------- #
# Unreliable line
# --------------------------------------------------------------------------- #


def test_lost_request_and_lost_response_are_repeated(client, device, transport, key, log):
    image = make_image(4000, seed=7)
    package = package_for_device(client.get_info(), FirmwareImage(image), key=key)

    transport.lose_requests = 1
    client.start(package)
    transport.lose_responses = 1
    assert client.send_record(1, package.records[0]) == 2  # the repetition is acknowledged again
    for index, record in enumerate(package.records[1:], start=2):
        client.send_record(index, record)
    transport.lose_responses = 1
    assert client.finish() == protocol.crc32(image)

    assert bytes(device.memory[:4000]) == image
    assert sum("repeating" in line for line in log) == 3


def test_silent_device(client, transport, log):
    transport.lose_requests = 1000
    start = transport.monotonic()
    with pytest.raises(NoResponseError, match="GET_INFO"):
        client.get_info()
    assert len([line for line in log if "repeating" in line]) == 3, "4 attempts by default"
    assert transport.monotonic() - start == pytest.approx(4 * 0.5)


def test_run_command_without_answer_is_not_an_error(client, device, transport, key):
    device.install(make_image(100))
    transport.lose_responses = 1000
    assert client.run_application() is False
    assert device.application_started


def test_echo_and_noise_in_front_of_the_response(client, device, transport, key):
    transport.echo = True
    transport.prefix = b"\xC3\x00\xFF\x3C"
    image = make_image(3000, seed=8)
    client.flash(package_for_device(client.get_info(), FirmwareImage(image), key=key))
    assert bytes(device.memory[:3000]) == image


def test_answer_to_an_earlier_request_is_ignored(client, device, transport):
    stale = encode_response(Command.GET_INFO, 0x55, bytes([Status.OK]) + bytes(40))
    transport.prefix = stale
    info = client.get_info()
    assert info.uid == bytes(range(12)), "the stale frame (all zero) must not be taken as the answer"


def test_malformed_responses():
    class BrokenDevice(FakeBootloader):
        def _execute(self, command, payload):
            return Status.OK, b""  # no data at all

    client = BootloaderClient(FakeTransport(BrokenDevice()))
    with pytest.raises(BootloaderError, match="too short"):
        client.get_info()
    with pytest.raises(BootloaderError, match="malformed"):
        client.send_record(1, bytes(16))
    with pytest.raises(BootloaderError, match="malformed"):
        client.finish()


def test_transfer_out_of_step_is_detected(client, device, key):
    image = make_image(3000, seed=9)
    package = package_for_device(client.get_info(), FirmwareImage(image), key=key)
    original = device._data

    def skipping(payload):
        status = original(payload)
        if device.session and device.session["next"] == 2:
            device.session["next"] = 3  # the device miscounts
        return status

    device._data = skipping
    with pytest.raises(BootloaderError, match="out of step"):
        client.flash(package)


# --------------------------------------------------------------------------- #
# Waiting and cancelling
# --------------------------------------------------------------------------- #


def test_wait_for_device(client, transport, log):
    transport.lose_requests = 5  # the device is switched on after a while
    info = client.wait_for_device(10.0)
    assert info.protocol_version == protocol.PROTOCOL_VERSION
    assert not any("repeating" in line for line in log), "polling is not reported as an error"

    transport.lose_requests = 1000
    start = transport.monotonic()
    with pytest.raises(NoResponseError, match="within 2 s"):
        client.wait_for_device(2.0)
    assert 2.0 <= transport.monotonic() - start < 2.3


def test_cancel(device, key):
    cancel = threading.Event()
    transport = FakeTransport(device)
    client = BootloaderClient(transport, cancel_event=cancel)
    package = package_for_device(client.get_info(), FirmwareImage(make_image(8000, seed=10)), key=key)

    def progress(done: int, _total: int) -> None:
        if done >= 2048:
            cancel.set()

    with pytest.raises(CancelledError):
        client.flash(package, progress=progress)
    assert device.session is not None and device.session["written"] == 2048
    assert not device.app_valid
