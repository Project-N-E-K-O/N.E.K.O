"""A private, ordered caption stream between two endpoints paired by the user."""

from __future__ import annotations

import asyncio
import json
from secrets import token_bytes

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import WebSocket


class _Direction:
    """One key per connection and direction. Frame zero confirms the pairing."""

    def __init__(self, pairing_key: bytes, salt: bytes, direction: bytes):
        key = HKDF(
            algorithm=hashes.SHA256(), length=32, salt=salt,
            info=b"neko/visible/v1/" + direction,
        ).derive(pairing_key)
        self.cipher = AESGCM(key)
        self.index = 0

    def next_iv(self) -> bytes:
        if self.index >= 2**32:
            raise ValueError
        iv = self.index.to_bytes(12, "big")
        self.index += 1
        return iv


class PairedChannel:
    """BrowserHost owns the socket lifetime and serializes writes as before."""

    def __init__(self, socket: WebSocket, pairing_key: bytes, salt: bytes):
        self._socket = socket
        self._incoming = _Direction(pairing_key, salt, b"extension")
        self._outgoing = _Direction(pairing_key, salt, b"host")

    async def receive_text(self) -> str:
        packet = await self._socket.receive_bytes()
        # The existing JSON decoder checks 4096 characters after UTF-8 decoding.
        if not 16 <= len(packet) <= 4 * 4096 + 16:
            raise ValueError
        stream = self._incoming
        try:
            return stream.cipher.decrypt(stream.next_iv(), packet, None).decode()
        except (InvalidTag, UnicodeDecodeError):
            raise ValueError from None

    async def _send(self, cleartext: bytes) -> None:
        stream = self._outgoing
        await self._socket.send_bytes(stream.cipher.encrypt(stream.next_iv(), cleartext, None))

    async def send_json(self, body: dict) -> None:
        await self._send(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode())


async def open_paired_channel(socket: WebSocket, pairing_key: bytes) -> PairedChannel:
    """Confirm possession of the shared pairing key before any invitation data."""
    if len(pairing_key) != 32:
        raise ValueError
    async with asyncio.timeout(5):
        host = token_bytes(32)
        await socket.send_bytes(host)
        extension = await socket.receive_bytes()
        if len(extension) != 32:
            raise ValueError
        channel = PairedChannel(socket, pairing_key, host + extension)
        if await channel.receive_text() != "":
            raise ValueError
        await channel._send(b"")
        return channel
