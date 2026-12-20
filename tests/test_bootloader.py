"""End-to-end tests: the real bootloader image, running in the emulator, is
driven by the real PC software.

Every test starts with a freshly powered device (see ``conftest.py``). When a
test ends, the emulator is asked whether the firmware misused the hardware in
any way (``Stm32G030.assert_clean``), so each test also checks that, for
example, the Flash was only programmed where it was erased and the RS-485
driver was enabled whenever a byte was sent.
"""

from __future__ import annotations

import re
import struct

import pytest
from emulator.stm32g030 import PowerCut, Usart
from rs485_flasher import crypto, protocol
from rs485_flasher.firmware import FirmwareImage, ImageError, UpdatePackage
from rs485_flasher.flasher import DeviceError, IncompatibleError, NoResponseError, package_for_device
from rs485_flasher.protocol import Command, Frame, FrameParser, Status, crc32, encode_request
from support import APP_ADDRESS, APP_MAX_SIZE, RAM_END, ROOT, SETTINGS_ADDRESS, Bench, c_defines, make_app

BOOT = c_defines("boot_request.h")
CONFIG = c_defines("defines.h")
SETTINGS = c_defines("manage_memory.h")

#: Listening window after power-up and tolerance of the timing checks, in seconds.
BOOT_WAIT = CONFIG["BL_BOOT_WAIT_MS"] / 1000
TOLERANCE = 0.03


def decode_request(data: bytes) -> Frame:
    """Decodes a request frame as sent by the PC software."""
    frames = FrameParser(sof=protocol.SOF_REQUEST).feed(data)
    assert len(frames) == 1
    return frames[0]


def expected_settings(state: int, image: bytes, version: int) -> bytes:
    """The boot settings record the bootloader must have stored for ``image``."""
    body = struct.pack("<7I", SETTINGS["BOOT_SETTINGS_MAGIC"], state, len(image), crc32(image), version,
                       0xFFFFFFFF, 0xFFFFFFFF)
    return body + struct.pack("<I", crc32(body))


def assert_installed(bench: Bench, image: bytes, version: int) -> None:
    """Checks the Flash after a successful update."""
    area = bench.app_area()
    assert area[: len(image)] == image
    assert area[len(image):] == b"\xFF" * (APP_MAX_SIZE - len(image)), "the rest of the area must be erased"
    assert bench.settings() == expected_settings(SETTINGS["BOOT_APP_STATE_VALID"], image, version)


# --------------------------------------------------------------------------- #
# The two sides agree on the protocol
# --------------------------------------------------------------------------- #


def test_protocol_constants_match_the_firmware_headers():
    link = c_defines("usart_functions.h")
    update = c_defines("software_update.h")
    statuses = {
        name: int(value, 0)
        for name, value in re.findall(r"(BL_STATUS_\w+)\s*=\s*(0x[0-9A-Fa-f]+)",
                                      (ROOT / "Core/Inc/software_update.h").read_text(encoding="utf-8"))
    }

    assert bytes((link["BL_FRAME_SOF0_REQUEST"], link["BL_FRAME_SOF1_REQUEST"])) == protocol.SOF_REQUEST
    assert bytes((link["BL_FRAME_SOF0_RESPONSE"], link["BL_FRAME_SOF1_RESPONSE"])) == protocol.SOF_RESPONSE
    assert link["BL_FRAME_HEADER_SIZE"] == protocol.HEADER_SIZE
    assert link["BL_FRAME_CRC_SIZE"] == protocol.CRC_SIZE
    assert {name: link[f"BL_CMD_{name}"] for name in Command.__members__} == {c.name: c.value for c in Command}
    assert {name: statuses[f"BL_STATUS_{name}"] for name in Status.__members__} == {s.name: s.value for s in Status}
    assert len(statuses) == len(Status)

    assert update["BL_PROTOCOL_VERSION"] == protocol.PROTOCOL_VERSION
    assert update["BL_IMAGE_MAGIC"] == protocol.IMAGE_MAGIC
    assert update["BL_IMAGE_HEADER_SIZE"] == protocol.IMAGE_HEADER_SIZE
    assert update["BL_IMAGE_NONCE_SIZE"] == protocol.IMAGE_NONCE_SIZE
    assert update["BL_IMAGE_TAG_SIZE"] == protocol.IMAGE_TAG_SIZE
    assert update["BL_RECORD_INDEX_SIZE"] == protocol.RECORD_INDEX_SIZE
    assert update["BL_INFO_SIZE"] == protocol.INFO_SIZE
    assert update["BL_INFO_FLAG_ENCRYPTED"] == protocol.FLAG_ENCRYPTED
    assert update["BL_INFO_FLAG_APP_VALID"] == protocol.FLAG_APP_VALID
    assert update["BL_INFO_FLAG_UPDATE_ACTIVE"] == protocol.FLAG_UPDATE_ACTIVE
    assert protocol.IMAGE_NONCE_SIZE + 2 == crypto.CCM_NONCE_SIZE == c_defines("aes_ccm.h")["AES_CCM_NONCE_SIZE"]

    assert CONFIG["BL_APP_ADDRESS"] == APP_ADDRESS
    assert CONFIG["BL_SETTINGS_ADDRESS"] == SETTINGS_ADDRESS
    assert CONFIG["BL_APP_END_ADDRESS"] - CONFIG["BL_APP_ADDRESS"] == APP_MAX_SIZE
    assert CONFIG["BL_RAM_END"] == RAM_END


