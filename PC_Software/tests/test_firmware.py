"""Tests of the firmware image loader and of the update package."""

from __future__ import annotations

import struct

import pytest
from conftest import APP_ADDRESS, make_image, to_intel_hex
from rs485_flasher import crypto, protocol
from rs485_flasher.firmware import FirmwareImage, ImageError, UpdatePackage, is_package_file, parse_intel_hex

KEY = bytes(range(16))

# --------------------------------------------------------------------------- #
# Intel HEX
# --------------------------------------------------------------------------- #


def test_intel_hex_roundtrip():
    image = make_image(5000, seed=1)
    base, data = parse_intel_hex(to_intel_hex(image, APP_ADDRESS))
    assert base == APP_ADDRESS
    assert data == image


def test_intel_hex_crossing_a_64k_boundary():
    image = make_image(300, seed=2)
    base, data = parse_intel_hex(to_intel_hex(image, 0x0800FF80))
    assert (base, data) == (0x0800FF80, image)


def test_intel_hex_fills_gaps_with_erased_flash():
    text = (":020000040800F2\n"
            ":0400000001020304F2\n"
            ":0400100005060708D2\n"
            ":00000001FF\n")
    base, data = parse_intel_hex(text)
    assert base == 0x08000000
    assert data == b"\x01\x02\x03\x04" + b"\xFF" * 12 + b"\x05\x06\x07\x08"


def test_intel_hex_with_extended_segment_address():
    text = ":020000021000EC\n:040000001122334452\n:00000001FF\n"
    assert parse_intel_hex(text) == (0x10000, b"\x11\x22\x33\x44")


@pytest.mark.parametrize("text, message", [
    (":0400000001020304F3\n:00000001FF\n", "checksum"),
    ("0400000001020304F2\n", "does not start"),
    (":04000000010203F2\n", "record length"),
    (":0400000001020304ZZ\n", "hexadecimal"),
    (":0400000601020304EC\n", "record type"),
    (":00000001FF\n", "no data"),
    ("", "no data"),
])
def test_intel_hex_errors(text, message):
    with pytest.raises(ImageError, match=message):
        parse_intel_hex(text)


# --------------------------------------------------------------------------- #
# Firmware image
# --------------------------------------------------------------------------- #


def test_load_binary_and_hex(tmp_path):
    image = make_image(3000, seed=3)
    (tmp_path / "app.bin").write_bytes(image)
    (tmp_path / "app.hex").write_text(to_intel_hex(image, APP_ADDRESS), encoding="ascii")

    binary = FirmwareImage.load(tmp_path / "app.bin")
    assert (binary.data, binary.base_address, binary.size) == (image, None, 3000)
    assert binary.crc32 == protocol.crc32(image)

    from_hex = FirmwareImage.load(tmp_path / "app.hex")
    assert (from_hex.data, from_hex.base_address) == (image, APP_ADDRESS)

    (tmp_path / "empty.bin").write_bytes(b"")
    with pytest.raises(ImageError, match="empty"):
        FirmwareImage.load(tmp_path / "empty.bin")
    with pytest.raises(OSError):
        FirmwareImage.load(tmp_path / "missing.bin")


def test_check_accepts_a_proper_application():
    FirmwareImage(make_image(0x4000)).check()
    FirmwareImage(make_image(100), base_address=APP_ADDRESS).check(APP_ADDRESS, 0x4000)


@pytest.mark.parametrize("image, message", [
    (FirmwareImage(make_image(0x4001)), "does not fit"),
    (FirmwareImage(b"\x00\x20\x00\x20"), "too small"),
    (FirmwareImage(make_image(100), base_address=0x08000000), "starts at 0x08000000"),
    (FirmwareImage(struct.pack("<II", 0x08002000, 0x08004009) + bytes(8)), "stack pointer"),
    (FirmwareImage(struct.pack("<II", 0x20002001, 0x08004009) + bytes(8)), "stack pointer"),
    (FirmwareImage(struct.pack("<II", 0x20002000, 0x08000101) + bytes(8)), "reset handler"),
    (FirmwareImage(struct.pack("<II", 0x20002000, 0x08004008) + bytes(8)), "reset handler"),
    (FirmwareImage(struct.pack("<II", 0x20002000, 0x08008001) + bytes(8)), "reset handler"),
    (FirmwareImage(b"\xFF" * 64), "stack pointer"),
])
def test_check_rejects_what_is_not_an_application_for_the_device(image, message):
    with pytest.raises(ImageError, match=message):
        image.check(APP_ADDRESS, 0x4000)


