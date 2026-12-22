"""The Homebrew Menu's icon of a game: the cartridge's own, as a 256x256 JPEG (the only kind the menu takes).

    python tools/icon.py GAME.nds OUT.jpg

Written out here so that nothing has to be installed: a baseline JPEG, no subsampling (pixel art keeps its edges).
"""
import math
import struct
import sys

import rominfo

SIZE, SCALE = 256, 7                # 32 x 7 = 224, 16 around
BACK = (0x2D, 0x2D, 0x2D)

ZIGZAG = sorted(range(64), key=lambda i: (i // 8 + i % 8, i // 8 if (i // 8 + i % 8) & 1 else i % 8))
# The standard's example tables (Annex K)
LUMA = [16, 11, 10, 16, 24, 40, 51, 61, 12, 12, 14, 19, 26, 58, 60, 55, 14, 13, 16, 24, 40, 57, 69, 56,
        14, 17, 22, 29, 51, 87, 80, 62, 18, 22, 37, 56, 68, 109, 103, 77, 24, 35, 55, 64, 81, 104, 113, 92,
        49, 64, 78, 87, 103, 121, 120, 101, 72, 92, 95, 98, 112, 100, 103, 99]
DC_BITS = [0, 1, 5, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0]
DC_VALS = list(range(12))
AC_BITS = [0, 2, 1, 3, 3, 2, 4, 3, 5, 5, 4, 4, 0, 0, 1, 0x7D]
AC_VALS = bytes.fromhex(
    "01020300041105122131410613516107227114328191a1082342b1c11552d1f02433627282090a161718191a25262728292a3435363738"
    "393a434445464748494a535455565758595a636465666768696a737475767778797a838485868788898a92939495969798999aa2a3a4a5"
    "a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5d6d7d8d9dae1e2e3e4e5e6e7e8e9eaf1f2f3f4f5f6f7f8f9fa")
COS = [[(math.sqrt(1 / 8) if u == 0 else 0.5) * math.cos((2 * x + 1) * u * math.pi / 16) for x in range(8)]
       for u in range(8)]


def _codes(bits, vals):
    out, code, k = {}, 0, 0
    for n, count in enumerate(bits, 1):
        for _ in range(count):
            out[vals[k]] = (code, n)
            code, k = code + 1, k + 1
        code <<= 1
    return out


def _dct(b):
    rows = [[sum(c * v for c, v in zip(COS[u], b[y * 8:y * 8 + 8])) for u in range(8)] for y in range(8)]
    return [sum(COS[v][y] * rows[y][u] for y in range(8)) for v in range(8) for u in range(8)]


def jpeg(w, h, rgb, quality=92):
    """`rgb`: a list of w*h (r, g, b); w and h multiples of 8."""
    s = 200 - 2 * quality if quality >= 50 else 5000 // quality
    q = [min(255, max(1, (v * s + 50) // 100)) for v in LUMA]
    dc, ac = _codes(DC_BITS, DC_VALS), _codes(AC_BITS, AC_VALS)
    planes = ([0.299 * r + 0.587 * g + 0.114 * b - 128 for r, g, b in rgb],
              [-0.168736 * r - 0.331264 * g + 0.5 * b for r, g, b in rgb],
              [0.5 * r - 0.418688 * g - 0.081312 * b for r, g, b in rgb])
    acc = n = 0
    data = bytearray()

    def put(code, size):
        nonlocal acc, n
        acc, n = acc << size | code, n + size
        while n >= 8:
            v = acc >> (n - 8) & 255
            data.append(v)
            if v == 255:
                data.append(0)
            n -= 8
            acc &= (1 << n) - 1

    def value(v, size):
        if size:
            put(v if v > 0 else v + (1 << size) - 1, size)

    last = [0, 0, 0]
    seen = {}                       # an icon repeats its blocks
    for by in range(0, h, 8):
        for bx in range(0, w, 8):
            for i, p in enumerate(planes):
                b = tuple(v for y in range(by, by + 8) for v in p[y * w + bx:y * w + bx + 8])
                z = seen.get(b)
                if z is None:
                    f = _dct(b)
                    z = seen[b] = [round(f[k] / q[k]) for k in ZIGZAG]
                d, last[i] = z[0] - last[i], z[0]
                size = abs(d).bit_length()
                put(*dc[size])
                value(d, size)
                end = max((k for k in range(1, 64) if z[k]), default=0)
                run = 0
                for k in range(1, end + 1):
                    if not z[k]:
                        run += 1
                        continue
                    while run > 15:
                        put(*ac[0xF0])
                        run -= 16
                    size = abs(z[k]).bit_length()
                    put(*ac[run << 4 | size])
                    value(z[k], size)
                    run = 0
                if end < 63:
                    put(*ac[0])
    if n:
        put((1 << (8 - n)) - 1, 8 - n)

    def part(mark, body):
        return struct.pack(">BBH", 255, mark, len(body) + 2) + body
    return (b"\xFF\xD8" + part(0xE0, b"JFIF\0\1\1\0\0\1\0\1\0\0") + part(0xDB, b"\0" + bytes(q[k] for k in ZIGZAG))
            + part(0xC0, struct.pack(">BHHB", 8, h, w, 3) + bytes((1, 0x11, 0, 2, 0x11, 0, 3, 0x11, 0)))
            + part(0xC4, b"\0" + bytes(DC_BITS) + bytes(DC_VALS)) + part(0xC4, b"\x10" + bytes(AC_BITS) + AC_VALS)
            + part(0xDA, bytes((3, 1, 0, 2, 0, 3, 0, 0, 63, 0))) + bytes(data) + b"\xFF\xD9")


def picture(icon):
    """The cartridge's 32x32 RGBA enlarged by whole pixels, on the program's grey."""
    edge = (SIZE - 32 * SCALE) // 2
    out = [BACK] * (SIZE * SIZE)
    for y in range(32 * SCALE):
        for x in range(32 * SCALE):
            o = (y // SCALE * 32 + x // SCALE) * 4
            if icon[o + 3]:
                out[(y + edge) * SIZE + x + edge] = tuple(icon[o:o + 3])
    return out


if __name__ == "__main__":
    try:
        art = rominfo.read(sys.argv[1])["icon"]
        if not art:
            sys.exit("the cartridge has no icon")
        with open(sys.argv[2], "wb") as f:
            f.write(jpeg(SIZE, SIZE, picture(art)))
    except (OSError, ValueError, IndexError) as e:
        sys.exit("%s" % e)