def test_device_information(bench):
    info = bench.client.get_info()

    assert info.protocol_version == protocol.PROTOCOL_VERSION
    assert info.bootloader_version == (CONFIG["BL_VERSION_MAJOR"], CONFIG["BL_VERSION_MINOR"])
    assert info.encrypted and info.aes_key_bits == 128
    assert info.max_chunk == CONFIG["BL_DATA_CHUNK_MAX"]
    assert (info.app_address, info.app_max_size) == (APP_ADDRESS, APP_MAX_SIZE)
    assert info.uid == bench.mcu.UID
    assert not info.app_valid and not info.update_active
    assert (info.app_size, info.app_crc32, info.app_version) == (0, 0, 0)
    assert bench.retries == 0


def test_uart_is_configured_for_57600_baud_8e1(bench):
    uart = bench.mcu.usart1
    control = uart.peek32(Usart.CR1)

    assert abs(uart.baudrate() - 57600) / 57600 < 0.01
    assert control & (1 << 10), "parity must be enabled"
    assert not control & (1 << 9), "parity must be even"
    assert control & (1 << 12), "9-bit words: 8 data bits + parity"
    assert (uart.peek32(Usart.CR2) >> 12) & 3 == 0, "1 stop bit"
    assert control & Usart.CR1_RXNEIE, "the receive interrupt must be enabled"
    assert not bench.mcu.rs485_driver_enabled, "the transceiver must listen while idle"


# --------------------------------------------------------------------------- #
# Updating
# --------------------------------------------------------------------------- #


def test_update_and_start_of_a_real_application(bench, sample_app):
    mcu = bench.mcu
    result = bench.install(sample_app, version=0x010203, run=True)

    assert result.app_valid
    assert (result.app_size, result.app_crc32, result.app_version) == (len(sample_app), crc32(sample_app), 0x010203)
    assert_installed(bench, sample_app, 0x010203)
    assert bench.retries == 0
    assert mcu.rx_overruns == 0 and mcu.rx_dropped_while_transmitting == 0

    # RUN_APP: the bootloader resets and hands over a machine in reset state
    assert bench.wait_for_application(0.1)
    entry = mcu.app_entry
    stack_pointer, reset_handler = struct.unpack_from("<II", sample_app)
    assert entry.pc == reset_handler & ~1
    assert entry.stack_pointer == stack_pointer
    assert entry.vector_table == APP_ADDRESS
    assert not entry.interrupts_masked
    assert entry.hardware_differences == []
    assert [event[1] for event in mcu.events if event[0] == "reset"] == ["power", "software"]

    # The application runs: its SysTick handler (reached through its own vector
    # table) counts milliseconds in the first word of its RAM
    mcu.run(0.05)
    (ticks_before,) = struct.unpack("<I", mcu.read_memory(0x20000000, 4))
    mcu.run(0.2)
    (ticks_after,) = struct.unpack("<I", mcu.read_memory(0x20000000, 4))
    assert 190 <= ticks_after - ticks_before <= 210


@pytest.mark.parametrize("size", [12, 16, 1023, 1024, 1025, 2048, 4097, APP_MAX_SIZE - 1, APP_MAX_SIZE])
def test_update_with_images_of_any_size(bench, size):
    image = make_app(size, seed=size)
    result = bench.install(image, version=7)

    assert result.app_valid and result.app_size == size
    assert_installed(bench, image, 7)
    assert bench.retries == 0


