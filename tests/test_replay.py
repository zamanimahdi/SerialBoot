"""Production protocol invariants on compiled Cortex-M0+ firmware."""
import struct
import pytest
from emulator.stm32g030 import PowerCut
from rs485_flasher.flasher import BootloaderClient, NoResponseError
from support import make_app

KEY = bytes(range(32))
BASE = 0x08002800


def client(b):
    return BootloaderClient(b.transport, link_key=KEY, attempts=1)


def record(n):
    return struct.pack("<II", n, n ^ 0xffffffff)


def deliver(b, frames):
    """Inject already recorded requests, with a quiet gap for the half-duplex reply."""
    b.transport.sleep(0.01)
    for data in frames:
        b.transport.write(data)
        b.transport.sleep(0.032 + len(data)*(11/57600 + 0.00012))
        b.transport.reset_input()


@pytest.mark.parametrize("reset", [None, "power", "software"])
def test_full_trace_cannot_program_again(make_bench, reset):
    b = make_bench("secure")
    b.client = client(b)
    b.install(make_app(128, seed=11))
    trace = list(b.transport.sent)
    current = make_app(256, seed=23)
    b.install(current, version=2)
    if reset:
        b.mcu.reset(reset)
        b.mcu.run(0.01)
    count = b.mcu.flash_operations
    settings = b.settings()
    deliver(b, trace)
    assert b.mcu.flash_operations == count
    assert b.app_area(len(current)) == current and b.settings() == settings
    assert client(b).get_info().app_version == 2


def test_replayed_start_and_data_during_transfer(make_bench):
    b = make_bench("secure")
    b.client = client(b)
    image = make_app(1032)
    package = b.package(image)
    b.client.start(package)
    start = b.transport.sent[-1]
    count = b.mcu.flash_operations
    deliver(b, [start])
    assert b.mcu.flash_operations == count
    b.client.send_record(1, package.records[0])
    count = b.mcu.flash_operations
    deliver(b, [start, b.transport.sent[-1]])
    assert b.mcu.flash_operations == count
    assert b.client.send_record(2, package.records[1]) == 3
    b.client.finish()
    assert b.app_area(len(image)) == image


def test_reconnect_and_identical_retry(make_bench):
    b = make_bench("secure")
    b.client = BootloaderClient(b.transport, link_key=KEY, attempts=2)
    package = b.package(make_app(256))
    before = b.mcu.flash_operations
    sent = len(b.transport.sent)
    b.transport.response_filter = lambda data: b"" if len(b.transport.sent) == sent+1 else data
    b.client.transact(2, package.start_payload, timeout=0.45)
    assert b.transport.sent[-1] == b.transport.sent[-2]
    assert b.mcu.flash_operations == before + 13
    b.transport.sleep(0.01)  # let the previous client release the half-duplex bus
    assert client(b).get_info().update_active


def test_same_keys_different_board(make_bench):
    a = make_bench("secure")
    a.client = client(a)
    a.install(make_app(256))
    b = make_bench("secure")
    b.mcu.write_memory(b.mcu.UID_ADDRESS, bytes(reversed(b.mcu.UID)))
    count = b.mcu.flash_operations
    deliver(b, a.transport.sent)
    assert b.mcu.flash_operations == count
    assert not client(b).get_info().app_valid


@pytest.mark.parametrize("cut", [1, 2])
def test_journal_rotation_power_loss(make_bench, cut):
    b = make_bench("secure", power_up=False)
    m = b.mcu
    m.load_flash(BASE, b"".join(record(i) for i in range(257,513)))
    m.load_flash(BASE+2048, b"".join(record(i) for i in range(1,257)))
    m.power_cut_at_operation = cut
    with pytest.raises(PowerCut):
        b.power_up(0.10)
    m.power_cut_at_operation = None
    b.power_up(0.10)
    assert m.read_memory(BASE+2048, 8) == record(513)
    assert m.read_memory(BASE+2040, 8) == record(512)
    assert client(b).get_info().encrypted


@pytest.mark.parametrize("invalid", [record(0xffffffff), bytes(8)])
def test_bad_journal_fails_closed(make_bench, invalid):
    b = make_bench("secure", power_up=False)
    b.mcu.load_flash(BASE, invalid)
    b.power_up()
    with pytest.raises(NoResponseError):
        client(b).get_info(timeout=0.08)
    assert b.mcu.flash_operations == 0


def test_torn_slot_skipped(make_bench):
    b = make_bench("secure", power_up=False)
    b.mcu.load_flash(BASE, record(44) + record(45)[:4] + bytes(4))
    b.power_up()
    assert b.mcu.read_memory(BASE+16, 8) == record(45)
    assert client(b).get_info().encrypted


def test_first_start_after_reset_requires_new_epoch(make_bench):
    from rs485_flasher.firmware import UpdatePackage
    b = make_bench("secure")
    package = UpdatePackage.build(make_app(256), key=b.firmware.key, version=1)
    client(b).start(package)  # START is the first command, index 0
    trace = list(b.transport.sent)
    b.power_up(0.01)
    count = b.mcu.flash_operations
    deliver(b, trace)  # correct device, index 0, wrong epoch
    assert b.mcu.flash_operations == count
    client(b).start(package)
    assert b.mcu.flash_operations == count + 13


def test_v2_packet_not_accepted(make_bench):
    from cryptography.hazmat.primitives.ciphers.aead import AESSIV
    from rs485_flasher.protocol import encode_request
    b = make_bench("secure")
    b.client = client(b)
    package = b.package(make_app(256))
    old = AESSIV(KEY).encrypt(bytes(16) + b"\x02" + package.start_payload, [b"Q\x01"])
    count = b.mcu.flash_operations
    deliver(b, [encode_request(0x7e, 1, old)])
    assert b.mcu.flash_operations == count
    assert not client(b).get_info().update_active


def test_old_request_after_sequence_wrap(make_bench):
    b = make_bench("secure")
    b.client = client(b)
    package = b.package(make_app(256))
    b.client.start(package)
    previous = b.transport.sent[-1]
    b.client.get_info()  # replace the one-entry retry cache
    # Simulate the low byte coming round again without 256 full exchanges.
    b.mcu.write_memory(b.symbols["next_request"], struct.pack("<I", 257))
    count = b.mcu.flash_operations
    deliver(b, [previous])
    assert b.mcu.flash_operations == count
    assert client(b).get_info().update_active
