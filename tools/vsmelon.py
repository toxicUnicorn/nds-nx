"""The runtime against melonDS: the same game, the same input, their pictures compared.

    python3 tools/vsmelon.py --headless BUILD/headless --mdsrun MDSRUN GAME.nds FRAMES [--input SCRIPT]
                             [--every N] [--out DIR] [--limit PCT]

Both run FRAMES frames with ndskit's input script (ndskit/runtime/input.cpp); every N frames each writes
its two screens (tools/mdsrun/main.cpp: melonDS's core, headless). melonDS boots a little later than the
runtime's direct boot, and its loads take other frames: its pictures are taken when the SDK's VBlank count
(0x027FFC3C) is where it was at the runtime's. For each picture, the share of pixels that differ
(by more than a step of the DS's 5-bit colour) on each screen; the first one past --limit is named, with
the two files, for a look. The runtime's headless host draws no 3D: a game's 3D shows as a difference.

With --3d, the 3D alone is compared too: the runtime's headless writes each picture's 3D job (its geometry
engine's polygons, textures and registers: NDS_DUMP_3D), tools/mdsrun's ref3d draws that job with melonDS's
software rasterizer, and mdsrun writes melonDS's own 3D layer at the same VBlank (NDS_3D_LAYER). A column "3d %"
gives the share of differing pixels of the two; a game whose 3D moves on its own clock (a turning model) differs
there as its 2D does in fades.
"""
import argparse
import os
import struct
import subprocess
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import runenv                                           # noqa: E402


def read_png(path):
    """(width, height, rgb bytes) of a PNG as the runtime and mdsrun write it: 8-bit RGB, filter 0 rows."""
    with open(path, "rb") as f:
        data = f.read()
    at, idat, w, h = 8, b"", 0, 0
    while at < len(data):
        n, kind = struct.unpack_from(">I4s", data, at)
        body = data[at + 8:at + 8 + n]
        if kind == b"IHDR":
            w, h = struct.unpack_from(">II", body)
            if body[8:10] != b"\x08\x02":
                raise ValueError("%s: not 8-bit RGB" % path)
        elif kind == b"IDAT":
            idat += body
        at += 12 + n
    raw = zlib.decompress(idat)
    stride = w * 3 + 1
    if any(raw[y * stride] for y in range(h)):
        raise ValueError("%s: filtered rows (not written by the runtime or mdsrun)" % path)
    return w, h, b"".join(raw[y * stride + 1:(y + 1) * stride] for y in range(h))


def differ(a, b):
    """The share of differing pixels on each screen (top, bottom) of two 256x384 pictures."""
    out = []
    for s in range(2):
        lo, hi, bad = s * 256 * 192 * 3, (s + 1) * 256 * 192 * 3, 0
        for i in range(lo, hi, 3):
            if abs(a[i] - b[i]) > 8 or abs(a[i + 1] - b[i + 1]) > 8 or abs(a[i + 2] - b[i + 2]) > 8:
                bad += 1
        out.append(100.0 * bad / (256 * 192))
    return out