def test_update_replaces_a_longer_application_completely(bench):
    bench.install(make_app(9000, seed=1), version=1)
    small = make_app(1500, seed=2)
    bench.install(small, version=2)
    assert_installed(bench, small, 2)


def test_update_works_through_an_adapter_that_echoes(bench):
    """Many USB/RS-485 adapters receive their own transmission."""
    bench.transport.echo = True
    image = make_app(3000, seed=5)
    bench.install(image)
    assert_installed(bench, image, 0x010000)
    assert bench.retries == 0


def test_stack_and_watchdog_during_a_full_size_update(firmware):
    bench = Bench(firmware)
    bench.power_up(settle=0)
    mcu = bench.mcu
    ram_before = mcu.read_memory(mcu.RAM_BASE, mcu.RAM_SIZE)
    mcu.run(0.005)

    bench.install(make_app(APP_MAX_SIZE, seed=9))
    ram_after = mcu.read_memory(mcu.RAM_BASE, mcu.RAM_SIZE)

    # Stack: everything between the end of the variables and the lowest
    # address that was ever written is still free
    stack_top, variables_end = bench.symbols["_estack"], bench.symbols["_ebss"]
    lowest = next(address for address in range(variables_end, stack_top)
                  if ram_before[address - mcu.RAM_BASE] != ram_after[address - mcu.RAM_BASE])
    stack_used = stack_top - lowest
    reserved = bench.symbols["_Min_Stack_Size"]
    print(f"stack used: {stack_used} of {reserved} bytes reserved")
    assert stack_used <= reserved

    # The boot request mailbox behind the stack was not touched by the bootloader
    mailbox = BOOT["BOOT_REQUEST_ADDRESS"] - mcu.RAM_BASE
    assert stack_top == BOOT["BOOT_REQUEST_ADDRESS"] - 4
    assert ram_after[mailbox - 4:mailbox] == ram_before[mailbox - 4:mailbox], "the reserved word must stay untouched"
    assert ram_after[mailbox:] == bytes(4), "the mailbox is cleared when it is read"

    # The watchdog (if the hardware watchdog option is used) is reloaded often enough
    assert mcu.watchdog_max_gap < 0.25
    mcu.assert_clean()


# --------------------------------------------------------------------------- #
# Encryption and authentication
# --------------------------------------------------------------------------- #


def test_firmware_encrypted_with_a_wrong_key_changes_nothing(bench):
    installed = make_app(2000, seed=1)
    bench.install(installed, version=1)
    flash_before = bench.mcu.read_memory(bench.mcu.FLASH_BASE, bench.mcu.FLASH_SIZE)
    operations = bench.mcu.flash_operations

    wrong_key = bytes(reversed(bench.firmware.key))
    package = package_for_device(bench.client.get_info(), FirmwareImage(make_app(2000, seed=2)), key=wrong_key)
    with pytest.raises(DeviceError) as error:
        bench.client.flash(package)

    assert error.value.status == Status.AUTH_FAILED
    assert bench.mcu.flash_operations == operations, "nothing may be erased or programmed"
    assert bench.mcu.read_memory(bench.mcu.FLASH_BASE, bench.mcu.FLASH_SIZE) == flash_before
    info = bench.client.get_info()
    assert info.app_valid and not info.update_active


def test_a_modified_record_is_not_programmed(bench):
    image = make_app(3000, seed=3)
    package = bench.package(image)

    def damage_second_record(data: bytes) -> bytes:
        frame = decode_request(data)
        if frame.command == Command.DATA and frame.payload[:2] == b"\x02\x00":
            payload = bytearray(frame.payload)
            payload[100] ^= 0x01  # one bit of the ciphertext; the frame CRC is made valid again
            return encode_request(frame.command, frame.sequence, bytes(payload))
        return data

    bench.transport.request_filter = damage_second_record
    with pytest.raises(DeviceError) as error:
        bench.client.flash(package)
    assert error.value.status == Status.AUTH_FAILED

    # Record 1 is in the Flash, the area of record 2 is untouched
    area = bench.app_area()
    assert area[:1024] == image[:1024]
    assert area[1024:] == b"\xFF" * (APP_MAX_SIZE - 1024)
    info = bench.client.get_info()
    assert info.update_active and not info.app_valid

    # The session survived: the intact record is accepted and the update can be completed
    bench.transport.request_filter = None
    assert bench.client.send_record(2, package.records[1]) == 3
    assert bench.client.send_record(3, package.records[2]) == 4
    assert bench.client.finish() == crc32(image)
    assert_installed(bench, image, 0x010000)


