"""The release: nds-nx.exe and the runtime's sources it builds games from, and an installer of them.

    python tools/package.py [--iscc PATH/ISCC.exe]        → dist/nds-nx/, dist/nds-nx-VERSION-setup.exe

nds-nx.exe is core/build.sh's (Rust, with its window): the user needs no Python and no Qt. This script is the
developers' own (any Python 3.10+, nothing to install); Inno Setup 6.3+ makes the installer.
"""
import argparse
import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OURS = ["LICENSE", "ndskit/runtime", "ndskit/LICENSE", "ndskit/VENDORED_FROM.txt", "platform/switch", "README.md", "README.uk.md",
        "ARCHITECTURE.md", "ARCHITECTURE.uk.md"]


def version():
    with open(os.path.join(ROOT, "crates", "nds-nx", "Cargo.toml"), encoding="utf-8") as f:
        return re.search(r'^version = "([^"]+)"', f.read(), re.M)[1]


def icon_rgba(n):
    """The window's icon (two screens, one above the other) at n x n, each pixel sampled 4x4 for smooth edges."""
    out = bytearray()
    for y in range(n):
        for x in range(n):
            hit = [0, 0]
            for sy in range(4):
                for sx in range(4):
                    px, py = (x + (sx + 0.5) / 4) * 64 / n, (y + (sy + 0.5) / 4) * 64 / n
                    for k, top in enumerate((4, 34)):
                        if 8 <= px < 56 and top <= py < top + 26:
                            dx, dy = min(px - 8, 56 - px), min(py - top, top + 26 - py)
                            if not (dx < 6 and dy < 6 and (6 - dx) ** 2 + (6 - dy) ** 2 > 36):
                                hit[k] += 1
            a = hit[0] + hit[1]
            rgb = (0x00, 0xFF, 0xC5) if hit[0] >= hit[1] else (0x00, 0xC3, 0xE3)
            out += bytes((*rgb, min(255, a * 255 // 16)))
    return bytes(out)


def png(n, rgba):
    rows = b"".join(b"\0" + rgba[y * n * 4:(y + 1) * n * 4] for y in range(n))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", n, n, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b"")


def bmp(n, rgba):
    """An icon's BMP: its header (twice the height: the mask after), the pixels bottom up in BGRA, an empty mask."""
    head = struct.pack("<IiiHHIIiiII", 40, n, 2 * n, 1, 32, 0, 0, 0, 0, 0, 0)
    px = b"".join(bytes((rgba[i + 2], rgba[i + 1], rgba[i], rgba[i + 3])) for y in reversed(range(n)) for i in range(y * n * 4, (y + 1) * n * 4, 4))
    return head + px + b"\0" * (((n + 31) // 32) * 4 * n)


def ico(path):
    sizes = [16, 24, 32, 48, 64, 256]
    images = [png(n, icon_rgba(n)) if n == 256 else bmp(n, icon_rgba(n)) for n in sizes]
    out = struct.pack("<HHH", 0, 1, len(sizes))
    at = 6 + 16 * len(sizes)
    for n, data in zip(sizes, images):
        out += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(data), at)
        at += len(data)
    with open(path, "wb") as f:
        f.write(out + b"".join(images))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--iscc", default=shutil.which("ISCC") or r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe")
    a = ap.parse_args()
    exe = os.path.join(ROOT, "core", "bin", "nds-nx.exe")
    if not os.path.exists(exe):
        sys.exit("core/bin/nds-nx.exe is not here: core/build.sh makes it")
    dist = os.path.join(ROOT, "dist")
    app = os.path.join(dist, "nds-nx")
    shutil.rmtree(app, ignore_errors=True)
    os.makedirs(app)
    for x in OURS:
        src, to = os.path.join(ROOT, x), os.path.join(app, x)
        if os.path.isdir(src):
            shutil.copytree(src, to, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git*"))
        else:
            os.makedirs(os.path.dirname(to), exist_ok=True)
            shutil.copy2(src, to)
    shutil.copy2(exe, app)
    os.makedirs(os.path.join(app, "fonts"))
    for f in ("PixelifySans-OFL.txt", "PressStart2P-OFL.txt"):      # the fonts are in the program: their licences beside it
        shutil.copy2(os.path.join(ROOT, "client", "fonts", f), os.path.join(app, "fonts", f))
    shutil.copy2(os.path.join(ROOT, "installer", "NOTICE.txt"), app)
    ico(os.path.join(app, "nds-nx.ico"))
    size = sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(app) for f in fs)
    print("dist/nds-nx: %d MB" % (size >> 20))
    if not os.path.exists(a.iscc):
        sys.exit("Inno Setup is not here (%s): https://jrsoftware.org/isdl.php; or --iscc" % a.iscc)
    v = version()
    subprocess.run([a.iscc, "/Q", "/DVersion=" + v, "/DApp=" + app, "/DOut=" + dist, os.path.join(ROOT, "installer", "nds-nx.iss")], check=True)
    setup = os.path.join(dist, "nds-nx-%s-setup.exe" % v)
    with open(setup, "rb") as f:
        print("%s: %d MB, sha256 %s" % (setup, os.path.getsize(setup) >> 20, hashlib.sha256(f.read()).hexdigest()))


if __name__ == "__main__":
    main()
