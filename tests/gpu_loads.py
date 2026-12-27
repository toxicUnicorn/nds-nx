"""One cartridge of known loads for the Switch's renderer, one after another, each another in one thing only: the area
drawn, the layers over each other, translucent ones, the depth's kind, the texture's format, the number of draws, the
captures. How many pixels each asks for is known beforehand, so a time of the GPU can be read beside it.

    python3 tests/gpu_loads.py [--jobs N]            the check (Linux or WSL: g++, CMake, Ninja, core/bin/nds-core): each load
                                                     asks for what it says, and tools/gxwork.cpp counts it so, at 1x and 5x
    python3 tests/gpu_loads.py --rom loads.nds       the cartridge, for tools/build.py: %d loads of 21 s each, in the order
                                                     below, then again from the first. Nothing is to be pressed
    python3 tests/gpu_loads.py --passes passes.nds   another cartridge: %d scenes of 10 s each that differ in what is worked
                                                     out over the finished 3D (edge marking, fog, both). The log's VBlank / 600
                                                     says the scene (from 0, then again from the first)
    python3 tests/gpu_loads.py --log LOG ...         what the console's logs of it say, by load (each a whole run)
    python3 tests/gpu_loads.py --base LOG ... --new LOG ...     two builds held to each other, at least 3 runs of each

The console: "Measure the GPU" on, "Lower it when slow" off, one resolution and one set of clocks all along.

The rule of --base and --new. Only runs of one compiler and optimisation, one resolution, one set of clocks and one place
(the dock or the hands) are compared; others are refused. A load of which a side has fewer than 3 runs is "not checked",
never "passed". The time looked at is the GPU's own for a frame. Every new run over every one of the base, and the mean over
the base's by more than 2%%: SLOWER (exit code 1). The mean over by more than 2%%, but the runs overlap: "again", to be
measured once more. The same the other way round is "faster". Else "as before".

No GPU is used by the check and nothing in it is a time."""
import argparse
import collections
import concurrent.futures
import hashlib
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "tests"), os.path.join(ROOT, "tools"), ROOT]
import build                                            # noqa: E402
import gxwork                                           # noqa: E402
import runenv                                           # noqa: E402
import switch_logs                                      # noqa: E402
from romkit import BASE7, BASE9, EQ, GE, LT, NE, RES, Prog, idle7      # noqa: E402

PERIOD = 1260                                           # VBlanks of one load, 21 s: a whole window of the log falls in it
FULL = (0, 0, 256, 192)
SIDE = 128                                              # the textures' side
CAPTURE = 0x80000000 | 1 << 24 | 3 << 20 | 3 << 16      # DISPCAPCNT: the 3D alone, 256x192, into bank D

Quad = collections.namedtuple("Quad", "rect z w alpha id fmt fog", defaults=(FULL, 0, 0x1000, 31, 1, 0, False))
# layers: covered, shaded, near, drawn, as tools/gxwork.py calls them; draws: how many; captures: every so many frames, 0 none;
# disp: DISP3DCNT
Load = collections.namedtuple("Load", "name quads layers draws wbuffer captures disp", defaults=(1, False, 0, 9))


