"""Verify the C listener and serial primitive on emulated ARM instructions."""
import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESSIV
from emulator.harness import CFunctionHarness
from rs485_flasher.secure import SecureLink

KEY = bytes(range(32))


@pytest.mark.parametrize("size", [0, 1, 15, 16, 17, 31, 32, 33, 65, 1024])
def test_siv(library_elf, size):
    lib = CFunctionHarness(library_elf)
    msg = bytes(i % 251 for i in range(size))
    aad = bytes(range(18))
    key = lib.alloc(KEY)
    ad = lib.alloc(aad)
    data = lib.alloc(msg or b"x")
    tag = lib.alloc(16)
    lib.call("bl_seal", key, ad, len(aad), data, size, tag)
    expected = AESSIV(KEY).encrypt(msg, [aad])
    assert lib.read(tag, 16) == expected[:16]
    if size:
        assert lib.read(data, size) == expected[16:]
    assert lib.call("bl_open", key, ad, len(aad), data, size, tag) == 1
    if size:
        assert lib.read(data, size) == msg


def test_listener(library_elf):
    lib = CFunctionHarness(library_elf)
    ctx = lib.alloc(160)
    key = lib.alloc(KEY)
    uid = bytes(range(12))
    assert not lib.call("bl_app_init", ctx, key, lib.alloc(uid + bytes(4)))
    assert lib.call("bl_app_init", ctx, key, lib.alloc(uid + (7).to_bytes(4, "little")))
    link = SecureLink(KEY)
    query = link.wake_query()
    buf = lib.alloc(36)

    def feed(data, ms):
        return lib.call("bl_app_feed", ctx, lib.alloc(data), len(data), ms)

    assert not feed(SecureLink(bytes(32)).wake_query(), 0)
    assert not feed(query[:12], 1)
    assert not feed(query[12:], 250)
    assert not lib.call("bl_app_take_reply", ctx, buf)
    assert not feed(b"noise" + query[:9], 300)
    assert not feed(query[9:], 301)
    assert lib.call("bl_app_take_reply", ctx, buf)
    reply = lib.read(buf, 36)
    assert link.wake_proof(link.wake_query(), reply) is None
    proof = link.wake_proof(query, reply)
    assert proof
    assert not feed(proof[:8], 0xfffffff0)
    assert feed(proof[8:], 5)
    lib.call("bl_app_reset_rx", ctx)
    assert not feed(proof, 6)
    assert lib.call("bl_app_init", ctx, key, lib.alloc(uid + (8).to_bytes(4, "little")))
    assert not feed(query + proof, 7)


def test_wake_client(library_elf):
    from rs485_flasher.flasher import BootloaderClient
    lib = CFunctionHarness(library_elf)
    ctx = lib.alloc(160)
    assert lib.call("bl_app_init", ctx, lib.alloc(KEY), lib.alloc(bytes(range(16))))

    class Port:
        now = 0
        accepted = False
        def monotonic(self):
            return self.now
        def sleep(self, t):
            self.now += t
        def reset_input(self):
            self.queue = b""
        def write(self, data):
            self.accepted = lib.call("bl_app_feed", ctx, lib.alloc(data), len(data), int(self.now*1000))
            out = lib.alloc(36)
            if lib.call("bl_app_take_reply", ctx, out):
                self.queue = data + lib.read(out, 36)
        def read(self, timeout):
            self.now += min(0.001, timeout)
            data, self.queue = self.queue[:7], self.queue[7:]
            return data
    port = Port()
    BootloaderClient(port, link_key=KEY).wake()
    assert port.accepted
