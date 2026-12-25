"""The arithmetic of a tag's key: AES-128, CMAC, a hash and X25519, in plain Python.

The tag's copy is ShelfKit-Firmware/common/shelfkey; tests/tagkey_test.py checks that both give
the published results. How they are used is in tagkeys.py and Documentation/wireless-security.md.
Standard library only: a command needs a handful of AES blocks and a binding two X25519 runs,
so speed does not matter, except for the MAC of a whole picture or firmware image (about 40 KB:
well under a second).
"""

from __future__ import annotations

import hmac

D_SEAL, D_IMAGE, D_FW, D_INFO = 1, 2, 3, 4
H_COMMIT, H_KEY, H_CODE = 0x11, 0x12, 0x13


def _tables():
    exp, log, x = [0] * 512, [0] * 256, 1
    for i in range(255):
        exp[i] = exp[i + 255] = x
        log[x] = i
        x ^= (x << 1) ^ (0x11B if x & 0x80 else 0)
    box = [0x63] * 256
    for v in range(1, 256):
        q = exp[255 - log[v]]
        box[v] = q ^ 0x63 ^ (((q << 1) | (q >> 7)) & 255) ^ (((q << 2) | (q >> 6)) & 255) \
            ^ (((q << 3) | (q >> 5)) & 255) ^ (((q << 4) | (q >> 4)) & 255)
    t0 = []
    for v in range(256):
        s = box[v]
        d = ((s << 1) ^ (0x11B if s & 0x80 else 0)) & 0xFF
        t0.append((d << 24) | (s << 16) | (s << 8) | (d ^ s))
    ror = lambda w, n: ((w >> n) | (w << (32 - n))) & 0xFFFFFFFF
    return box, t0, [ror(w, 8) for w in t0], [ror(w, 16) for w in t0], [ror(w, 24) for w in t0]


_BOX, _T0, _T1, _T2, _T3 = _tables()


class AES128:
    """Encryption of single blocks."""

    def __init__(self, key: bytes):
        if len(key) != 16:
            raise ValueError("an AES-128 key is 16 bytes")
        w = [int.from_bytes(key[i:i + 4], "big") for i in range(0, 16, 4)]
        rcon = 1
        for i in range(4, 44):
            t = w[i - 1]
            if i % 4 == 0:
                t = (_BOX[(t >> 16) & 255] << 24) | (_BOX[(t >> 8) & 255] << 16) \
                    | (_BOX[t & 255] << 8) | _BOX[t >> 24]
                t ^= rcon << 24
                rcon = ((rcon << 1) ^ (0x11B if rcon & 0x80 else 0)) & 0xFF
            w.append(w[i - 4] ^ t)
        self._w = w

    def encrypt(self, block: bytes) -> bytes:
        w = self._w
        a, b, c, d = (int.from_bytes(block[i:i + 4], "big") ^ w[i // 4] for i in range(0, 16, 4))
        for r in range(4, 40, 4):
            a, b, c, d = (
                _T0[a >> 24] ^ _T1[(b >> 16) & 255] ^ _T2[(c >> 8) & 255] ^ _T3[d & 255] ^ w[r],
                _T0[b >> 24] ^ _T1[(c >> 16) & 255] ^ _T2[(d >> 8) & 255] ^ _T3[a & 255] ^ w[r + 1],
                _T0[c >> 24] ^ _T1[(d >> 16) & 255] ^ _T2[(a >> 8) & 255] ^ _T3[b & 255] ^ w[r + 2],
                _T0[d >> 24] ^ _T1[(a >> 16) & 255] ^ _T2[(b >> 8) & 255] ^ _T3[c & 255] ^ w[r + 3])
        out = b""
        for i, (p, q, r, s) in enumerate(((a, b, c, d), (b, c, d, a), (c, d, a, b), (d, a, b, c))):
            v = (_BOX[p >> 24] << 24) | (_BOX[(q >> 16) & 255] << 16) \
                | (_BOX[(r >> 8) & 255] << 8) | _BOX[s & 255]
            out += (v ^ w[40 + i]).to_bytes(4, "big")
        return out


def _xor(a: bytes, b: bytes) -> bytes:
    return bytes(x ^ y for x, y in zip(a, b))


def _double(block: bytes) -> bytes:
    v = int.from_bytes(block, "big") << 1
    if v >> 128:
        v = (v & ((1 << 128) - 1)) ^ 0x87
    return v.to_bytes(16, "big")


def cmac(key: bytes, data: bytes) -> bytes:
    """AES-CMAC, RFC 4493."""
    aes = AES128(key)
    sub = _double(aes.encrypt(bytes(16)))
    cut = max(0, (len(data) - 1) // 16 * 16)
    last = data[cut:]
    if len(last) == 16:
        last = _xor(last, sub)
    else:
        last = _xor((last + b"\x80").ljust(16, b"\0"), _double(sub))
    x = bytes(16)
    for i in range(0, cut, 16):
        x = aes.encrypt(_xor(x, data[i:i + 16]))
    return aes.encrypt(_xor(x, last))


def tag_mac(key: bytes, domain: int, data: bytes) -> bytes:
    """The 8 bytes that travel with a message."""
    return cmac(key, bytes((domain,)) + data)[:8]


def same(a: bytes, b: bytes) -> bool:
    return hmac.compare_digest(a, b)


def digest(domain: int, data: bytes) -> bytes:
    """The hash the tag can afford: AES-128 in Matyas-Meyer-Oseas mode, 16 bytes."""
    msg = bytes((domain,)) + data
    bits = (len(msg) * 8) & 0xFFFF
    msg += b"\x80"
    msg += bytes((14 - len(msg)) % 16) + bits.to_bytes(2, "big")
    h = bytes(16)
    for i in range(0, len(msg), 16):
        block = msg[i:i + 16]
        h = _xor(AES128(h).encrypt(block), block)
    return h


_P = 2 ** 255 - 19
BASE = (9).to_bytes(32, "little")


def x25519(scalar: bytes, point: bytes = BASE) -> bytes:
    """RFC 7748."""
    k = bytearray(scalar)
    k[0] &= 248
    k[31] = (k[31] & 127) | 64
    n = int.from_bytes(k, "little")
    x1 = (int.from_bytes(point, "little") & ((1 << 255) - 1)) % _P
    x2, z2, x3, z3, last = 1, 0, x1, 1, 0
    for t in range(254, -1, -1):
        bit = (n >> t) & 1
        if bit != last:
            x2, x3, z2, z3 = x3, x2, z3, z2
        last = bit
        a, b, c, d = x2 + z2, x2 - z2, x3 + z3, x3 - z3
        da, cb, aa, bb = d * a % _P, c * b % _P, a * a % _P, b * b % _P
        e = aa - bb
        x3 = (da + cb) ** 2 % _P
        z3 = x1 * (da - cb) ** 2 % _P
        x2 = aa * bb % _P
        z2 = e * (aa + 121665 * e) % _P
    if last:
        x2, z2 = x3, z3
    return (x2 * pow(z2, _P - 2, _P) % _P).to_bytes(32, "little")
