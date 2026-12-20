"""Tests of the frame format, the frame parser and the device information block."""

from __future__ import annotations

import random
import struct
import zlib

import pytest
from rs485_flasher import protocol
from rs485_flasher.protocol import (
    Command,
    DeviceInfo,
    Frame,
    FrameParser,
    Status,
    encode_request,
    encode_response,
    format_version,
    parse_version,
    status_text,
)

# --------------------------------------------------------------------------- #
# Frames
# --------------------------------------------------------------------------- #


def test_frame_layout():
    frame = encode_request(Command.DATA, 0x42, b"\x01\x02\x03")
    assert frame[:2] == b"\x5A\xA5"
    assert frame[2:6] == bytes([Command.DATA, 0x42, 3, 0])
    assert frame[6:9] == b"\x01\x02\x03"
    assert struct.unpack("<I", frame[9:])[0] == zlib.crc32(frame[2:9])
    assert len(frame) == protocol.HEADER_SIZE + 3 + protocol.CRC_SIZE

    assert encode_response(Command.END, 7)[:2] == b"\xC3\x3C"
    assert protocol.crc32(b"123456789") == 0xCBF43926


def test_parser_roundtrip():
    payload = bytes(range(200))
    frames = FrameParser().feed(encode_response(Command.GET_INFO, 9, payload))
    assert frames == [Frame(Command.GET_INFO, 9, payload)]


def test_parser_accepts_a_frame_split_at_any_position():
    data = encode_response(Command.DATA, 3, b"\x00\x04\x00")
    for cut in range(1, len(data)):
        parser = FrameParser()
        assert parser.feed(data[:cut]) == []
        assert parser.feed(data[cut:]) == [Frame(Command.DATA, 3, b"\x00\x04\x00")]


def test_parser_handles_byte_by_byte_reception():
    data = encode_response(Command.END, 1, bytes(5)) + encode_response(Command.RUN_APP, 2, b"\x00")
    parser = FrameParser()
    frames = [frame for byte in data for frame in parser.feed(bytes([byte]))]
    assert frames == [Frame(Command.END, 1, bytes(5)), Frame(Command.RUN_APP, 2, b"\x00")]


def test_parser_returns_several_frames_of_one_read():
    data = b"".join(encode_response(Command.DATA, n, bytes([n])) for n in range(5))
    assert [frame.sequence for frame in FrameParser().feed(data)] == [0, 1, 2, 3, 4]


def test_parser_ignores_the_echo_of_the_request():
    request = encode_request(Command.DATA, 5, random.Random(1).randbytes(1034))
    response = encode_response(Command.DATA, 5, b"\x00\x02\x00")
    assert FrameParser().feed(request + response) == [Frame(Command.DATA, 5, b"\x00\x02\x00")]


def test_parser_skips_noise_and_damaged_frames():
    good = encode_response(Command.GET_INFO, 1, b"\x00" + bytes(40))
    damaged = bytearray(good)
    damaged[10] ^= 0x01
    noise = bytes([0xC3, 0xC3, 0x3C, 0xFF, 0x00, 0xC3])
    assert FrameParser().feed(noise + bytes(damaged) + noise + good) == [Frame(Command.GET_INFO, 1, b"\x00" + bytes(40))]


def test_start_pattern_inside_other_data_cannot_hide_the_real_frame():
    """A chance start-of-frame that announces a long payload must not swallow what follows."""
    fake_start = protocol.SOF_RESPONSE + struct.pack("<BBH", 3, 0, 1000)
    good = encode_response(Command.DATA, 8, b"\x00\x02\x00")
    parser = FrameParser()
    assert parser.feed(fake_start + bytes(20) + good) == [Frame(Command.DATA, 8, b"\x00\x02\x00")]
    # ... also when the real frame arrives with a later read
    assert parser.feed(fake_start + bytes(20)) == []
    assert parser.feed(good) == [Frame(Command.DATA, 8, b"\x00\x02\x00")]


