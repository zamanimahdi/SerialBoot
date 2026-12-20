"""Tests of the AES key handling and of the AES-CCM sealing."""

from __future__ import annotations

import re

import pytest
from rs485_flasher import crypto
from rs485_flasher.crypto import AesKeyError

KEY128 = bytes(range(16))


@pytest.mark.parametrize("text", [
    "000102030405060708090A0B0C0D0E0F",
    "000102030405060708090a0b0c0d0e0f",
    "00 01 02 03 04 05 06 07 08 09 0A 0B 0C 0D 0E 0F",
    "00:01:02:03:04:05:06:07:08:09:0A:0B:0C:0D:0E:0F",
    "{ 0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07,\n  0x08, 0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x0E, 0x0F }",
    "  0001-0203-0405-0607-0809-0A0B-0C0D-0E0F\n",
])
def test_parse_key_accepts_the_usual_notations(text):
    assert crypto.parse_key(text) == KEY128


@pytest.mark.parametrize("size", [16, 24, 32])
def test_parse_key_accepts_all_aes_key_lengths(size):
    key = bytes(range(size))
    assert crypto.parse_key(crypto.format_key(key)) == key


@pytest.mark.parametrize("text, message", [
    ("", "empty"),
    ("   ", "empty"),
    ("0001020304050607", "8 bytes"),
    ("00" * 17, "17 bytes"),
    ("000102030405060708090A0B0C0D0E0", "odd"),
    ("000102030405060708090A0B0C0D0EZZ", "hexadecimal"),
    ("my secret key", "hexadecimal"),
])
def test_parse_key_rejects_invalid_keys(text, message):
    with pytest.raises(AesKeyError, match=message):
        crypto.parse_key(text)


def test_key_file_roundtrip(tmp_path):
    key = crypto.generate_key(256)
    path = tmp_path / "product.key"
    path.write_text(crypto.key_file_text(key), encoding="utf-8")
    assert crypto.load_key_file(path) == key

    (tmp_path / "bad.key").write_text("# only a comment\n", encoding="utf-8")
    with pytest.raises(AesKeyError, match="bad.key"):
        crypto.load_key_file(tmp_path / "bad.key")


@pytest.mark.parametrize("bits", [128, 192, 256])
def test_generate_key(bits):
    first, second = crypto.generate_key(bits), crypto.generate_key(bits)
    assert len(first) == bits // 8
    assert first != second
    with pytest.raises(ValueError):
        crypto.generate_key(bits + 1)


@pytest.mark.parametrize("size", [16, 24, 32])
def test_c_header_contains_exactly_the_key(size):
    key = bytes(range(0x80, 0x80 + size))
    header = crypto.key_c_header(key)

    # What a C compiler sees: the macro with its continuation lines joined
    macro = re.search(r"#define BL_AES_KEY((?:.*\\\n)+.*)", header).group(1)
    assert bytes(int(value, 16) for value in re.findall(r"0x([0-9A-F]{2})", macro)) == key
    assert "BL_AES_KEY_IS_EXAMPLE" not in header, "a generated key must not be reported as the example key"
    assert header.count("#ifndef AES_KEY_H") == 1 and header.rstrip().endswith("#endif /* AES_KEY_H */")
    assert f"AES-{size * 8}" in header


def test_record_nonce():
    nonce = crypto.record_nonce(bytes(range(11)), 0x0102)
    assert nonce == bytes(range(11)) + b"\x01\x02"
    assert len(nonce) == crypto.CCM_NONCE_SIZE
    with pytest.raises(ValueError):
        crypto.record_nonce(bytes(10), 0)
    with pytest.raises(ValueError):
        crypto.record_nonce(bytes(11), 0x10000)


def test_seal_and_unseal():
    nonce = crypto.record_nonce(bytes(11), 1)
    sealed = crypto.seal(KEY128, nonce, b"firmware record")
    assert len(sealed) == len(b"firmware record") + 8
    assert sealed[:15] != b"firmware record"
    assert crypto.unseal(KEY128, nonce, sealed) == b"firmware record"

    for damaged in (sealed[:-1] + bytes([sealed[-1] ^ 1]), bytes([sealed[0] ^ 1]) + sealed[1:]):
        with pytest.raises(ValueError, match="authentication"):
            crypto.unseal(KEY128, nonce, damaged)
    with pytest.raises(ValueError):
        crypto.unseal(KEY128, crypto.record_nonce(bytes(11), 2), sealed)
    with pytest.raises(ValueError):
        crypto.unseal(bytes(16), nonce, sealed)
    with pytest.raises(AesKeyError):
        crypto.seal(bytes(15), nonce, b"x")


def test_seal_matches_the_rfc3610_test_vector():
    """Packet vector #1 of RFC 3610 has no additional data in our use; check the primitive itself."""
    from cryptography.hazmat.primitives.ciphers.aead import AESCCM

    key = bytes.fromhex("c0c1c2c3c4c5c6c7c8c9cacbcccdcecf")
    nonce = bytes.fromhex("00000003020100a0a1a2a3a4a5")
    expected = bytes.fromhex("588c979a61c663d2f066d0c2c0f989806d5f6b61dac38417e8d12cfdf926e0")
    assert AESCCM(key, tag_length=8).encrypt(nonce, bytes(range(8, 31)), bytes(range(8))) == expected
    # seal() uses the same primitive without additional data
    assert crypto.seal(key, nonce, bytes(range(8, 31))) == AESCCM(key, tag_length=8).encrypt(
        nonce, bytes(range(8, 31)), None)
