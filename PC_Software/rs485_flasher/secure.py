"""Authenticated serial envelopes shared with bl_siv.c and the application listener."""
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESSIV

from .crypto import AesKeyError, load_key_file

ENVELOPE = 0x7E
WAKE_PREFIX = b"\xB7\x54\xA1"


def read_link(path):
    """Load an independent AES-SIV key. Omitting it selects legacy devices only."""
    if not path:
        return None
    key = load_key_file(path)
    if len(key) != 32:
        raise AesKeyError("Choose the 32-byte link.key file")
    return key


class SecureLink:
    """One cryptographic context per port. Never fall back after authentication failure."""

    def __init__(self, key):
        if len(key) != 32:
            raise AesKeyError("AES-SIV requires a 32-byte link key")
        self.cipher = AESSIV(key)

    def hello(self, sequence):
        """Query the device cursor. This read-only request never reserves a session."""
        return self.cipher.encrypt(secrets.token_bytes(16), [b"Q3" + bytes([sequence])])

    def wrap(self, sequence, command, payload, cursor):
        """Salt every request and hide its command inside the encrypted body."""
        if cursor is None or len(cursor) != 20:
            raise ValueError("Missing authenticated device cursor")
        body = secrets.token_bytes(16) + cursor + bytes([command]) + payload
        return self.cipher.encrypt(body, [b"Q3" + bytes([sequence])])

    def unwrap(self, sequence, request, response):
        """Discard damaged or unrelated responses before checking their status."""
        try:
            return self.cipher.decrypt(response, [b"R3" + bytes([sequence]) + request[:16]])
        except InvalidTag:
            return b""

    def wake_query(self):
        """Read the application boot identity without changing its state."""
        return WAKE_PREFIX + b"\xd0" + self.cipher.encrypt(secrets.token_bytes(16), [b"WQ3"])

    def wake_proof(self, query, reply):
        """Return the one-boot proof only after authenticating the board's reply."""
        if len(reply) != 36 or not reply.startswith(WAKE_PREFIX + b"\xd1"):
            return None
        try:
            identity = self.cipher.decrypt(reply[4:], [b"WR3" + query[4:20]])
        except InvalidTag:
            return None
        if not any(identity[12:]):
            return None
        return WAKE_PREFIX + b"\xd2" + self.cipher.encrypt(identity, [b"WP3"])