# --------------------------------------------------------------------------- #
# Update package
# --------------------------------------------------------------------------- #


def test_plain_package():
    image = make_image(2500, seed=4)
    package = UpdatePackage.build(image, version=0x010200)

    assert not package.encrypted and package.key_bits == 0
    assert package.start_payload == struct.pack("<IIII", protocol.IMAGE_MAGIC, 2500, protocol.crc32(image), 0x010200)
    assert [len(record) for record in package.records] == [1024, 1024, 452]
    assert b"".join(package.records) == image
    assert package.decrypt(b"") == image
    assert "plain" in package.describe() and "1.2.0" in package.describe()


@pytest.mark.parametrize("key_size", [16, 24, 32])
def test_encrypted_package(key_size):
    key = bytes(range(key_size))
    image = make_image(2500, seed=5)
    package = UpdatePackage.build(image, version=3, key=key, chunk_size=512)

    assert package.encrypted and package.key_bits == key_size * 8
    assert len(package.start_payload) == protocol.IMAGE_NONCE_SIZE + protocol.IMAGE_HEADER_SIZE + protocol.IMAGE_TAG_SIZE
    assert package.start_payload[: protocol.IMAGE_NONCE_SIZE] == package.image_nonce
    assert [len(record) for record in package.records] == [520, 520, 520, 520, 460]
    assert image[:64] not in b"".join(package.records), "the records must not contain plain firmware"

    # Every record is sealed with the nonce of the image and its own index
    header = crypto.unseal(key, crypto.record_nonce(package.image_nonce, 0), package.start_payload[11:])
    assert header == struct.pack("<IIII", protocol.IMAGE_MAGIC, 2500, protocol.crc32(image), 3)
    assert crypto.unseal(key, crypto.record_nonce(package.image_nonce, 2), package.records[1]) == image[512:1024]

    assert package.decrypt(key) == image
    with pytest.raises(ImageError, match="authentication"):
        package.decrypt(bytes(key_size))


def test_every_package_gets_a_fresh_nonce():
    image = make_image(100)
    first, second = UpdatePackage.build(image, key=KEY), UpdatePackage.build(image, key=KEY)
    assert first.image_nonce != second.image_nonce
    assert first.records != second.records


@pytest.mark.parametrize("arguments, message", [
    (dict(image=b""), "empty"),
    (dict(image=bytes(100), chunk_size=0), "record size"),
    (dict(image=bytes(100), chunk_size=100), "record size"),
    (dict(image=bytes(100), chunk_size=8192), "record size"),
    (dict(image=bytes(100), key=KEY, nonce=bytes(5)), "nonce"),
])
def test_build_rejects_invalid_parameters(arguments, message):
    with pytest.raises(ImageError, match=message):
        UpdatePackage.build(**arguments)


def test_package_file_roundtrip(tmp_path):
    image = make_image(3000, seed=6)
    package = UpdatePackage.build(image, version=0x020100, key=KEY)
    path = tmp_path / "app.efw"
    package.save(path)

    assert is_package_file(path)
    loaded = UpdatePackage.load(path)
    assert loaded == package
    assert loaded.decrypt(KEY) == image

    (tmp_path / "app.bin").write_bytes(image)
    assert not is_package_file(tmp_path / "app.bin")
    assert not is_package_file(tmp_path / "missing.efw")


def test_plain_package_cannot_be_stored():
    with pytest.raises(ImageError, match="encrypted"):
        UpdatePackage.build(make_image(100)).to_bytes()


def test_damaged_package_file_is_detected():
    blob = UpdatePackage.build(make_image(1500, seed=7), key=KEY).to_bytes()
    for position in range(0, len(blob), 37):
        damaged = bytearray(blob)
        damaged[position] ^= 0x10
        with pytest.raises(ImageError):
            UpdatePackage.from_bytes(bytes(damaged))
    for size in (0, 10, 60, len(blob) - 1):
        with pytest.raises(ImageError):
            UpdatePackage.from_bytes(blob[:size])
    with pytest.raises(ImageError):
        UpdatePackage.from_bytes(blob + b"\x00")
