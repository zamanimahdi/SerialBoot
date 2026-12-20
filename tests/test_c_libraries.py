"""Unit tests of the portable C libraries: aes.c, aes_ccm.c and crc32.c.

The functions are executed as Cortex-M0+ machine code (see
``emulator/harness.py``) and compared with the official test vectors and with
independent implementations: the ``cryptography`` package for AES and
AES-CCM, ``zlib`` for the CRC-32.
"""

from __future__ import annotations

import random
import zlib

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESCCM
from emulator.harness import CFunctionHarness

#: sizeof(aes_ctx_t) rounded up: 240 bytes of round keys + the round counter.
AES_CTX_SIZE = 256


@pytest.fixture(scope="module")
def lib(library_elf) -> CFunctionHarness:
    return CFunctionHarness(library_elf)


@pytest.fixture(autouse=True)
def _fresh_heap(lib):
    lib.reset_heap()


def make_context(lib: CFunctionHarness, key: bytes) -> int:
    """Calls aes_init() and returns the address of the context."""
    ctx = lib.alloc(AES_CTX_SIZE)
    assert lib.call("aes_init", ctx, lib.alloc(key), len(key) * 8) == 1
    return ctx


def reference_ecb_encrypt(key: bytes, block: bytes) -> bytes:
    encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return encryptor.update(block) + encryptor.finalize()


# --------------------------------------------------------------------------- #
# AES block cipher
# --------------------------------------------------------------------------- #

FIPS197_PLAINTEXT = bytes.fromhex("00112233445566778899aabbccddeeff")
FIPS197_VECTORS = [  # FIPS-197, appendix C: key, ciphertext
    ("000102030405060708090a0b0c0d0e0f", "69c4e0d86a7b0430d8cdb78070b4c55a"),
    ("000102030405060708090a0b0c0d0e0f1011121314151617", "dda97ca4864cdfe06eaf70a0ec0d7191"),
    ("000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f", "8ea2b7ca516745bfeafc49904b496089"),
]


@pytest.mark.parametrize("key_hex, ciphertext_hex", FIPS197_VECTORS, ids=["aes128", "aes192", "aes256"])
def test_aes_fips197_vectors(lib, key_hex, ciphertext_hex):
    ctx = make_context(lib, bytes.fromhex(key_hex))
    source = lib.alloc(FIPS197_PLAINTEXT)
    encrypted = lib.alloc(16)
    decrypted = lib.alloc(16)

    lib.call("aes_encrypt_block", ctx, source, encrypted)
    assert lib.read(encrypted, 16).hex() == ciphertext_hex
    assert lib.read(source, 16) == FIPS197_PLAINTEXT, "the input block must not be modified"

    lib.call("aes_decrypt_block", ctx, encrypted, decrypted)
    assert lib.read(decrypted, 16) == FIPS197_PLAINTEXT


def test_aes_works_in_place(lib):
    ctx = make_context(lib, bytes.fromhex(FIPS197_VECTORS[0][0]))
    block = lib.alloc(FIPS197_PLAINTEXT)
    lib.call("aes_encrypt_block", ctx, block, block)
    assert lib.read(block, 16).hex() == FIPS197_VECTORS[0][1]
    lib.call("aes_decrypt_block", ctx, block, block)
    assert lib.read(block, 16) == FIPS197_PLAINTEXT