def test_records_cannot_be_reordered_or_taken_from_another_image(bench):
    image = make_app(3000, seed=4)
    package = bench.package(image)
    other = bench.package(image)  # same content, sealed again with another nonce

    bench.client.start(package)
    # A valid record of this image at the wrong position
    with pytest.raises(DeviceError) as error:
        bench.client.transact(Command.DATA, struct.pack("<H", 1) + package.records[1], timeout=2)
    assert error.value.status == Status.AUTH_FAILED
    # The right record of another sealing of the same image
    with pytest.raises(DeviceError) as error:
        bench.client.send_record(1, other.records[0])
    assert error.value.status == Status.AUTH_FAILED

    assert bench.app_area() == b"\xFF" * APP_MAX_SIZE


def test_oversized_image_is_rejected_before_anything_is_erased(bench):
    installed = make_app(1000, seed=1)
    bench.install(installed)
    operations = bench.mcu.flash_operations

    nonce = bytes(range(11))
    for size in (0, APP_MAX_SIZE + 1, 0xFFFFFFFF):
        header = struct.pack("<IIII", protocol.IMAGE_MAGIC, size, 0, 0)
        sealed = crypto.seal(bench.firmware.key, crypto.record_nonce(nonce, 0), header)
        with pytest.raises(DeviceError) as error:
            bench.client.transact(Command.START, nonce + sealed, timeout=2)
        assert error.value.status == Status.BAD_IMAGE

    # A header with a wrong magic number, although correctly sealed
    header = struct.pack("<IIII", protocol.IMAGE_MAGIC ^ 1, 1000, 0, 0)
    with pytest.raises(DeviceError) as error:
        bench.client.transact(Command.START, nonce + crypto.seal(bench.firmware.key, crypto.record_nonce(nonce, 0), header),
                              timeout=2)
    assert error.value.status == Status.BAD_IMAGE

    assert bench.mcu.flash_operations == operations
    assert bench.client.get_info().app_valid


def test_image_linked_for_the_wrong_address_never_becomes_valid(bench):
    image = bytearray(make_app(2000, seed=6))
    struct.pack_into("<I", image, 4, 0x08000101)  # reset handler inside the bootloader
    image = bytes(image)

    # The PC software refuses it ...
    with pytest.raises(ImageError):
        bench.package(image)

    # ... and so does the bootloader if it is sent anyway
    package = UpdatePackage.build(image, key=bench.firmware.key)
    with pytest.raises(DeviceError) as error:
        bench.client.flash(package)
    assert error.value.command == Command.END and error.value.status == Status.BAD_IMAGE
    assert not bench.client.get_info().app_valid

    bench.power_up()
    assert not bench.wait_for_application(BOOT_WAIT + 0.3)


# --------------------------------------------------------------------------- #
# Robustness of the link
# --------------------------------------------------------------------------- #


def test_damaged_request_is_ignored_and_repeated(bench):
    image = make_app(2500, seed=7)
    state = {"damaged": False}

    def damage_one_data_frame(data: bytes) -> bytes:
        if not state["damaged"] and decode_request(data).command == Command.DATA:
            state["damaged"] = True
            return data[:200] + bytes([data[200] ^ 0x80]) + data[201:]
        return data

    bench.transport.request_filter = damage_one_data_frame
    bench.install(image)

    assert state["damaged"] and bench.retries == 1
    assert_installed(bench, image, 0x010000)


@pytest.mark.parametrize("command, index", [(Command.DATA, 2), (Command.END, None)])
def test_lost_response_is_recovered_by_repeating_the_request(bench, command, index):
    image = make_app(2500, seed=8)
    state = {"dropping": False, "dropped": 0}

    def watch_requests(data: bytes) -> bytes:
        frame = decode_request(data)
        is_target = frame.command == command and (index is None or frame.payload[:2] == struct.pack("<H", index))
        state["dropping"] = is_target and state["dropped"] == 0
        return data

    def drop_response(data: bytes) -> bytes:
        if state["dropping"]:
            state["dropped"] += len(data)
            return b""
        return data

    bench.transport.request_filter = watch_requests
    bench.transport.response_filter = drop_response
    operations_before = bench.mcu.flash_operations
    bench.install(image)

    assert state["dropped"] > 0 and bench.retries == 1
    assert_installed(bench, image, 0x010000)
    # Nothing was programmed twice: 1 settings erase + 4 double words, twice,
    # 8 page erases and one double word per 8 bytes of the image
    assert bench.mcu.flash_operations - operations_before == 2 * 5 + 8 + (len(image) + 7) // 8


