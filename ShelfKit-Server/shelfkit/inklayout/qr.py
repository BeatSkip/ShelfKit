"""QR codes (ISO/IEC 18004), only what a shelf label needs: text as bytes, versions 1 to 10, error
correction M (a scratch or a glare spot costs nothing) and L when the text is too long for M.

    matrix("https://example.com")    rows of True (dark) and False, without the quiet zone
"""

from __future__ import annotations

from functools import lru_cache

MAX_VERSION = 10
QUIET = 2                   # modules of white around it. The standard says 4; phones read 2
# per version from 1: (error correction bytes per block, blocks)
_L = ((7, 1), (10, 1), (15, 1), (20, 1), (26, 1), (18, 2), (20, 2), (24, 2), (30, 2), (18, 4))
_M = ((10, 1), (16, 1), (26, 1), (18, 2), (24, 2), (16, 4), (18, 4), (22, 4), (22, 5), (26, 5))
_LEVELS = (("M", 0, _M), ("L", 1, _L))          # name, the two format bits, sizes

_EXP, _LOG = [0] * 512, [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _EXP[_i + 255] = _x
    _LOG[_x] = _i
    _x = _x << 1 ^ (0x11D if _x & 0x80 else 0)


def _mul(a: int, b: int) -> int:
    return _EXP[_LOG[a] + _LOG[b]] if a and b else 0


def _remainder(data: list[int], degree: int) -> list[int]:
    """The Reed-Solomon error correction bytes."""
    divisor = [1]
    for i in range(degree):
        divisor = [_mul(a, _EXP[i]) ^ b for a, b in zip(divisor + [0], [0] + divisor)]
    # divisor is lowest power first here; the division wants the highest first, without its 1
    tail = divisor[::-1][1:] if divisor[-1] == 1 else divisor[1:]
    out = [0] * degree
    for byte in data:
        factor = byte ^ out[0]
        out = [a ^ _mul(b, factor) for a, b in zip(out[1:] + [0], tail)]
    return out


def _capacity(version: int) -> int:
    """All bytes that fit, data and error correction."""
    bits = (16 * version + 128) * version + 64
    if version >= 2:
        n = version // 7 + 2
        bits -= (25 * n - 10) * n - 55
        if version >= 7:
            bits -= 36
    return bits // 8


def _codewords(text: bytes) -> tuple[int, int, list[int]] | None:
    """(version, format bits, all bytes in the order they are drawn)"""
    for _, level, sizes in _LEVELS:
        for version in range(1, MAX_VERSION + 1):
            each, blocks = sizes[version - 1]
            total = _capacity(version)
            room = total - each * blocks
            count = 8 if version < 10 else 16
            if 4 + count + 8 * len(text) > room * 8:
                continue
            bits = f"0100{len(text):0{count}b}" + "".join(f"{b:08b}" for b in text)
            bits += "0" * min(4, room * 8 - len(bits))
            bits += "0" * (-len(bits) % 8)
            data = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
            data += [0xEC if i % 2 == 0 else 0x11 for i in range(room - len(data))]
            short, extra, at, parts = room // blocks, room % blocks, 0, []
            for b in range(blocks):
                size = short + (1 if b >= blocks - extra else 0)
                parts.append((data[at:at + size], _remainder(data[at:at + size], each)))
                at += size
            out = [p[0][i] for i in range(short + 1) for p in parts if i < len(p[0])]
            out += [p[1][i] for i in range(each) for p in parts]
            return version, level, out
    return None


def _bch(value: int, poly: int, bits: int) -> int:
    rest = value << bits
    for i in range(rest.bit_length() - 1, bits - 1, -1):
        if rest >> i & 1:
            rest ^= poly << (i - bits)
    return value << bits | rest


_MASKS = (lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0,
          lambda x, y: (x + y) % 3 == 0, lambda x, y: (x // 3 + y // 2) % 2 == 0,
          lambda x, y: x * y % 2 + x * y % 3 == 0, lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
          lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0)


def _penalty(grid: list[list[bool]]) -> int:
    n, score = len(grid), 0
    for lines in (grid, list(zip(*grid))):
        for line in lines:
            row = "".join("1" if c else "0" for c in line)
            run = 1
            for i in range(1, n + 1):
                if i < n and row[i] == row[i - 1]:
                    run += 1
                    continue
                score += run - 2 if run >= 5 else 0
                run = 1
            padded = "0000" + row + "0000"
            for i in range(len(padded) - 10):
                score += 40 if padded[i:i + 11] in ("00001011101", "10111010000") else 0
    for y in range(n - 1):
        for x in range(n - 1):
            score += 3 if grid[y][x] == grid[y][x + 1] == grid[y + 1][x] == grid[y + 1][x + 1] else 0
    dark = sum(map(sum, grid)) * 100 / (n * n)
    return score + int(abs(dark - 50) // 5) * 10


@lru_cache(maxsize=64)
def matrix(text: str) -> tuple[tuple[bool, ...], ...] | None:
    """None: the text is too long (271 bytes is the most)."""
    made = _codewords(text.encode("utf-8"))
    if made is None:
        return None
    version, level, codewords = made
    n = 17 + 4 * version
    grid = [[False] * n for _ in range(n)]
    fixed = [[False] * n for _ in range(n)]

    def put(x: int, y: int, dark: bool) -> None:
        if 0 <= x < n and 0 <= y < n:
            grid[y][x], fixed[y][x] = dark, True

    for i in range(n):
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (n - 4, 3), (3, n - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                put(cx + dx, cy + dy, max(abs(dx), abs(dy)) not in (2, 4))
    if version >= 2:
        count = version // 7 + 2
        step = (version * 4 + count * 2 + 1) // (count * 2 - 2) * 2
        spots = [6] + [n - 7 - i * step for i in range(count - 1)][::-1]
        for a, cy in enumerate(spots):
            for b, cx in enumerate(spots):
                if (a, b) in ((0, 0), (0, count - 1), (count - 1, 0)):
                    continue
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        put(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)
    if version >= 7:
        bits = _bch(version, 0x1F25, 12)
        for i in range(18):
            a, b = n - 11 + i % 3, i // 3
            put(a, b, bool(bits >> i & 1))
            put(b, a, bool(bits >> i & 1))

    def format_bits(mask: int) -> None:
        bits = _bch(level << 3 | mask, 0x537, 10) ^ 0x5412
        bit = [bool(bits >> i & 1) for i in range(15)]
        for i in range(6):
            put(8, i, bit[i])
        put(8, 7, bit[6])
        put(8, 8, bit[7])
        put(7, 8, bit[8])
        for i in range(9, 15):
            put(14 - i, 8, bit[i])
        for i in range(8):
            put(n - 1 - i, 8, bit[i])
        for i in range(8, 15):
            put(8, n - 15 + i, bit[i])
        put(8, n - 8, True)

    format_bits(0)
    stream, at = [b >> k & 1 for b in codewords for k in range(7, -1, -1)], 0
    for right in range(n - 1, 0, -2):
        right -= 1 if right <= 6 else 0
        for step in range(n):
            y = n - 1 - step if (right + 1) & 2 == 0 else step
            for x in (right, right - 1):
                if not fixed[y][x] and at < len(stream):
                    grid[y][x] = bool(stream[at])
                    at += 1
    best = None
    plain = [row[:] for row in grid]
    for mask, flip in enumerate(_MASKS):
        for y in range(n):
            for x in range(n):
                if not fixed[y][x]:
                    grid[y][x] = plain[y][x] != flip(x, y)
        format_bits(mask)
        score = _penalty(grid)
        if best is None or score < best[0]:
            best = (score, tuple(tuple(row) for row in grid))
    return best[1]
