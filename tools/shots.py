#!/usr/bin/env python3
"""python3 tools/shots.py LOG FOLDER: the screens a recorded run put into its log (platform/switch/display_dk.cpp, log_shot;
settings.ini: shots=600), each as FOLDER/VBLANK.png, half the size, with the CRC-32 of the whole picture told."""
import base64
import os
import re
import struct
import sys
import zlib


def png(path, w, h, rows):
    def part(kind, b):
        return struct.pack(">I", len(b)) + kind + b + struct.pack(">I", zlib.crc32(kind + b))
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) +
                part(b"IDAT", zlib.compress(b"".join(b"\0" + r for r in rows), 6)) + part(b"IEND", b""))


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    os.makedirs(sys.argv[2], exist_ok=True)
    now, rows = None, []

    def done():
        if now and (len(rows) != now[3] // 2 or any(len(r) != now[2] // 2 * 3 for r in rows)):
            print("VBlank %d: the log has not all of it, left out" % now[0])
        elif now:
            png(os.path.join(sys.argv[2], "%06d.png" % now[0]), len(rows[0]) // 3, len(rows), rows)
            print("VBlank %d: CRC %s" % now[:2])
    with open(sys.argv[1], encoding="utf-8", errors="replace") as f:
        for line in f:
            m = re.search(r"\] shot: VBlank (\d+), (\d+)x(\d+), CRC (\w+)", line)
            if m:
                done()
                now, rows = (int(m[1]), m[4], int(m[2]), int(m[3])), []
            elif line.startswith("shot ") and now:
                w = line[5:].strip()
                b = base64.b64decode(w + "=" * (-len(w) % 4))
                row = bytearray()
                for k in range(0, len(b) - 1, 2):
                    c = b[k] << 8 | b[k + 1]
                    row += bytes(((c >> 11) * 255 // 31, (c >> 5 & 63) * 255 // 63, (c & 31) * 255 // 31))
                rows.append(bytes(row))
    done()


if __name__ == "__main__":
    main()