def test_parser_skips_impossible_lengths_and_keeps_a_split_start():
    parser = FrameParser(max_payload=64)
    too_long = encode_response(Command.DATA, 1, bytes(65))
    good = encode_response(Command.DATA, 2, bytes(64))
    assert parser.feed(too_long + good[:1]) == []
    assert parser.feed(good[1:]) == [Frame(Command.DATA, 2, bytes(64))]


def test_parser_reset_forgets_partial_data():
    data = encode_response(Command.END, 1, bytes(5))
    parser = FrameParser()
    parser.feed(data[:6])
    parser.reset()
    assert parser.feed(data[6:]) == []


def test_parser_survives_random_garbage():
    rng = random.Random(7)
    parser = FrameParser()
    for _ in range(200):
        assert parser.feed(rng.randbytes(rng.randrange(1, 300))) == []
    assert parser.feed(encode_response(Command.END, 1, bytes(5))) == [Frame(Command.END, 1, bytes(5))]


def test_frame_rejects_an_oversized_payload():
    with pytest.raises(ValueError):
        encode_request(Command.DATA, 0, bytes(0x10000))


# --------------------------------------------------------------------------- #
# Status, version and device information
# --------------------------------------------------------------------------- #


def test_every_status_has_a_text():
    for status in Status:
        assert status_text(status)
    assert "0x7E" in status_text(0x7E)


@pytest.mark.parametrize("text, value", [
    ("1.2.3", 0x010203), ("1.2", 0x010200), ("1", 0x010000), ("0.0.1", 1), ("255.255.255", 0xFFFFFF),
    ("0x00010203", 0x010203), ("66051", 0x010203), ("", 0), (" 2.0.0 ", 0x020000),
])
def test_parse_version(text, value):
    assert parse_version(text) == value


@pytest.mark.parametrize("text", ["1.2.3.4", "1.256.0", "a.b", "-1", "0x100000000"])
def test_parse_version_rejects_nonsense(text):
    with pytest.raises(ValueError):
        parse_version(text)


def test_format_version():
    assert format_version(0x010203) == "1.2.3"
    assert format_version(0) == "0.0.0"
    assert format_version(0x12345678) == "0x12345678"
    assert parse_version(format_version(0x0A0B0C)) == 0x0A0B0C


def test_device_info_roundtrip_and_description():
    info = DeviceInfo(
        protocol_version=1, bootloader_version=(2, 0),
        flags=protocol.FLAG_ENCRYPTED | protocol.FLAG_APP_VALID, aes_key_bits=128, max_chunk=1024,
        app_address=0x08004000, app_max_size=0x4000, app_size=3364, app_crc32=0x6666E4C3, app_version=0x010203,
        uid=bytes(range(12)),
    )
    data = info.to_bytes()
    assert len(data) == protocol.INFO_SIZE
    assert DeviceInfo.from_bytes(data) == info
    assert DeviceInfo.from_bytes(data + b"future fields") == info, "a longer block of a newer bootloader is accepted"
    assert info.encrypted and info.app_valid and not info.update_active

    text = "\n".join(info.describe())
    assert "AES-128" in text and "1.2.3" in text and "3364 bytes" in text and "0x6666E4C3" in text

    with pytest.raises(ValueError):
        DeviceInfo.from_bytes(data[:-1])


def test_device_info_description_of_special_states():
    base = dict(protocol_version=1, bootloader_version=(2, 0), aes_key_bits=0, max_chunk=1024,
                app_address=0x08004000, app_max_size=0x4000, app_size=0, app_crc32=0, app_version=0, uid=bytes(12))
    assert "none or invalid" in "\n".join(DeviceInfo(flags=0, **base).describe())
    assert "plain firmware" in "\n".join(DeviceInfo(flags=0, **base).describe())
    assert "not verified" in "\n".join(DeviceInfo(flags=protocol.FLAG_APP_VALID, **base).describe())
    assert "in progress" in "\n".join(DeviceInfo(flags=protocol.FLAG_UPDATE_ACTIVE, **base).describe())