def test_noise_and_partial_frames_do_not_block_the_receiver(bench):
    mcu = bench.mcu

    # Random noise, then silence longer than the frame timeout
    mcu.uart_send(bytes(range(256)) * 2)
    mcu.run(0.4)
    assert bench.client.get_info().protocol_version == protocol.PROTOCOL_VERSION
    assert bench.retries == 0

    # The beginning of a frame that never ends, directly followed by a request:
    # the request is swallowed, the timeout resynchronises, the repetition works
    mcu.run(0.01)  # the bootloader releases the bus a moment after its response
    mcu.uart_send(encode_request(Command.DATA, 1, bytes(600))[:300])
    mcu.run(0.06)
    bench.client.get_info()
    assert bench.retries == 1
    assert mcu.rx_dropped_while_transmitting == 0
    assert bench.app_area() == b"\xFF" * APP_MAX_SIZE


def test_frame_with_an_impossible_length_is_skipped(bench):
    oversized = protocol.SOF_REQUEST + struct.pack("<BBH", Command.DATA, 1, CONFIG["BL_DATA_CHUNK_MAX"] + 11)
    bench.mcu.uart_send(oversized)
    # No timeout is needed: the receiver hunts for the next start of frame at once
    bench.client.get_info()
    assert bench.retries == 0


def test_byte_with_a_parity_error_invalidates_its_frame(bench):
    frame = encode_request(Command.GET_INFO, 1)
    bench.mcu.uart_send(frame[:4])
    bench.mcu.uart_send(frame[4:5], errors=Usart.PE)
    bench.mcu.uart_send(frame[5:])
    bench.mcu.run(0.3)
    assert bench.mcu.uart_receive() == b"", "a frame with a damaged byte must not be answered"

    bench.client.get_info()
    assert bench.retries == 0


def test_commands_in_the_wrong_state_or_with_wrong_sizes(bench):
    client = bench.client
    image = make_app(2100, seed=11)
    package = bench.package(image)

    def status_of(command, payload=b""):
        with pytest.raises(DeviceError) as error:
            client.transact(command, payload, timeout=2)
        return error.value.status, error.value.data

    assert status_of(0x7F)[0] == Status.BAD_COMMAND
    assert status_of(Command.GET_INFO, b"\x00")[0] == Status.BAD_LENGTH
    assert status_of(Command.START, package.start_payload[:-1])[0] == Status.BAD_LENGTH
    assert status_of(Command.END, b"\x00")[0] == Status.BAD_LENGTH
    assert status_of(Command.RUN_APP, b"\x00")[0] == Status.BAD_LENGTH

    # No session yet
    assert status_of(Command.DATA, struct.pack("<H", 1) + package.records[0])[0] == Status.BAD_STATE
    assert status_of(Command.END)[0] == Status.BAD_STATE
    assert status_of(Command.RUN_APP)[0] == Status.NO_APPLICATION

    client.start(package)
    # Wrong order: the response tells which record is expected
    assert status_of(Command.DATA, struct.pack("<H", 2) + package.records[1]) == (Status.BAD_SEQUENCE, b"\x01\x00")
    assert status_of(Command.DATA, struct.pack("<H", 0) + package.records[0])[0] == Status.BAD_SEQUENCE
    assert status_of(Command.DATA, struct.pack("<H", 1))[0] == Status.BAD_LENGTH
    # A record that is not a whole number of double words although it is not the last one
    assert status_of(Command.DATA, struct.pack("<H", 1) + package.records[0][:-1])[0] == Status.BAD_LENGTH

    assert client.send_record(1, package.records[0]) == 2
    # END before the image is complete: refused, the session stays open
    assert status_of(Command.END)[0] == Status.BAD_STATE
    assert client.send_record(2, package.records[1]) == 3
    assert client.send_record(3, package.records[2]) == 4
    # More data than the header announced
    assert status_of(Command.DATA, struct.pack("<H", 4) + package.records[0])[0] == Status.BAD_LENGTH

    assert client.finish() == crc32(image)
    assert client.finish() == crc32(image), "a repeated END must be confirmed again"
    assert_installed(bench, image, 0x010000)