def test_aes_fips197_appendix_b(lib):
    """The worked example of FIPS-197: also checks the last round key (appendix A.1)."""
    ctx = make_context(lib, bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c"))
    assert lib.read(ctx + 160, 16).hex() == "d014f9a8c9ee2589e13f0cc8b6630ca6"
    assert lib.read(ctx + 240, 1)[0] == 10, "AES-128 has 10 rounds"

    block = lib.alloc(bytes.fromhex("3243f6a8885a308d313198a2e0370734"))
    lib.call("aes_encrypt_block", ctx, block, block)
    assert lib.read(block, 16).hex() == "3925841d02dc09fbdc118597196a0b32"


@pytest.mark.parametrize("key_bits", [0, 64, 127, 129, 512])
def test_aes_rejects_unsupported_key_lengths(lib, key_bits):
    ctx = lib.alloc(b"\xA5" * AES_CTX_SIZE)
    assert lib.call("aes_init", ctx, lib.alloc(bytes(64)), key_bits) == 0
    assert lib.read(ctx, AES_CTX_SIZE) == b"\xA5" * AES_CTX_SIZE, "the context must stay untouched"


@pytest.mark.parametrize("key_size", [16, 24, 32])
def test_aes_matches_reference_on_random_blocks(lib, key_size):
    rng = random.Random(key_size)
    for _ in range(25):
        key = rng.randbytes(key_size)
        plaintext = rng.randbytes(16)
        ctx = make_context(lib, key)
        block = lib.alloc(plaintext)

        lib.call("aes_encrypt_block", ctx, block, block)
        assert lib.read(block, 16) == reference_ecb_encrypt(key, plaintext)
        lib.call("aes_decrypt_block", ctx, block, block)
        assert lib.read(block, 16) == plaintext
        lib.reset_heap()


# --------------------------------------------------------------------------- #
# AES-CCM
# --------------------------------------------------------------------------- #


def ccm_encrypt(lib, key: bytes, nonce: bytes, aad: bytes, plaintext: bytes, tag_size: int) -> tuple[int, bytes, bytes]:
    """Calls aes_ccm_encrypt(); returns (result, ciphertext, tag)."""
    ctx = make_context(lib, key)
    data = lib.alloc(plaintext)
    tag = lib.alloc(16)
    result = lib.call("aes_ccm_encrypt", ctx, lib.alloc(nonce), lib.alloc(aad) if aad else 0, len(aad),
                      data, len(plaintext), tag, tag_size)
    return result, lib.read(data, len(plaintext)), lib.read(tag, tag_size)


def ccm_decrypt(lib, key: bytes, nonce: bytes, aad: bytes, ciphertext: bytes, tag: bytes) -> tuple[int, bytes]:
    """Calls aes_ccm_decrypt(); returns (result, content of the data buffer)."""
    ctx = make_context(lib, key)
    data = lib.alloc(ciphertext)
    result = lib.call("aes_ccm_decrypt", ctx, lib.alloc(nonce), lib.alloc(aad) if aad else 0, len(aad),
                      data, len(ciphertext), lib.alloc(tag), len(tag))
    return result, lib.read(data, len(ciphertext))


def test_ccm_rfc3610_packet_vector_1(lib):
    key = bytes.fromhex("c0c1c2c3c4c5c6c7c8c9cacbcccdcecf")
    nonce = bytes.fromhex("00000003020100a0a1a2a3a4a5")
    aad = bytes(range(8))
    plaintext = bytes(range(8, 31))
    expected = bytes.fromhex("588c979a61c663d2f066d0c2c0f989806d5f6b61dac38417e8d12cfdf926e0")

    result, ciphertext, tag = ccm_encrypt(lib, key, nonce, aad, plaintext, 8)
    assert result == 1
    assert ciphertext + tag == expected

    result, recovered = ccm_decrypt(lib, key, nonce, aad, ciphertext, tag)
    assert result == 1
    assert recovered == plaintext


def _ccm_cases() -> list[tuple[int, int, int, int]]:
    """(key size, tag size, message size, AAD size) combinations around all block boundaries."""
    rng = random.Random(3610)
    sizes = [0, 1, 15, 16, 17, 31, 32, 33, 64, 100, 255, 256, 1000, 1024]
    aad_sizes = [0, 0, 0, 1, 13, 14, 15, 16, 29, 30, 31, 64]
    cases = [(key_size, 8, size, 0) for key_size in (16, 24, 32) for size in (16, 1024)]  # as used by the bootloader
    for _ in range(48):
        cases.append((rng.choice([16, 24, 32]), rng.choice([4, 6, 8, 10, 12, 14, 16]),
                      rng.choice(sizes), rng.choice(aad_sizes)))
    return cases


@pytest.mark.parametrize("key_size, tag_size, size, aad_size", _ccm_cases())
def test_ccm_matches_reference(lib, key_size, tag_size, size, aad_size):
    rng = random.Random(f"{key_size}/{tag_size}/{size}/{aad_size}")
    key, nonce = rng.randbytes(key_size), rng.randbytes(13)
    aad, plaintext = rng.randbytes(aad_size), rng.randbytes(size)
    reference = AESCCM(key, tag_length=tag_size).encrypt(nonce, plaintext, aad or None)

    result, ciphertext, tag = ccm_encrypt(lib, key, nonce, aad, plaintext, tag_size)
    assert result == 1
    assert ciphertext + tag == reference

    lib.reset_heap()
    result, recovered = ccm_decrypt(lib, key, nonce, aad, reference[:size], reference[size:])
    assert result == 1
    assert recovered == plaintext


@pytest.mark.parametrize("damage", ["tag", "ciphertext", "nonce", "aad", "key"])
def test_ccm_rejects_any_modification(lib, damage):
    rng = random.Random(damage)
    key, nonce, aad, plaintext = rng.randbytes(16), rng.randbytes(13), rng.randbytes(20), rng.randbytes(100)
    sealed = AESCCM(key, tag_length=8).encrypt(nonce, plaintext, aad)
    ciphertext, tag = sealed[:100], sealed[100:]

    def flip(data: bytes, bit: int = 0) -> bytes:
        index = rng.randrange(len(data))
        return data[:index] + bytes([data[index] ^ (1 << bit)]) + data[index + 1:]

    if damage == "tag":
        tag = flip(tag, 7)
    elif damage == "ciphertext":
        ciphertext = flip(ciphertext)
    elif damage == "nonce":
        nonce = flip(nonce)
    elif damage == "aad":
        aad = flip(aad)
    else:
        key = flip(key)

    # Make sure the reference agrees that this must fail
    with pytest.raises(InvalidTag):
        AESCCM(key, tag_length=8).decrypt(nonce, ciphertext + tag, aad)

    result, buffer = ccm_decrypt(lib, key, nonce, aad, ciphertext, tag)
    assert result == 0
    assert buffer == bytes(100), "unauthenticated plaintext must be wiped"


@pytest.mark.parametrize("tag_size", [0, 2, 3, 5, 7, 17, 18])
def test_ccm_rejects_invalid_tag_sizes(lib, tag_size):
    plaintext = bytes(range(32))
    result, data, _tag = ccm_encrypt(lib, bytes(16), bytes(13), b"", plaintext, tag_size)
    assert result == 0
    assert data == plaintext, "nothing may be modified when the parameters are invalid"


# --------------------------------------------------------------------------- #
# CRC-32 (software implementation; the hardware one is covered by the
# bootloader tests, where every frame depends on it)
# --------------------------------------------------------------------------- #


def test_crc32_check_value(lib):
    assert lib.call("crc32_calculate", lib.alloc(b"123456789"), 9) == 0xCBF43926


@pytest.mark.parametrize("size", [0, 1, 2, 3, 4, 5, 7, 8, 9, 31, 32, 33, 1000, 4096])
def test_crc32_matches_zlib(lib, size):
    data = random.Random(size).randbytes(size)
    assert lib.call("crc32_calculate", lib.alloc(data), size) == zlib.crc32(data)


def test_crc32_incremental(lib):
    data = random.Random(32).randbytes(300)
    buffer = lib.alloc(data)
    lib.call("crc32_start")
    lib.call("crc32_update", buffer, 1)
    lib.call("crc32_update", buffer + 1, 0)
    lib.call("crc32_update", buffer + 1, 150)
    lib.call("crc32_update", buffer + 151, 149)
    assert lib.call("crc32_finish") == zlib.crc32(data)