def differ3d(a, b):
    """The share of differing pixels of two 256x192 3D layers (as differ does for a screen)."""
    bad = 0
    for i in range(0, len(a), 3):
        if abs(a[i] - b[i]) > 8 or abs(a[i + 1] - b[i + 1]) > 8 or abs(a[i + 2] - b[i + 2]) > 8:
            bad += 1
    return 100.0 * bad / (len(a) // 3)


def run(cmd, env, ok=(0,), codes=None):
    r = subprocess.run(cmd, env=runenv.clean(**env), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=1800)
    if r.returncode not in ok:
        sys.exit("%s: exit %d\n%s" % (os.path.basename(cmd[0]), r.returncode, r.stderr[-2000:]))
    if codes is not None:
        codes.append(r.returncode)
    for l in r.stderr.splitlines():
        if "pictures not taken" in l or "cannot write" in l:
            print(l, file=sys.stderr)
    return r.stdout


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--headless", required=True)
    p.add_argument("--mdsrun", required=True)
    p.add_argument("rom")
    p.add_argument("frames", type=int)
    p.add_argument("--input", default="")
    p.add_argument("--every", type=int, default=60)
    p.add_argument("--out", default="vsmelon")
    p.add_argument("--3d", dest="three", action="store_true", help="compare the 3D alone too (ref3d next to mdsrun)")
    p.add_argument("--ref3d", default="", help="ref3d (default: next to --mdsrun)")
    p.add_argument("--limit", type=float, default=5.0, help="the share of differing pixels (%%) that counts as a difference")
    args = p.parse_args(argv)
    if args.every <= 0 or args.frames <= args.every:
        sys.exit("no picture to take: FRAMES (%d) must be more than --every (%d), and --every positive" % (args.frames, args.every))
    # its own folders only: made here (marked), emptied of its pictures and saves on the next run
    mark = os.path.join(args.out, ".vsmelon")
    if os.path.isdir(args.out) and os.listdir(args.out) and not os.path.exists(mark):
        sys.exit("%s: a folder this tool did not make; give --out a new one" % args.out)
    os.makedirs(args.out, exist_ok=True)
    # (no links in it: what the runs write would land elsewhere)
    for root, sub, files in os.walk(args.out):
        for f in sub + files:
            if os.path.islink(os.path.join(root, f)):
                sys.exit("%s: a link in this tool's folder; remove it first" % os.path.join(root, f))
    open(mark, "w").close()
    dirs = [os.path.join(args.out, "runtime"), os.path.join(args.out, "melonds")]
    home = os.path.realpath(args.out)
    for d in dirs:
        os.makedirs(d, exist_ok=True)
        if os.path.dirname(os.path.realpath(d)) != home:      # (a link or a junction: elsewhere)
            sys.exit("%s: not a folder of %s" % (d, args.out))
    if os.path.realpath(dirs[0]) == os.path.realpath(dirs[1]):
        sys.exit("%s: the two runs' folders are one" % args.out)
    for d in dirs:
        for f in os.listdir(d):
            if f.endswith(".png") or f.endswith(".3d") or f.endswith(".sav") or f == "main.bin":
                os.remove(os.path.join(d, f))
    ref3d = args.ref3d or os.path.join(os.path.dirname(os.path.abspath(args.mdsrun)), "ref3d")
    if args.three and not os.path.isfile(ref3d):
        sys.exit("%s: no ref3d (build tools/mdsrun)" % ref3d)

    # the runtime's pictures, each with the SDK's VBlank count (0x027FFC3C) at it; melonDS's taken when its own
    # count gets there (it boots later, and its loads may take other frames than the runtime's)
    at = list(range(args.every, args.frames, args.every))
    rcodes = []
    r = run([args.headless, args.rom, str(args.frames), args.input], dict({"NDS_OUT": dirs[0], "NDS_SHOTS": ",".join(map(str, at))}, **({"NDS_DUMP_3D": "1"} if args.three else {})), ok=(0, 3), codes=rcodes)   # (3: the runtime's own checks failed)
    vbl = {int(l.split()[1]): int(l.split()[3]) for l in r.splitlines() if l.startswith("shot ")}
    want = sorted((v, n) for n, v in vbl.items())
    run([args.mdsrun, args.rom, str(args.frames * 2), args.input],
        dict({"NDS_OUT": dirs[1], "NDS_SHOTS": "", "NDS_SHOTS_VBL": ",".join("%d:%d" % (v, n) for v, n in want)},
             **({"NDS_3D_LAYER": "1"} if args.three else {})))
    if args.three:
        for n in at:
            job = os.path.join(dirs[0], "%d.3d" % n)
            if os.path.exists(job):
                run([ref3d, job, os.path.join(dirs[0], "%d-3d.png" % n)], {})
    first, compared, missing = None, 0, 0
    print("frame   VBlank   top %   bottom %" + ("   3d %" if args.three else ""))
    for n in at:
        a, b = os.path.join(dirs[0], "%d.png" % n), os.path.join(dirs[1], "%d.png" % n)
        if not (os.path.exists(a) and os.path.exists(b)):
            print("%5d   %6s   (no picture: %s)" % (n, vbl.get(n, "?"), a if not os.path.exists(a) else b))
            missing += 1
            continue
        compared += 1
        t, u = differ(read_png(a)[2], read_png(b)[2])
        three, d3, files = "", 0.0, (a, b)
        if args.three:
            a3, b3 = os.path.join(dirs[0], "%d-3d.png" % n), os.path.join(dirs[1], "%d-3d.png" % n)
            if os.path.exists(a3) and os.path.exists(b3):
                d3 = differ3d(read_png(a3)[2], read_png(b3)[2])
                three = "   %5.1f" % d3
            else:                                       # (no 3D compared: not a pass)
                three = "   (no 3D: %s)" % (a3 if not os.path.exists(a3) else b3)
                missing += 1
        mark = " <" if max(t, u, d3) > args.limit else ""
        if d3 > args.limit and max(t, u) <= args.limit:
            files = (a3, b3)                            # (only the 3D differs: its two pictures)
        print("%5d   %6s   %5.1f   %5.1f%s%s" % (n, vbl.get(n, "?"), t, u, three, mark))
        if mark and first is None:
            first = (n,) + files
    if rcodes and rcodes[0] == 3:
        print("the runtime's own checks failed (exit 3)")
        return 3
    if missing or not compared:
        print("%d pictures compared, %d missing" % (compared, missing))
        return 2
    if first:
        print("first difference past %.1f%%: frame %d (%s, %s)" % (args.limit, first[0], first[1], first[2]))
    else:
        print("no picture differs past %.1f%%" % args.limit)
    return 1 if first else 0


if __name__ == "__main__":
    sys.exit(main())