def test_a_new_start_replaces_the_running_session(bench):
    first, second = make_app(3000, seed=12), make_app(1800, seed=13)
    first_package = bench.package(first)
    bench.client.start(first_package)
    bench.client.send_record(1, first_package.records[0])

    bench.install(second, version=5)
    assert_installed(bench, second, 5)

    # The records of the abandoned image are no longer accepted
    with pytest.raises(DeviceError) as error:
        bench.client.send_record(2, first_package.records[1])
    assert error.value.status == Status.BAD_STATE


# --------------------------------------------------------------------------- #
# Power failures
# --------------------------------------------------------------------------- #


def test_interrupted_update_is_not_started_and_can_be_repeated(bench, sample_app):
    bench.install(make_app(5000, seed=1))
    package = bench.package(sample_app, version=2)
    bench.client.start(package)
    bench.client.send_record(1, package.records[0])

    bench.power_up()  # the power fails and returns
    assert not bench.wait_for_application(BOOT_WAIT + 0.5), "a half programmed image must not be started"
    info = bench.client.get_info()
    assert not info.app_valid and not info.update_active

    bench.install(sample_app, version=2)
    assert_installed(bench, sample_app, 2)


def test_power_failure_at_any_moment_of_an_update(firmware):
    """Cuts the power at many points of an update and checks what the device does next.

    Whatever the moment, after the power returns the device either starts an
    intact application (the old or the new one) or stays in the bootloader,
    from where the update can be repeated.
    """
    old_app, new_app = make_app(700, seed=21), make_app(900, seed=22)
    bench = Bench(firmware)
    mcu = bench.mcu
    bench.power_up()
    bench.install(old_app, version=1)
    snapshot = mcu.read_memory(mcu.FLASH_BASE, mcu.FLASH_SIZE)

    # Number of Flash operations of a complete update
    package = bench.package(new_app, version=2)
    mcu.flash_operations = 0
    bench.client.flash(package)
    total = mcu.flash_operations
    assert total == 2 * 5 + 8 + (len(new_app) + 7) // 8

    # All operations at the beginning and at the end (settings record, page
    # erases, first and last data) and a few in the middle
    points = sorted(set(range(1, 18)) | set(range(18, total - 6, 17)) | set(range(total - 6, total + 1)))
    outcomes = {"old": 0, "new": 0, "bootloader": 0}
    for point in points:
        mcu.load_flash(mcu.FLASH_BASE, snapshot)
        bench.power_up()
        bench.client.get_info()  # keeps the bootloader from starting the old application
        mcu.flash_operations = 0
        mcu.power_cut_at_operation = point
        with pytest.raises(PowerCut):
            bench.client.flash(package)
        mcu.power_cut_at_operation = None

        bench.power_up()
        if bench.wait_for_application(BOOT_WAIT + 0.3):
            area = bench.app_area()
            if area == old_app + b"\xFF" * (APP_MAX_SIZE - len(old_app)):
                outcomes["old"] += 1
            elif area == new_app + b"\xFF" * (APP_MAX_SIZE - len(new_app)):
                outcomes["new"] += 1
            else:
                pytest.fail(f"power cut at operation {point}: a damaged application was started")
        else:
            outcomes["bootloader"] += 1
            assert not bench.client.get_info().app_valid, f"power cut at operation {point}"

    print(f"power cut outcomes at {len(points)} points: {outcomes}")
    assert outcomes["old"] >= 1, "before anything is erased the old application must survive"
    assert outcomes["new"] >= 1, "once the image is verified the new application must start"
    assert outcomes["bootloader"] >= 10

    # After the last cut the update is simply repeated
    mcu.load_flash(mcu.FLASH_BASE, snapshot)
    bench.power_up()
    mcu.flash_operations = 0
    mcu.power_cut_at_operation = 20
    with pytest.raises(PowerCut):
        bench.client.flash(package)
    mcu.power_cut_at_operation = None
    bench.power_up()
    bench.client.flash(package)
    assert_installed(bench, new_app, 2)
    mcu.assert_clean()


# --------------------------------------------------------------------------- #
# Boot decisions
# --------------------------------------------------------------------------- #


def test_valid_application_starts_after_the_listening_window(bench, sample_app):
    bench.install(sample_app)
    bench.power_up(settle=0)
    start = bench.mcu.time

    assert bench.wait_for_application(BOOT_WAIT + 0.2)
    entry = bench.mcu.app_entry
    assert BOOT_WAIT <= entry.time - start <= BOOT_WAIT + TOLERANCE
    assert entry.hardware_differences == []
    assert entry.vector_table == APP_ADDRESS and not entry.interrupts_masked
    assert bench.mcu.read_memory(BOOT["BOOT_REQUEST_ADDRESS"], 4) == bytes(4), "the mailbox must be cleared"


