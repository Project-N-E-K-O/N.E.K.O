"""The .nekocfg XOR helper keeps the original byte-for-byte output.

It replaced a per-byte Python loop that took seconds on a large upload; the
output must stay identical so existing .nekocfg files still import.
"""

import pytest

from main_routers.characters_router.cards import _xor_obfuscate

KEY = b'NEKOCHARA2024'


def _reference(data: bytes, key: bytes) -> bytes:
    return bytes(data[i] ^ key[i % len(key)] for i in range(len(data)))


@pytest.mark.parametrize("size", [0, 1, len(KEY) - 1, len(KEY), len(KEY) + 1, 4096, 100_003])
def test_xor_matches_the_previous_per_byte_output(size):
    data = bytes((i * 37 + 11) % 256 for i in range(size))
    assert _xor_obfuscate(data, KEY) == _reference(data, KEY)


def test_xor_round_trips_and_keeps_leading_zero_bytes():
    data = b'\x00\x00' + '{"档案名": "测试"}'.encode('utf-8')
    obfuscated = _xor_obfuscate(data, KEY)
    assert len(obfuscated) == len(data)
    assert _xor_obfuscate(obfuscated, KEY) == data
