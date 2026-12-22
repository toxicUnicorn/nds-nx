"""What a cartridge says of itself: its code, title, maker and icon.

    python tools/rominfo.py GAME.nds      → the code, the title and the maker, a line each
"""
import struct
import sys


def read(path):
    """{code, title, maker, icon}: the icon as 32x32 RGBA bytes, or None; ValueError when it is no DS cartridge."""
    with open(path, "rb") as f:
        head = f.read(0x200)
        if len(head) < 0x200 or struct.unpack_from("<H", head, 0x15C)[0] != 0xCF56:   # the logo's checksum
            raise ValueError("not a DS cartridge")
        at = struct.unpack_from("<I", head, 0x68)[0]
        f.seek(at)
        b = f.read(0x840) if at else b""
    out = {"code": head[0x0C:0x10].decode("ascii", "replace"),
           "title": head[:12].rstrip(b"\0").decode("ascii", "replace"), "maker": "", "icon": None}
    if len(b) < 0x840:
        return out
    lines = b[0x340:0x440].decode("utf-16-le", "replace").split("\0")[0].split("\n")    # the English title
    lines = [x.strip() for x in lines if x.strip()]
    if len(lines) > 1:
        out["maker"] = lines.pop()
    if lines:
        out["title"] = " ".join(lines)
    pal = struct.unpack_from("<16H", b, 0x220)
    icon = bytearray(32 * 32 * 4)
    for y in range(32):
        for x in range(32):
            o = 0x20 + ((y // 8) * 4 + x // 8) * 32 + (y % 8) * 4 + (x % 8) // 2
            n = b[o] >> (4 * (x & 1)) & 15
            if n:
                c = pal[n]
                rgb = [(c >> s & 31) << 3 | (c >> s & 31) >> 2 for s in (0, 5, 10)]
                icon[(y * 32 + x) * 4:(y * 32 + x) * 4 + 4] = bytes(rgb + [255])
    out["icon"] = bytes(icon)
    return out


if __name__ == "__main__":
    try:
        r = read(sys.argv[1])
    except (OSError, ValueError, IndexError) as e:
        sys.exit("%s" % e)
    print(r["code"], r["title"], r["maker"], sep="\n")