def test_request_in_the_listening_window_keeps_the_bootloader(bench, sample_app):
    bench.install(sample_app)
    bench.power_up(settle=0)

    info = bench.client.wait_for_device(BOOT_WAIT)
    assert info.app_valid
    assert not bench.wait_for_application(3.0), "after a valid frame the bootloader stays for minutes"
    bench.client.get_info()


def test_application_can_request_the_bootloader(bench, sample_app):
    bench.install(sample_app, run=True)
    assert bench.wait_for_application(0.1)
    bench.mcu.run(0.05)

    # What bootloader_enter() of boot_request.h does in the application
    bench.mcu.write_memory(BOOT["BOOT_REQUEST_ADDRESS"], struct.pack("<I", BOOT["BOOT_REQUEST_ENTER_BOOTLOADER"]))
    bench.mcu.reset("software")

    assert not bench.wait_for_application(BOOT_WAIT + 2.0), "the bootloader must wait for the update"
    assert bench.mcu.read_memory(BOOT["BOOT_REQUEST_ADDRESS"], 4) == bytes(4)
    info = bench.client.get_info()
    assert info.app_valid

    update = make_app(1200, seed=31)
    bench.install(update, version=3, run=True)
    assert bench.wait_for_application(0.1)
    assert_installed(bench, update, 3)


def test_random_ram_content_is_not_taken_for_a_request(bench, sample_app):
    """After a power-up the mailbox holds a random value."""
    bench.install(sample_app)
    for value in (0xFFFFFFFF, 0x12345678, BOOT["BOOT_REQUEST_ENTER_BOOTLOADER"] ^ 1,
                  BOOT["BOOT_REQUEST_START_APPLICATION"] ^ 0x80000000):
        bench.mcu.reset("power")
        bench.mcu.write_memory(BOOT["BOOT_REQUEST_ADDRESS"], struct.pack("<I", value))
        start = bench.mcu.time
        assert bench.wait_for_application(BOOT_WAIT + 0.2)
        assert bench.mcu.app_entry.time - start >= BOOT_WAIT, "the listening window must not be skipped"


def test_application_programmed_with_a_debugger_is_started(bench, sample_app):
    """Blank settings page: no CRC is known, the vector table decides (BL_ALLOW_UNVERIFIED_APP)."""
    bench.mcu.load_flash(APP_ADDRESS, sample_app)
    bench.power_up(settle=0)

    assert bench.wait_for_application(BOOT_WAIT + 0.2)
    assert bench.mcu.app_entry.hardware_differences == []