def loads():
    def one(**k):
        return [Quad(**k)]

    def stack(n, near=False, **k):                      # (each nearer than the one before; near: the nearest first)
        return [Quad(z=-0x100 * i, **{"id": i + 1, **k}) for i in (range(n - 1, -1, -1) if near else range(n))]
    deep = [Quad(w=0x1000 - 0x100 * i, id=i + 1) for i in range(3, -1, -1)]
    strips = [(0, 3 * i, 256, 3 * i + 3) for i in range(64)]
    out = [Load("one layer", one(), (1, 1, 1, 1)),
           Load("half the area", one(rect=(0, 0, 256, 96)), (.5, .5, .5, .5)),
           Load("2 layers, the farthest first", stack(2), (2, 2, 2, 2), 2),
           Load("4 layers, the farthest first", stack(4), (4, 4, 4, 4), 4),
           Load("4 layers, the nearest first", stack(4, True), (4, 1, 1, 1), 4),
           Load("4 layers, the nearest first, depth is w", deep, (4, 1, 1, 1), 4, True),
           Load("2 translucent layers", stack(2, alpha=16), (2, 2, 2, 2), 2),
           Load("4 translucent layers", stack(4, alpha=16), (4, 4, 4, 4), 4)]
    # (a texture with an alpha of its own: drawn twice, its opaque pixels and then the rest, which finds none)
    out += [Load("texture: " + gxwork.FORMATS[f], one(fmt=f), (2, 2, 1, 1) if f in (1, 6) else (1, 1, 1, 1)) for f in range(1, 8)]
    return out + [Load("64 strips, one draw", [Quad(rect=r) for r in strips], (1, 1, 1, 1)),
                  Load("64 strips, 64 draws", [Quad(rect=r, id=1 + i % 2) for i, r in enumerate(strips)], (1, 1, 1, 1), 64),
                  Load("one layer, captured every other frame", one(), (1, 1, 1, 1), 1, False, 2),
                  Load("one layer, captured every frame", one(), (1, 1, 1, 1), 1, False, 1),
                  Load("4 layers, captured every frame", stack(4), (4, 4, 4, 4), 4, False, 1)]


PASS = 600                                              # VBlanks of one scene of passes()
FOG_TABLE = bytes(min(127, i * 4) for i in range(32))   # (no two steps of one density: a table read wrong is another picture)
EDGE_COLOURS = [0x001F, 0x03E0, 0x7C00, 0x03FF, 0x7C1F, 0x7FE0, 0x7FFF, 0x0010]


def passes():
    """48 patches of 48 polygon IDs at 8 depths, every other row of them apart, so that the clear plane is seen too; the fog
    is on three of four."""
    def patches(w):
        out = []
        for i in range(48):
            x, y, n, deep = i % 8 * 32, i // 8 * 32, 24 if i // 8 % 2 else 32, i * 3 % 8
            of = {"w": 0x600 + 0x700 * deep} if w else {"z": 0x400 * deep - 0xE00}
            out.append(Quad(rect=(x, y, x + n, y + n), id=i * 5 % 48, fog=i % 4 != 0, **of))
        return out
    area = 24 * (32 * 32 + 24 * 24) / (256 * 192)
    edges, fog, byw, byz = 0x20, 0x80, 10 << 8, 0
    out = []
    for name, w, disp, captures in (("neither, depth is w", True, 0, 0), ("edges, depth is w", True, edges, 0), ("fog, depth is w", True, fog, 0),
                                    ("edges and fog, depth is z", False, edges | fog, 0), ("edges and fog, depth is w", True, edges | fog, 0),
                                    ("edges and fog of the alpha alone, depth is w", True, edges | fog | 0x40, 0),
                                    ("edges and fog, depth is w, captured every frame", True, edges | fog, 1)):
        out.append(Load(name, patches(w), (area,) * 4, 1, w, captures, 9 | disp | (byw if w else byz)))
    return out


__doc__ = __doc__ % (len(loads()), len(passes()))


