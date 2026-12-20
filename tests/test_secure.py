"""Cross-check compiled C against Python cryptography on the simulated UART."""
import pytest
from rs485_flasher.flasher import BootloaderClient, NoResponseError
from rs485_flasher.protocol import FrameParser, SOF_REQUEST, encode_request
from support import make_app

KEY = bytes(range(32))


def test_secure_update(make_bench):
    b = make_bench("secure")
    b.client = BootloaderClient(b.transport, link_key=KEY)
    image = make_app(2057)
    info = b.install(image)
    assert info.app_valid and b.app_area(len(image)) == image
    assert b.mcu.UID not in b.transport.received
    for data in b.transport.sent:
        assert data[2] == 0x7e and image[:32] not in data
    assert b.client.run_application()
    assert b.wait_for_application(0.5)


def test_secure_reject(make_bench):
    b = make_bench("secure")
    for key in (None, bytes(32)):
        with pytest.raises(NoResponseError):
            BootloaderClient(b.transport, link_key=key).get_info(timeout=0.1, attempts=1)
    b.client = BootloaderClient(b.transport, link_key=KEY)
    package = b.package(make_app(256))
    def damage(data):
        frame, = FrameParser(sof=SOF_REQUEST).feed(data)
        body = bytearray(frame.payload)
        body[-1] ^= 1
        return encode_request(frame.command, frame.sequence, body)
    b.transport.request_filter = damage
    with pytest.raises(NoResponseError):
        b.client.transact(2, package.start_payload, timeout=0.15, attempts=1)
    assert b.settings() == b"\xff" * 32


def test_stale_reply_rejected(make_bench):
    b = make_bench("secure")
    b.client = BootloaderClient(b.transport, link_key=KEY)
    b.client.get_info()
    old = bytes(b.transport.received)
    # Reuse sequence number with fresh request salt, then deliver only the old response.
    b.client = BootloaderClient(b.transport, link_key=KEY)
    b.transport.response_filter = lambda data: old
    with pytest.raises(NoResponseError):
        b.client.get_info(timeout=0.15, attempts=1)


def test_port_requires_encryption():
    from rs485_flasher.flasher import BootloaderError
    from rs485_flasher.transport import SerialTransport
    with pytest.raises(BootloaderError, match="link.key"):
        BootloaderClient(SerialTransport.__new__(SerialTransport))


def test_connection_after_reset_with_full_image(make_bench):
    b = make_bench("secure")
    b.client = BootloaderClient(b.transport, link_key=KEY)
    b.install(make_app(16384))
    b.power_up(settle=0)
    # First query races early boot. A retry must arrive before automatic start.
    fresh = BootloaderClient(b.transport, link_key=KEY)
    assert fresh.get_info().app_size == 16384


def test_demo_installs_wakes_and_returns_to_bootloader(make_bench, sample_app):
    """Run both images on the same simulated UART, with PA0 low for service."""
    b = make_bench("secure")
    b.client = BootloaderClient(b.transport, link_key=KEY)
    b.install(sample_app, run=True)
    assert b.wait_for_application(0.5)
    b.mcu.run(0.04)
    service = BootloaderClient(b.transport, link_key=KEY)
    service.wake()
    assert service.get_info().app_valid
    assert not b.mcu.in_application
    assert b.mcu.rx_overruns == 0