def test_damaged_application_is_not_started(bench, sample_app):
    bench.install(sample_app)
    damaged = bytearray(sample_app)
    damaged[len(damaged) // 2] ^= 0x04
    bench.mcu.load_flash(APP_ADDRESS, bytes(damaged))

    bench.power_up()
    assert not bench.wait_for_application(BOOT_WAIT + 0.5)
    assert not bench.client.get_info().app_valid


@pytest.mark.parametrize("content", [
    bytes([0x20, 0x0D, 0x24]) + bytes(13),  # record of the previous bootloader generation
    b"\x00" * 32,
    b"BSET" + bytes(28),  # right magic, wrong CRC
])
def test_unknown_settings_record_keeps_the_bootloader(bench, sample_app, content):
    bench.mcu.load_flash(APP_ADDRESS, sample_app)
    bench.mcu.load_flash(SETTINGS_ADDRESS, content)
    bench.power_up()

    assert not bench.wait_for_application(BOOT_WAIT + 0.5)
    assert not bench.client.get_info().app_valid

    bench.install(sample_app)  # an update repairs the record
    assert_installed(bench, sample_app, 0x010000)


def test_blank_device_waits_forever(bench):
    events_before = len([event for event in bench.mcu.events if event[0] == "reset"])
    assert not bench.wait_for_application(4.0)
    assert len([event for event in bench.mcu.events if event[0] == "reset"]) == events_before
    assert bench.client.get_info().app_valid is False


def test_led_shows_the_state(bench):
    mcu = bench.mcu
    mcu.run(2.3)
    led = [(level, time) for kind, level, time in mcu.events if kind == "led"]
    # Waiting: one flash of 100 ms per second
    assert [level for level, _ in led[:5]] == [True, False, True, False, True]
    assert led[1][1] - led[0][1] == pytest.approx(0.1, abs=0.005)
    assert led[2][1] - led[1][1] == pytest.approx(0.9, abs=0.005)
    assert led[4][1] - led[2][1] == pytest.approx(1.0, abs=0.005)

    # Updating: fast blinking
    count_before = len(led)
    start = mcu.time
    bench.install(make_app(6000, seed=41))
    toggles = len([event for event in mcu.events if event[0] == "led"]) - count_before
    assert toggles >= (mcu.time - start) / 0.25


# --------------------------------------------------------------------------- #
# Other configurations of the firmware
# --------------------------------------------------------------------------- #


def test_stay_timeout_returns_to_the_application(make_bench, sample_app):
    bench = make_bench("fast")  # BL_STAY_TIMEOUT_MS = 3000
    bench.install(sample_app)
    bench.power_up()

    bench.client.get_info()
    last_frame = bench.mcu.time
    assert bench.wait_for_application(4.0)
    assert bench.mcu.app_entry.time - last_frame == pytest.approx(3.0, abs=0.05)
    assert bench.mcu.app_entry.hardware_differences == []


def test_stay_timeout_does_not_abandon_a_running_update(make_bench, sample_app):
    bench = make_bench("fast")
    bench.install(sample_app)
    package = bench.package(make_app(2000, seed=51))
    bench.client.start(package)

    assert not bench.wait_for_application(4.5), "there is no valid application to return to"
    info = bench.client.get_info()
    assert info.update_active and not info.app_valid


def test_bootloader_without_encryption(make_bench, sample_app):
    bench = make_bench("plain")
    info = bench.client.get_info()
    assert not info.encrypted and info.aes_key_bits == 0

    bench.install(sample_app, version=4, run=True)
    assert_installed(bench, sample_app, 4)
    assert bench.wait_for_application(0.1)
    assert bench.mcu.app_entry.hardware_differences == []

    # An encrypted package is refused by the PC software and by the bootloader
    encrypted = UpdatePackage.build(sample_app, key=bytes(16))
    with pytest.raises(IncompatibleError):
        bench.client.flash(encrypted, info=info)
    bench.power_up()
    with pytest.raises(DeviceError) as error:
        bench.client.start(encrypted)
    assert error.value.status == Status.BAD_LENGTH
    with pytest.raises(IncompatibleError):
        package_for_device(info, FirmwareImage(sample_app), key=bytes(16))


def test_bootloader_with_aes256_key_generated_by_the_pc_software(make_bench, sample_app):
    bench = make_bench("aes256")
    info = bench.client.get_info()
    assert info.encrypted and info.aes_key_bits == 256

    with pytest.raises(IncompatibleError):
        package_for_device(info, FirmwareImage(sample_app), key=bytes(range(16)))
    with pytest.raises(IncompatibleError):
        package_for_device(info, FirmwareImage(sample_app), key=None)

    bench.install(sample_app, version=6)
    assert_installed(bench, sample_app, 6)


def test_without_listening_window_the_application_starts_at_once(make_bench, sample_app):
    bench = make_bench("nowait_strict")  # BL_BOOT_WAIT_MS = 0
    bench.install(sample_app)
    resets = bench.mcu.reset_count
    bench.power_up(settle=0)
    start = bench.mcu.time

    assert bench.wait_for_application(0.1)
    entry = bench.mcu.app_entry
    assert entry.time - start < 0.05
    assert bench.mcu.reset_count == resets + 1, "no second reset is needed"
    assert entry.hardware_differences == []
    assert entry.vector_table == APP_ADDRESS


def test_strict_configuration_ignores_an_unverified_application(make_bench, sample_app):
    bench = make_bench("nowait_strict", power_up=False)  # BL_ALLOW_UNVERIFIED_APP = 0
    bench.mcu.load_flash(APP_ADDRESS, sample_app)
    bench.power_up()

    assert not bench.wait_for_application(1.0)
    assert not bench.client.get_info().app_valid
    with pytest.raises(DeviceError) as error:
        bench.client.transact(Command.RUN_APP, timeout=1)
    assert error.value.status == Status.NO_APPLICATION


def test_wait_for_device_gives_up(bench):
    bench.transport.request_filter = lambda data: b""  # the device hears nothing
    with pytest.raises(NoResponseError):
        bench.client.wait_for_device(0.5)