# ---- the cartridge ---------------------------------------------------------------------------------------------------
def textures():
    """(the texture slots' first bank, the second's, {format: its place}): nothing transparent in them."""
    out, at = bytearray(), {}

    def put(f, data):
        at[f] = len(out)
        out.extend(data)
    n = SIDE * SIDE
    mix = [(i * 7 ^ i // SIDE * 13) & 0xFF for i in range(n)]
    put(7, struct.pack("<%dH" % n, *(0x8000 | m * 0x81 & 0x7FFF for m in mix)))
    put(4, bytes(m | 1 for m in mix))
    put(1, bytes(m & 31 | 7 << 5 for m in mix))         # A3I5, A5I3: alpha 31, so that they draw as the others do
    put(6, bytes(m & 7 | 31 << 3 for m in mix))
    put(3, bytes((mix[i] & 15 | 1) | (mix[i + 1] & 15 | 1) << 4 for i in range(0, n, 2)))
    put(2, bytes(sum((mix[i + k] & 3 | 1) << 2 * k for k in range(4)) for i in range(0, n, 4)))
    put(5, bytes(mix[:n // 4]))
    # 4x4: each block's palette word, in slot 1 at half its place: four colours of its own (mode 2)
    second = bytearray(at[5] // 2) + struct.pack("<%dH" % (n // 16), *(2 << 14 | b % 32 for b in range(n // 16)))
    return bytes(out), bytes(second), at


PALETTE = struct.pack("<256H", *((i * 0x0843 + 0x1234) & 0x7FFF for i in range(256)))


def polygon(q, at):
    """The words of a quad for GXFIFO, a command a word: facing the eye, its corners on whole pixels."""
    out = [0x10, 0, 0x16, 0x1000, 0, 0, 0, 0, 0x1000, 0, 0, 0, 0, 0x1000, 0, 0, 0, 0, q.w]
    out += [0x29, 0xC0 | q.fog << 15 | q.alpha << 16 | q.id << 24, 0x20, 0x7FFF]
    size = int(math.log2(SIDE)) - 3
    out += [0x2A, at[q.fmt] >> 3 | 3 << 16 | size << 20 | size << 23 | q.fmt << 26 if q.fmt else 0, 0x2B, 0, 0x40, 1]
    x0, y0, x1, y1 = q.rect
    for x, y in ((x0, y1), (x1, y1), (x1, y0), (x0, y0)):
        cx, cy = math.ceil((x - 128) * q.w / 128), math.floor((96 - y) * q.w / 96)
        out += [0x22, x << 4 | y << 20, 0x23, cx & 0xFFFF | (cy & 0xFFFF) << 16, q.z & 0xFFFF]
    return out


def program(these, period):
    first, second, at = textures()
    a = Prog(BASE9)

    def copy(to, label, words):
        a.li(0, to)
        a.li(1, label)
        a.li(2, words)
        a.label("copy " + label)
        a.mem(True, 3, 1, 4, pre=False)
        a.mem(False, 3, 0, 4, pre=False)
        a.dp("sub", 2, 2, imm=1, s=True)
        a.b("copy " + label, cond=NE)
    a.put(RES, 0)
    a.put(0x04000304, 0x820F, half=True)                # POWCNT1
    a.put(0x04000240, 0x80008080)                       # VRAMCNT A, B, D: written through the LCDC's window
    a.put(0x04000244, 0x0080, half=True)                # E too
    copy(0x06800000, "first", len(first) // 4)
    copy(0x06820000, "second", (len(second) + 3) // 4)
    copy(0x06880000, "palette", len(PALETTE) // 4)
    a.put(0x04000240, 0x80008B83)                       # A and B texture slots 0 and 1, D the LCDC's: captures go there
    a.put(0x04000244, 0x0083, half=True)                # E the textures' palettes
    a.put(0x04000354, 0x7FFF, half=True)
    a.put(0x04000580, 0xBFFF0000)                       # VIEWPORT
    for mode in (2, 1):
        a.put(0x04000440, mode)
        a.put(0x04000454, 0)
    a.put(0x04000000, 0x00010108)                       # DISPCNT: BG0, the 3D
    for k in range(4):                                  # (for the scenes that have edges marked or fog)
        a.put(0x04000330 + 4 * k, EDGE_COLOURS[2 * k] | EDGE_COLOURS[2 * k + 1] << 16)
    a.put(0x04000358, 31 << 16 | 0x7F54)                # FOG_COLOR, FOG_OFFSET
    a.put(0x0400035C, 0)
    for k in range(8):
        a.put(0x04000360 + 4 * k, struct.unpack_from("<I", FOG_TABLE, 4 * k)[0])
    a.dp("mov", 8, imm=0)                               # r8: the frame, r9: the load, r10: what is left of it
    a.dp("mov", 9, imm=0)
    a.li(10, period)
    a.label("loop")
    for to, cond in (("out", GE), ("in", LT)):          # until the next VBlank starts
        a.label(to)
        a.li(0, 0x04000006)
        a.word(0xE1D010B0)                              # ldrh r1, [r0]
        a.dp("cmp", rn=1, imm=192)
        a.b(to, cond=cond)
    a.dp("add", 8, 8, imm=1)
    a.dp("sub", 10, 10, imm=1, s=True)
    a.b("same", cond=NE)
    a.li(10, period)
    a.dp("add", 9, 9, imm=1)
    a.dp("cmp", rn=9, imm=len(these))
    a.dp("mov", 9, imm=0, cond=EQ)
    a.label("same")
    a.li(4, "loads")
    a.dp("add", 4, 4, rm=9, shift="lsl", amount=4)
    a.ldm(True, 4, [5, 6, 7, 11])                       # r5: the words, r6: how many, r7: SWAP_BUFFERS' and, above, DISP3DCNT, r11: the captures
    a.li(0, 0x04000060)
    a.dp("mov", 1, rm=7, shift="lsr", amount=16)
    a.strh(1, 0)
    a.li(0, 0x04000350)                                 # the clear colour another each frame: a picture that is the same
    a.li(1, 0x3F1F8000)                                 # would not be drawn again
    a.dp("and", 2, 8, imm=1)
    a.dp("orr", 1, 1, rm=2)
    a.str_(1, 0)
    a.dp("cmp", rn=11, imm=0)
    a.b("send", cond=EQ)
    a.dp("sub", 2, 11, imm=1)                           # every so many frames
    a.dp("and", 2, 2, rm=8, s=True)
    a.b("send", cond=NE)
    a.li(0, 0x04000064)
    a.ldr(1, 0)
    a.dp("cmp", rn=1, imm=0)                            # (still at it: bit 31. Not counted, not begun again)
    a.b("send", cond=4)
    a.li(1, CAPTURE)
    a.str_(1, 0)
    a.li(0, RES + 4)
    a.dp("add", 0, 0, rm=9, shift="lsl", amount=2)
    a.ldr(1, 0)
    a.dp("add", 1, 1, imm=1)
    a.str_(1, 0)
    a.label("send")
    a.li(0, 0x04000400)
    a.label("word")
    a.mem(True, 1, 5, 4, pre=False)
    a.str_(1, 0)
    a.dp("sub", 6, 6, imm=1, s=True)
    a.b("word", cond=NE)
    a.li(0, 0x04000540)
    a.str_(7, 0)
    a.b("loop")
    a.pool()
    a.label("loads")
    lists = [[w for q in x.quads for w in polygon(q, at)] for x in these]
    for k, x in enumerate(these):
        a.word(lambda L, pc, k=k: L["list %d" % k])
        a.word(len(lists[k]))
        a.word(1 | x.wbuffer << 1 | x.disp << 16)
        a.word(x.captures)
    for k, words in enumerate(lists):
        a.label("list %d" % k)
        for w in words:
            a.word(w)
    for name, data in (("first", first), ("second", second), ("palette", PALETTE)):
        a.label(name)
        data += bytes(-len(data) % 4)
        for (w,) in struct.iter_unpack("<I", data):
            a.word(w)
    return a


def cartridge(these, period, prog=None):
    """prog: another program for the ARM9 in place of the loads' (tests/endings.py)."""
    c9, c7 = (prog or program(these, period)).assemble(), idle7().assemble()
    o7 = 0x200 + (len(c9) + 0x1FF & ~0x1FF)
    h = bytearray(0x200)
    h[:16] = b"GPULOADS\0\0\0\0NGPU"
    h[0x20:0x40] = struct.pack("<8I", 0x200, BASE9, BASE9, len(c9), o7, BASE7, BASE7, len(c7))
    h[0x80:0x84] = struct.pack("<I", o7 + 0x200)
    h[0x15C:0x15E] = struct.pack("<H", 0xCF56)          # what tools/rominfo.py knows a cartridge by (there is no logo in it)
    out = h + bytes(o7)
    out[0x200:0x200 + len(c9)] = c9
    out[o7:o7 + len(c7)] = c7
    return bytes(out)


# ---- the console's logs ----------------------------------------------------------------------------------------------
WHAT = [("fps", "FPS"), ("p95", "P95"), ("p99", "P99"), ("own", "GPU"), ("own95", "GPU P95"), ("g3d", "3D"), ("gscr", "screens"), ("g1x", "1x 3D"),
        ("layers", "layers"), ("capw", "a capture"), ("cappic", "its queue")]
MARGIN = 30                                             # VBlanks: the cartridge begins its count within so many of the start


def read(text, these=None, period=PERIOD):
    """(what the runs of a comparison must have in common, {load: its numbers}, what is wrong) of one log."""
    these = these or loads()
    parts, wrong, now, start = {}, [], [], None
    for ln in text.splitlines():
        m = re.match(r"\[ *(\d+):\d+ [^\]]*\] (speed|window|perf|gpu)", ln)
        if not m:
            continue
        if m[2] == "speed" and now:
            start, now = keep(parts, start, now), []
        now.append((int(m[1]), ln))
    if now:
        keep(parts, start, now)
    got = collections.defaultdict(list)
    for (a, b), lines in sorted(parts.items()):
        k = a // period
        if a < k * period + MARGIN or b > (k + 1) * period:
            continue                                    # (it has something of two loads)
        g = switch_logs.parse("\n".join(lines))
        if g["changed"] or not g["windows"] or g["own"] is None:
            wrong.append("VBlanks %d-%d: %s" % (a, b, "changed: " + g["changed"][0] if g["changed"] else '"Measure the GPU" was off'))
            continue
        got[these[k % len(these)].name].append(g)
    of = {}
    for x in these:
        if not got[x.name]:
            continue
        of[x.name] = {k: switch_logs.mean([g[k] for g in got[x.name] if g[k] is not None]) for k, _ in WHAT}
        seen = of[x.name]["layers"]
        if seen is None:
            wrong.append("%s: no fragment was counted: what was drawn is not known" % x.name)
        elif abs(seen - x.layers[1]) > 0.05 * x.layers[1] + 0.01:
            wrong.append("%s: %.3f layers shaded, %.3f asked for" % (x.name, seen, x.layers[1]))
    every = [g for v in got.values() for g in v]
    built = re.search(r"build: .*", text)
    how = {"build": built.group(0) if built else None, "compiler": compiler(text), "scale": sorted({g["scale"] for g in every}, key=str),
           "clocks": sorted({c for g in every for c in g["all_clocks"]}), "place": sorted({str(h) for g in every for h in g["how"]})}
    return how, of, wrong


def keep(parts, start, lines):
    end = lines[0][0]
    if start is not None:
        parts[start, end] = [ln for _, ln in lines]
    return end


def compiler(text):
    """The build line's words after the cartridge: the runtime's contract, the optimisation, the compiler."""
    m = re.search(r"build: [^\n]*?cartridge [^;]*;(.*)", text)
    return m.group(1).strip() if m else None


def compare(base, new, these=None):
    """({load: (verdict, the base's mean, the new one's)}, what forbids it): base and new are lists of read()'s."""
    these = these or loads()
    every = base + new
    wrong = ["the %s: %s" % (what, "; ".join(sorted({str(h[k]) for h, _, _ in every})))
             for k, what in (("compiler", "compilers differ"), ("scale", "resolutions differ"), ("clocks", "clocks differ"), ("place", "places differ"))
             if len({str(h[k]) for h, _, _ in every}) != 1 or any(len(h[k]) != 1 for h, _, _ in every if isinstance(h[k], list) and h[k])]
    wrong += [w for _, _, bad in every for w in bad]
    out = {}
    for x in these:
        a, b = ([of[x.name]["own"] for _, of, _ in side if x.name in of] for side in (base, new))
        if len(a) < 3 or len(b) < 3:
            out[x.name] = "not checked", switch_logs.mean(a), switch_logs.mean(b)
            continue
        p, q = sum(a) / len(a), sum(b) / len(b)
        far = abs(q - p) > 0.02 * p
        apart = min(b) > max(a) if q > p else max(b) < min(a)
        out[x.name] = "as before" if not far else "again" if not apart else "SLOWER" if q > p else "faster", p, q
    return out, wrong


def said(paths):
    out = []
    for p in paths:
        with open(p, encoding="utf-8", errors="replace") as f:
            out.append(read(f.read()))
    return out


# ---- the check -------------------------------------------------------------------------------------------------------
def played(out, name, jobs, period, these, prog=None):
    """The cartridge built with the headless host: (the program, the cartridge)."""
    core = build.core() or sys.exit("the recompiler is not built: bash core/build.sh")
    rom, code, made = (os.path.join(out, name + x) for x in (".nds", "-code", "-build"))
    with open(rom, "wb") as f:
        f.write(cartridge(these, period, prog))
    subprocess.run([core, "recompile", rom, "--out", code, "--jobs", "1"], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["cmake", "-G", "Ninja", "-S", os.path.join(ROOT, "platform", "headless"), "-B", made, "-DRECOMP_DIR=" + code, "-DCMAKE_BUILD_TYPE=None"],
                   check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["ninja", "-C", made, "-j", str(jobs)], check=True, stdout=subprocess.DEVNULL)
    return os.path.join(made, "headless"), rom


class Checks:
    def __init__(self):
        self.run = self.failed = 0

    def __call__(self, what, got, want):
        self.run += 1
        if got != want:
            self.failed += 1
            print("FAILED: %s: %s, not %s" % (what, got, want), flush=True)


def counts(check, jobs):
    these, period = loads(), 8
    with tempfile.TemporaryDirectory(prefix="nds-nx-loads-") as out:
        exe, rom = played(out, "loads", jobs, period, these)
        shots = [k * period + 6 for k in range(len(these))]

        def go(n):
            d = os.path.join(out, "run%d" % n)
            os.mkdir(d)
            p = subprocess.run([exe, rom, str(shots[-1] + period)], capture_output=True, text=True, check=True, timeout=120,
                               env=runenv.clean(NDS_OUT=d, NDS_SHOTS=",".join(map(str, shots)), NDS_DUMP_3D=1, NDS_2D_THREADS=0,
                                                NDS_PEEK=",".join("%X" % (RES + 4 + 4 * k) for k in range(len(these)))))
            files = [os.path.join(d, "%d.3d" % s) for s in shots]
            sums = []
            for x in files:
                with open(x, "rb") as f:
                    sums.append(hashlib.sha256(f.read()).hexdigest())
            return files, sums, [int(x, 16) for x in re.findall(r"^peek \w+ (\w+)$", p.stdout, re.M)]
        with concurrent.futures.ThreadPoolExecutor(3) as ex:
            exe2 = ex.submit(gxwork.counter)
            (files, sums, captures), again = ex.map(go, range(2))
            count = exe2.result()
            by_scale = dict(zip((1, 5), ex.map(lambda s: gxwork.count(count, s, files), (1, 5))))
        shutil.rmtree(os.path.dirname(count))
        check("twice the same 3D jobs and captures", (sums, captures), again[1:])
        check("every load another job", len(set(sums)) >= len(these) - 3, True)      # (the captured ones draw what others do)
        for scale, got in by_scale.items():
            for x, j in zip(these, got):
                f = [round(sum(getattr(p, k) for p in j.polys) / j.pixels, 4) for k in ("covered", "shaded", "near", "drawn")]
                check("%s, %dx: layers covered, shaded, near, drawn" % (x.name, scale), f, [round(float(v), 4) for v in x.layers])
                check("%s, %dx: draws, and the depth" % (x.name, scale), (j.runs, j.wbuffer), (x.draws, x.wbuffer))
                check("%s, %dx: the texture" % (x.name, scale), {gxwork.fmt(p, j.disp) for p in j.polys}, {x.quads[0].fmt})
        check("captures begun", [abs(c - (period / x.captures if x.captures else 0)) <= 1 for c, x in zip(captures, these)], [True] * len(these))
        check("... and by which loads", [c > 0 for c in captures], [x.captures > 0 for x in these])


def console_log(ms, clocks="1020/307/1331", scale=5, compiler="runtime contract 1; -O2; gcc", layers=None, changed="nothing changed", measured=True, only=None):
    """A log as the console writes it (made up): every load's picture takes ms(its number) of the GPU."""
    out = ["[    0:000 -] build: 0123456789ab; commit abc; cartridge NGPU rev 0, sha256 00; " + compiler]
    v = 0
    while v < PERIOD * (len(loads()) if only is None else only):
        v += 590
        k = (v - 590) // PERIOD
        x = loads()[k % len(loads())]
        whole = v - 590 >= k * PERIOD + MARGIN and v <= (k + 1) * PERIOD
        took = ms(k) if whole else 99.0                 # (a window of two loads: its time is neither's)
        out += ["[%d:192 -] speed: 59.8 FPS, the longest frame 17.0 ms (0 of the last 10 s below 58); a frame: game 2.0 ms, drawing 0.6, GPU waited for 1.0; "
                "3D %dx; CPU/GPU/memory %s MHz; handheld, the 3D's scale fixed; in 10 s: 59.80 FPS, game 2.00 ms, GPU 1.00 ms" % (v, scale, clocks),
                "[%d:192 -] window: 590 frames in 9.87 s: 59.80 FPS on average; from one to the next 16.720 ms, P95 16.900, P99 17.100, the longest 17.900; %s" % (v, changed)]
        if measured:
            out += ["[%d:192 -] gpu, 590 pictures: %.3f ms a frame with the captures; a picture %.3f ms on average, P95 %.3f, P99 %.3f; the slowest 9.000 (at VBlank 1: 3D 1.000)"
                    % (v, took, took, took, took)]
            if layers != "none":
                out += ["[%d:192 -] gpu fragments, pictures: %.3f layers shaded, 1.000 passed (1 and 1 of 1 pixels)" % (v, (layers or (lambda x: x.layers[1]))(x))]
    return "\n".join(out) + "\n[%d:192 -] exit: NORMAL_EXIT\n" % v


def finished(check, jobs):
    """passes(): each scene asks for what it says (its colours are looked at on the console)."""
    these, period = passes(), 8
    with tempfile.TemporaryDirectory(prefix="nds-nx-passes-") as out:
        exe, rom = played(out, "passes", jobs, period, these)
        shots = [k * period + 6 for k in range(len(these))]
        subprocess.run([exe, rom, str(shots[-1] + period)], stdout=subprocess.DEVNULL, check=True, timeout=120,
                       env=runenv.clean(NDS_OUT=out, NDS_SHOTS=",".join(map(str, shots)), NDS_DUMP_3D=1, NDS_2D_THREADS=0))
        count = gxwork.counter()
        try:
            got = gxwork.count(count, 1, [os.path.join(out, "%d.3d" % s) for s in shots])
        finally:
            shutil.rmtree(os.path.dirname(count))
        for x, j in zip(these, got):
            check("%s: DISP3DCNT, the depth, the polygons" % x.name, (j.disp, j.wbuffer, len(j.polys)), (x.disp, x.wbuffer, len(x.quads)))
            check("%s: layers" % x.name, round(sum(p.shaded for p in j.polys) / j.pixels, 4), round(x.layers[1], 4))


def rules(check):
    names = [x.name for x in loads()]
    how, of, wrong = read(console_log(lambda k: 2 + k))
    check("each load's windows are its own", {n: round(v["own"], 3) for n, v in of.items()}, {n: 2.0 + k for k, n in enumerate(names)})
    check("nothing wrong with it", (wrong, how["scale"], how["clocks"], how["place"]), ([], [5], ["1020/307/1331"], ["handheld, fixed"]))
    check("layers that are not the load's are told", len(read(console_log(lambda k: 2, layers=lambda x: x.layers[1] * 1.2))[2]), len(names))
    check("no fragment counted: told of each", len(read(console_log(lambda k: 2, layers="none"))[2]), len(names))
    check("not measured: told, and no load", [bool(read(console_log(lambda k: 2, measured=False))[k]) for k in (1, 2)], [False, True])
    check("changed in a window: told, and no load", [bool(read(console_log(lambda k: 2, changed="changed: clocks"))[k]) for k in (1, 2)], [False, True])

    def side(*ms, **k):
        return [read(console_log(m if callable(m) else lambda _, m=m: m, **k)) for m in ms]
    base = side(10.0, 10.1, 10.2)

    def verdicts(new, of=base):
        got, bad = compare(of, new)
        return {v for v, _, _ in got.values()}, bool(bad)
    check("a build and itself", verdicts(base), ({"as before"}, False))
    check("a little more, within the spread", verdicts(side(10.0, 10.15, 10.25)), ({"as before"}, False))
    check("slower", verdicts(side(10.6, 10.7, 10.8)), ({"SLOWER"}, False))
    check("faster", verdicts(side(9.0, 9.1, 9.2)), ({"faster"}, False))
    check("the mean over, the runs overlapping", verdicts(side(10.1, 10.9, 11.0)), ({"again"}, False))
    check("two runs are not enough", verdicts(side(10.6, 10.7)), ({"not checked"}, False))
    check("no run at all", verdicts([]), ({"not checked"}, False))
    one = compare(base, side(*[lambda k, d=d: 10.1 + d + 3 * (k == 5) for d in (-.1, 0, .1)]))[0]
    check("one load dearer: that one alone", [n for n, v in one.items() if v[0] == "SLOWER"], [names[5]])
    cut = compare(base, side(10.0, 10.1, 10.2, only=4))[0]
    check("runs cut short: the loads never reached are not checked", {n for n, v in cut.items() if v[0] == "not checked"}, set(names[4:]))
    for what, k in (("clocks", {"clocks": "1020/460/1331"}), ("resolution", {"scale": 4}), ("compiler", {"compiler": "runtime contract 1; -O1; gcc"})):
        check("another %s: refused" % what, verdicts(side(10.0, 10.1, 10.2, **k))[1], True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rom")
    ap.add_argument("--passes")
    ap.add_argument("--log", nargs="+")
    ap.add_argument("--base", nargs="+")
    ap.add_argument("--new", nargs="+")
    ap.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 4))
    a = ap.parse_args()
    if a.rom or a.passes:
        these, period = (loads(), PERIOD) if a.rom else (passes(), PASS)
        with open(a.rom or a.passes, "wb") as f:
            f.write(cartridge(these, period))
        for k, x in enumerate(these):
            print("%3d s  %s" % (k * period // 60, x.name))
        return 0
    if a.log:
        bad = False
        for path, (how, of, wrong) in zip(a.log, said(a.log)):
            bad = bad or bool(wrong) or not of
            print("== %s: %s" % (path, how))
            gxwork.table([[x.name, "%.3g" % x.layers[1]] + [switch_logs.num(of[x.name][k], "%.3f") if x.name in of else "not checked" for k, _ in WHAT] for x in loads()],
                         ["(ms a frame)", "asked for"] + [t for _, t in WHAT])
            for w in wrong:
                print("  WRONG: " + w)
        return bad
    if a.base or a.new:
        got, wrong = compare(said(a.base or []), said(a.new or []))
        for w in wrong:
            print("NOT TO BE COMPARED: " + w)
        if wrong:
            return 2
        gxwork.table([[n, v, switch_logs.num(p, "%.3f"), switch_logs.num(q, "%.3f")] for n, (v, p, q) in got.items()], ["the GPU's time a frame, ms", "", "base", "new"])
        return any(v == "SLOWER" for v, _, _ in got.values())
    check = Checks()
    rules(check)
    counts(check, a.jobs)
    finished(check, a.jobs)
    print("cases: %d run, %d failed" % (check.run, check.failed))
    print("gpu_loads: %s" % ("FAILED" if check.failed else "each load is what it says"))
    return check.failed != 0


if __name__ == "__main__":
    sys.exit(main())
