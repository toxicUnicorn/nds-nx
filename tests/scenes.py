"""Small pictures whose every colour is known: the 2D's blending and windows, the 3D jobs the runtime makes, what
melonDS draws of them, and how often the 3D changes.

    python tests/scenes.py [blend|jobs|raster|pace ...] [--jobs N] [--out DIR]

Needs g++ and core/bin/nds-core (Linux or WSL). One cartridge is made here: its ARM9 plays one of the scenes below, a
list of register and memory writes, the one the buttons held at its start name. It is built with the headless host.

  blend    two layers (red over blue) blended, brightened and darkened, windows, sprites with an alpha of their own; the
           ARM9 captures the picture into VRAM, reads it back and says PASS or FAIL itself. Recompiled with the 2D on
           0, 1 and 2 threads, and interpreted: one result, one checksum. Then gpu2d_compose alone (tests/scenes.cpp)
  jobs     the 3D job (gx_dump_job): its polygons, their order, kinds and corners. Nothing is drawn
  raster   those jobs drawn by melonDS's software renderer (tools/mdsrun's ref3d): translucent polygons, shadows, depth
  pace     which VBlanks bring a new 3D picture, by a schedule; the average cannot tell 2, 2 from 1, 3: the list does

Three things that are not one another: that the runtime asked for the right picture (jobs), that the job describes it
(raster), and that the Switch draws it, which nothing here looks at. "New 3D pictures" are not "new pictures": a change
of the 2D alone is none.

melonDS's part needs mdsrun and ref3d (tools/mdsrun/CMakeLists.txt) in $NDS_MDSRUN, or ~/nds-work/mdsrun. Where they
are not, it is counted as incomplete. blend and pace are held to melonDS too, by the same cartridge.

The colours wanted are worked out by hand from GBATEK (blending: (a * EVA + b * EVB) / 16, 3D alpha n as n + 1 of 32)
with the rounding of melonDS's source, never taken from what was seen."""
import argparse
import collections
import concurrent.futures
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "tests"), os.path.join(ROOT, "tools"), ROOT]
import build                                            # noqa: E402
import runenv                                           # noqa: E402
from roms import BASE7, BASE9, EQ, FAIL, GE, HOST, LT, NE, PASS, RES, RT, RUNTIME, Prog, idle7     # noqa: E402
from vsmelon import read_png                            # noqa: E402

BUTTONS = "A B SELECT START RIGHT LEFT UP DOWN R L".split()
MDSRUN = os.environ.get("NDS_MDSRUN") or os.path.expanduser("~/nds-work/mdsrun")
SHOT = 20                                               # the frame a still scene is looked at (it is there from about 10 on)
RED, GREEN, BLUE, WHITE = 0x001F, 0x03E0, 0x7C00, 0x7FFF


class Count:
    run = failed = skipped = incomplete = 0

    def check(self, what, got, want):
        self.run += 1
        if got != want:
            self.failed += 1
            print("FAILED: %s: %s, not %s" % (what, got, want), flush=True)
        return got == want

    def known(self, what, got, want, theirs):
        """A difference from melonDS that is known: skipped while it is as it was, a failure once it is gone or another."""
        if got == theirs != want:
            self.skip(1, "KNOWN difference: %s: melonDS %s, we %s" % (what, theirs, want))
        else:
            self.check("%s: no longer the known difference (melonDS %s, we %s), melonDS now" % (what, theirs, want), got, theirs)

    def missing(self, n, why):
        """Not compared, for want of a tool."""
        self.incomplete += n
        print("incomplete: %d, %s" % (n, why), flush=True)

    def skip(self, n, why):
        self.skipped += n
        print("skipped: %d, %s" % (n, why), flush=True)


# ---- the cartridge -----------------------------------------------------------------------------------------
class Scene:
    """What the ARM9 does, a list of steps of four words: (what, address, value, how many or the value wanted)."""
    END, W32, W16, FILL, VBL, CHECK, WAIT = range(7)

    def __init__(self, name):
        self.name, self.steps, self.pixels = name, [], []

    def w32(self, a, v):
        self.steps.append((self.W32, a, v & 0xFFFFFFFF, 0))

    def w16(self, a, v):
        self.steps.append((self.W16, a, v, 0))

    def fill(self, a, v, words):
        self.steps.append((self.FILL, a, v, words))

    def vblanks(self, n):
        self.steps.append((self.VBL, n, 0, 0))

    def wait(self, a, mask, want):
        self.steps.append((self.WAIT, a, mask, want))

    def pixel(self, x, y, want):
        """The captured pixel must be this word."""
        self.steps.append((self.CHECK, CAPTURED + (y * 256 + x) * 2, want, 0))
        self.pixels.append((x, y, want))


def program(scenes):
    """The ARM9: after 3 VBlanks the buttons name a scene (its number from 1, in binary); its steps, one by one. RES: PASS
    or FAIL at the end, how many pixels were looked at, each as it was."""
    a = Prog(BASE9)
    a.put(RES, 0)
    a.dp("mov", 7, imm=3)
    a.label("boot")
    vblank(a, "b")
    a.dp("sub", 7, 7, imm=1, s=True)
    a.b("boot", cond=NE)
    a.li(0, 0x04000130)
    a.word(0xE1D010B0)                                  # ldrh r1, [r0]
    a.li(2, 0x3FF)
    a.dp("bic", 1, 2, rm=1)
    a.dp("cmp", rn=1, imm=0)
    a.b("end", cond=EQ)
    a.li(4, "scenes")
    a.dp("add", 4, 4, rm=1, shift="lsl", amount=2)
    a.ldr(4, 4, -4)                                     # r4: the next step
    a.li(5, RES + 8)                                    # r5: where the next pixel seen goes
    a.dp("mov", 6, imm=0)                               # r6: how many were wrong
    a.label("next")
    a.ldm(True, 4, [0, 1, 2, 3], wb=True)               # r0: what, r1: address, r2, r3
    for k, to in ((Scene.W32, "w32"), (Scene.W16, "w16"), (Scene.FILL, "fill"), (Scene.VBL, "vbl"), (Scene.CHECK, "check"), (Scene.WAIT, "until")):
        a.dp("cmp", rn=0, imm=k)
        a.b(to, cond=EQ)
    a.li(0, RES + 8)                                    # the end: the count, then the verdict
    a.dp("sub", 1, 5, rm=0)
    a.dp("mov", 1, rm=1, shift="lsr", amount=2)
    a.str_(1, 0, -4)
    a.dp("cmp", rn=6, imm=0)
    a.li(1, PASS)
    a.li(1, FAIL, cond=NE)
    a.str_(1, 0, -8)
    a.label("end")
    a.b("end")
    a.label("w32")
    a.str_(2, 1)
    a.b("next")
    a.label("w16")
    a.strh(2, 1)
    a.b("next")
    a.label("fill")
    a.mem(False, 2, 1, 4, pre=False)
    a.dp("sub", 3, 3, imm=1, s=True)
    a.b("fill", cond=NE)
    a.b("next")
    a.label("vbl")
    a.dp("mov", 7, rm=1)
    a.label("vbl1")
    vblank(a, "v")
    a.dp("sub", 7, 7, imm=1, s=True)
    a.b("vbl1", cond=NE)
    a.b("next")
    a.label("until")
    a.ldr(0, 1)
    a.dp("and", 0, 0, rm=2)
    a.dp("cmp", rn=0, rm=3)
    a.b("until", cond=NE)
    a.b("next")
    a.label("check")
    a.word(0xE1D100B0)                                  # ldrh r0, [r1]
    a.mem(False, 0, 5, 4, pre=False)
    a.dp("cmp", rn=0, rm=2)
    a.dp("add", 6, 6, imm=1, cond=NE)
    a.b("next")
    a.pool()
    a.label("scenes")
    for k in range(len(scenes)):
        a.word(lambda L, pc, k=k: L["s%d" % k])
    for k, s in enumerate(scenes):
        a.label("s%d" % k)
        for step in s.steps + [(Scene.END, 0, 0, 0)]:
            for w in step:
                a.word(w)
    return a


def vblank(a, name):
    """Until the next VBlank starts: out of this one first. r0-r1."""
    for to, cond in ((name + "out", GE), (name + "in", LT)):
        a.label(to)
        a.li(0, 0x04000006)
        a.word(0xE1D010B0)                              # ldrh r1, [r0]
        a.dp("cmp", rn=1, imm=192)
        a.b(to, cond=cond)


def cartridge(scenes):
    c9, c7 = program(scenes).assemble(), idle7().assemble()
    o7 = 0x200 + (len(c9) + 0x1FF & ~0x1FF)
    h = bytearray(0x200)
    h[:16] = b"SCENES\0\0\0\0\0\0NXTS"
    h[0x20:0x40] = struct.pack("<8I", 0x200, BASE9, BASE9, len(c9), o7, BASE7, BASE7, len(c7))
    h[0x80:0x84] = struct.pack("<I", o7 + 0x200)
    out = h + bytes(o7)
    out[0x200:0x200 + len(c9)] = c9
    out[o7:o7 + len(c7)] = c7
    return bytes(out)


class Machine:
    """The cartridge, built; its runs."""

    def __init__(self, scenes, out, jobs, host3d=None):
        """host3d: a file with a 3D for the headless host, which has none (tests/captures.cpp)."""
        self.scenes, self.out, self.number = scenes, out, {s.name: k + 1 for k, s in enumerate(scenes)}
        if len(self.number) != len(scenes):
            raise ValueError("two scenes of one name")
        core = build.core() or sys.exit("the recompiler is not built: bash core/build.sh")
        self.rom, code, objs = (os.path.join(out, x) for x in ("scenes.nds", "code", "obj"))
        os.makedirs(objs, exist_ok=True)
        data = cartridge(scenes)
        with open(self.rom, "wb") as f:
            f.write(data)
        self.crc = zlib.crc32(data)
        subprocess.run([core, "recompile", self.rom, "--out", code, "--jobs", "1"], check=True, stdout=subprocess.DEVNULL)
        srcs = ([os.path.join(RT, s + ".cpp") for s in RUNTIME] + [os.path.join(HOST, "coro_x64.cpp"), os.path.join(HOST, "host.cpp")]
                + [os.path.join(code, f) for f in sorted(os.listdir(code)) if f.endswith(".cpp")] + [os.path.join(ROOT, "tests", "scenes.cpp")]
                + ([host3d] if host3d else []))

        def obj(k):
            o = os.path.join(objs, "%d.o" % k)
            subprocess.run(["g++", "-O1", "-std=c++20", "-w", "-DNDS_CHECKED", "-DNDS_NO_DEBUG", *(["-DNDS_HOST_3D"] if host3d else []), "-I" + RT, "-c", srcs[k], "-o", o], check=True)
            return o
        with concurrent.futures.ThreadPoolExecutor(jobs) as ex:
            made = dict(zip((os.path.basename(s) for s in srcs), ex.map(obj, range(len(srcs)))))
        host, compose, own3d = made.pop("host.cpp"), made.pop("scenes.cpp"), [made.pop(os.path.basename(host3d))] if host3d else []
        self.exe, self.compose = os.path.join(out, "headless"), os.path.join(out, "compose")
        for exe, own in ((self.exe, [host, *own3d]), (self.compose, [compose])):
            subprocess.run(["g++", *own, *made.values(), "-lpthread", "-o", exe], check=True)

    def held(self, scene):
        n = self.number[scene.name]
        return "1:%s:100000" % "+".join(b for k, b in enumerate(BUTTONS) if n >> k & 1)

    def go(self, scene, frames, way="recompiled", threads=0, **env):
        """(what it printed, its folder)"""
        d = tempfile.mkdtemp(prefix="run-", dir=self.out)
        if way == "interpreted":
            env["NDS_INTERP"] = 1
        p = subprocess.run([self.exe, self.rom, str(frames), self.held(scene)], capture_output=True, text=True, timeout=120,
                           env=runenv.clean(NDS_OUT=d, NDS_2D_THREADS=threads, **env))
        f = runenv.facts(p.stdout)
        if p.returncode or f["mode"] != way or bool(f["native"]) != (way == "recompiled"):
            raise RuntimeError("%s, %s: exit code %d, %s: %s" % (scene.name, way, p.returncode, f, (p.stdout + p.stderr)[-400:]))
        return p.stdout, d

    def melonds(self, scene, frames, **env):
        """The same cartridge and buttons in melonDS: its folder."""
        d = tempfile.mkdtemp(prefix="melonds-", dir=self.out)
        subprocess.run([os.path.join(MDSRUN, "mdsrun"), self.rom, str(frames), self.held(scene)], check=True, capture_output=True, timeout=300,
                       env=runenv.clean(NDS_OUT=d, **env))
        return d


# ---- blend: the 2D ----------------------------------------------------------------------------------------
CAPTURED = 0x06860000                                   # bank D, in the LCDC's window
FIRST, SECOND, ALPHA, BRIGHTER, DARKER = 1, 1 << 9, 1 << 6, 2 << 6, 3 << 6      # BLDCNT: BG0 first, BG1 second


def flat(name, bldcnt=0, eva=0, evb=0, evy=0, top=RED, layers=0x300, order=(0, 1), more=lambda s: None):
    """BG0, all of colour `top`, over BG1, all blue, over a green backdrop; captured whole into bank D (the tiles are in A,
    the sprites' in B)."""
    s = Scene(name)
    s.w16(0x04000304, 0x820F)                           # POWCNT1
    s.w32(0x04000240, 0x80008281)                       # VRAMCNT: A backgrounds, B sprites, D the LCDC's
    s.w32(0x05000000, GREEN | top << 16)
    s.w32(0x05000004, BLUE)
    s.w32(0x05000200, RED << 16)
    s.fill(0x07000000, 0x200, 256)                      # every sprite off
    s.fill(0x06000000, 0, 8)
    s.fill(0x06000020, 0x11111111, 8)                   # tile 1: colour 1, tile 2: colour 2
    s.fill(0x06000040, 0x22222222, 8)
    s.fill(0x06004000, 0x00010001, 512)                 # BG0's map, BG1's
    s.fill(0x06004800, 0x00020002, 512)
    s.w16(0x04000008, 0x0800 | order[0])
    s.w16(0x0400000A, 0x0900 | order[1])
    s.w16(0x04000050, bldcnt)
    s.w16(0x04000052, eva | evb << 8)
    s.w16(0x04000054, evy)
    more(s)
    s.w32(0x04000000, 0x00010000 | layers)              # DISPCNT: graphics, mode 0, no 3D
    s.vblanks(1)
    s.w32(0x04000064, 0x80330010)                       # DISPCAPCNT: source A, 256x192, into bank D
    s.wait(0x04000064, 0x80000000, 0)
    return s


def sprite(kind, attr2):
    """A red 32x32 sprite at 112, 80: 1 semi-transparent (tiles), 3 a bitmap."""
    def more(s):
        s.fill(0x06400000, 0x11111111, 128)
        s.fill(0x06401000, 0x801F801F, 512)             # (the bitmap: 128 bytes a step from the sprites' start, 32)
        s.w32(0x07000000, 80 | kind << 10 | (0x8000 | 112) << 16)
        s.w16(0x07000004, attr2)
    return more


def window(x1, x2, y1=0, y2=192):
    """Window 0: all layers and no effects in it, effects outside."""
    def more(s):
        s.w16(0x04000040, x1 << 8 | x2)
        s.w16(0x04000044, y1 << 8 | y2)
        s.w16(0x04000048, 0x1F)
        s.w16(0x0400004A, 0x3F)
    return more


def blends():
    out = []

    def add(pixels, *a, **k):
        s = flat(*a, **k)
        for p in pixels if isinstance(pixels, list) else [(0, 0, pixels), (128, 96, pixels), (255, 191, pixels)]:
            s.pixel(*p)
        out.append(s)
    on = FIRST | SECOND | ALPHA
    add(0xBC0F, "8/8", on, 8, 8)
    add(0xFC1F, "16/16", on, 16, 16)
    add(0x801F, "16/0", on, 16, 0)
    add(0xFC00, "0/16", on, 0, 16)
    add(0x801F, "31/0, held to 16/0", on, 31, 0)
    add(0x800F, "31/0 of a darker red, held to 16/0", on, 31, 0, top=15)       # (full red would stop at 31 anyway)
    add(0xFFFF, "16/8, white over blue, held to 31", on, 16, 8, top=WHITE)       # the blue: 63 + 31 of 63
    add(0x8004, "a dark red, darker by 1", FIRST | DARKER, evy=1, top=5)        # 5 - 5 / 16 = 4.7
    add(0x8004, "2/0, a half added", on, 2, 0)          # 62 * 2 / 16 = 7.75 of 63: 8, the 5-bit 4
    add(0x8000, "0/0", on, 0, 0)
    add(0xBDEF, "black, brighter by 8", FIRST | BRIGHTER, evy=8, top=0)
    add(0xFFFF, "black, brighter by 16", FIRST | BRIGHTER, evy=16, top=0)
    add(0xBDEF, "white, darker by 8", FIRST | DARKER, evy=8, top=WHITE)
    add(0x8000, "white, darker by 16", FIRST | DARKER, evy=16, top=WHITE)
    add(0xFFFF, "black, brighter by 31, held to 16", FIRST | BRIGHTER, evy=31, top=0)
    add(0x8000, "white, darker by 31, held to 16", FIRST | DARKER, evy=31, top=WHITE)
    # what must not blend: the layer below no second target, the one above no first; and the layers the other way round
    add(0x801F, "8/8, no second target", FIRST | ALPHA, 8, 8)
    add(0x801F, "8/8, no first target", SECOND | ALPHA, 8, 8)
    add(0xFC00, "16/0, the layers changed over", 0x0303 | ALPHA, 16, 0, order=(1, 0))
    # sprites over BG1 (BG0 off): the sprite's middle, its corners, and the pixels beside them
    edge = [(112, 80), (143, 111), (128, 96)], [(111, 80), (144, 111), (112, 79), (143, 112)]

    def over(c):
        return [(x, y, c) for x, y in edge[0]] + [(x, y, 0xFC00) for x, y in edge[1]]
    add(over(0xBC0F), "a semi-transparent sprite, no effect chosen", SECOND, 8, 8, layers=0x1210, more=sprite(1, 0))
    add(over(0x801F), "a semi-transparent sprite, no second target", 0, 8, 8, layers=0x1210, more=sprite(1, 0))
    add(over(0xBC0F), "a bitmap sprite, alpha 7", SECOND, layers=0x1250, more=sprite(3, 7 << 12 | 32))
    add(over(0x801F), "a bitmap sprite, alpha 15", SECOND, layers=0x1250, more=sprite(3, 15 << 12 | 32))
    add(over(0xFC00), "a bitmap sprite, alpha 0", SECOND, layers=0x1250, more=sprite(3, 32))
    # windows: red where the effects are off, blended outside
    r, b = 0x801F, 0xBC0F
    add([(63, 96, b), (64, 96, r), (191, 96, r), (192, 96, b), (128, 47, b), (128, 48, r), (128, 143, r), (128, 144, b)],
        "a window", on, 8, 8, layers=0x2300, more=window(64, 192, 48, 144))
    add([(239, 96, b), (240, 96, r), (255, 96, r), (0, 96, r), (15, 96, r), (16, 96, b)],
        "a window over the side", on, 8, 8, layers=0x2300, more=window(240, 16))
    # mosaic: each block is its first line's leftmost pixel, from the screen's corner on, wherever the layer or the sprite is
    def patterned(size, then=lambda s: None, at=0x06000020):
        """Tile 1, a colour of its own for each pixel of a row and another start for each row; MOSAIC."""
        def more(s):
            for k in range(1, 8):
                s.w16(0x05000000 + 2 * k, shade(k))
                s.w16(0x05000200 + 2 * k, shade(k))
            s.w16(0x0500001E, BLUE)                     # (BG1, all blue still: by a colour of its own)
            s.fill(0x06000040, 0xFFFFFFFF, 8)
            for row in range(8):
                s.w32(at + 4 * row, sum(colour(x, row) << 4 * x for x in range(8)))
            s.w16(0x0400004C, size)
            then(s)
        return more

    def shade(k):
        return k * 4 | (31 - k * 4) << 5 | 0x0400

    def colour(x, row):                                 # (0, a hole, in each row)
        return (x + 3 * row) % 8

    def seen(x, y):
        c = colour(x & 7, y & 7)
        return 0x8000 | (shade(c) if c else BLUE)
    spots = [(0, 0), (1, 0), (3, 0), (4, 0), (7, 2), (5, 3), (130, 97), (131, 98), (133, 100), (254, 190), (255, 191)]
    add([(x, y, seen(x - x % 4, y - y % 3)) for x, y in spots], "a background's mosaic, 4 by 3", layers=0x300, order=(0, 1),
        more=patterned(0x0023, lambda s: s.w16(0x04000008, 0x0840)))
    add([(x, y, seen(x - x % 4 + 3, y - y % 3 + 5)) for x, y in spots], "... scrolled by 3 and 5", more=patterned(
        0x0023, lambda s: (s.w16(0x04000008, 0x0840), s.w32(0x04000010, 5 << 16 | 3))))
    add([(x, y, seen(x, y)) for x, y in spots], "... of a background not asked for it", more=patterned(0x0023))
    add([(x, y, seen(x, y)) for x, y in spots], "... of one pixel", more=patterned(0xFF00, lambda s: s.w16(0x04000008, 0x0840)))

    def small(x0, y0, extra=0, flag=0x1000):
        """A sprite of 8x8 with that tile, over BG1."""
        def then(s):
            s.w32(0x07000000, y0 | flag | extra | x0 << 16)
            s.w16(0x07000004, 1)
        return then

    def of_sprite(x, y, x0, y0, w, h):
        # (a pixel beside the sprite is no part of a block; the block's first pixel in it, its first line or the sprite's)
        if not (x0 <= x < x0 + 8 and y0 <= y < y0 + 8):
            return 0x8000 | BLUE
        return seen(max(x - x % w, x0) - x0, max(y - y % h, y0) - y0)
    near = [(x, y) for x in (112, 113, 115, 116, 117, 119, 120, 121) for y in (80, 81, 82, 83, 85, 88)]
    add([(x, y, of_sprite(x, y, 112, 80, 4, 3)) for x, y in near], "a sprite's mosaic, 4 by 3", layers=0x1210,
        more=patterned(0x2300, small(112, 80), at=0x06400020))
    add([(x, y, of_sprite(x, y, 113, 81, 4, 3)) for x, y in near], "... of one that begins within a block", layers=0x1210,
        more=patterned(0x2300, small(113, 81), at=0x06400020))
    add([(x, y, of_sprite(x, y, 113, 81, 1, 1)) for x, y in near], "... of a sprite not asked for it", layers=0x1210,
        more=patterned(0x2300, small(113, 81, flag=0), at=0x06400020))
    # the cartridge's own verdict must be able to say FAIL: one pixel wanted a step too red
    add([(0, 0, 0xBC0F), (128, 96, 0xBC10)], WRONG, on, 8, 8)
    return out


# Brighter: GBATEK gives a + (31 - a) * EVY and no rounding. We cut (gpu2d.cpp, brighter), melonDS adds a half first
# (GPU2D_Soft.cpp: ColorBrightnessUp(val1, EVY, 0x8)), so half of 63 is 31 here and 32 there.
KNOWN = {"black, brighter by 8": 0xC210}
WRONG = "8/8, a wrong colour wanted"


def wrong(name, pixels, seen):
    """The pixels that are not as wanted."""
    return ["%s, pixel %d, %d: %04X, not %04X" % (name, x, y, g, w) for (x, y, w), g in zip(pixels, seen) if g != w]


def blend(m, n):
    names = [s for s in m.scenes if s.pixels]
    ways = [("recompiled", 0), ("recompiled", 1), ("recompiled", 2), ("interpreted", 0)]

    def words(raw, s):
        return struct.unpack_from("<%dI" % (2 + len(s.pixels)), raw)

    def ours(job):
        s, (way, threads) = job
        text, _ = m.go(s, 41, way, threads, NDS_PEEK=",".join("%X" % (RES + 4 * k) for k in range(2 + len(s.pixels))))
        seen = b"".join(struct.pack("<I", int(x, 16)) for x in re.findall(r"^peek \w+ (\w+)", text, re.M))
        return words(seen, s), re.search(r"2D (\w+)", text)[1]

    def theirs(s):
        with open(os.path.join(m.melonds(s, 41), "main.bin"), "rb") as f:
            f.seek(RES & 0x3FFFFF)
            return words(f.read(4 * (2 + len(s.pixels))), s)
    jobs = [(s, w) for s in names for w in ways]
    with concurrent.futures.ThreadPoolExecutor(m.jobs) as ex:
        got = dict(zip([(s.name, w) for s, w in jobs], ex.map(ours, jobs)))
        ref = dict(zip([s.name for s in names], ex.map(theirs, names))) if m.has_melonds else {}
    for s in names:
        want = [w for _, _, w in s.pixels]
        verdict = PASS
        if s.name == WRONG:                             # (its second pixel as it is, and FAIL)
            verdict, want = FAIL, [want[0], 0xBC0F]
            n.check("a wrong colour is told, and where", wrong(s.name, s.pixels, got[s.name, ways[0]][0][2:]), ["%s, pixel 128, 96: BC0F, not BC10" % WRONG])
        pixels = [(x, y, w) for (x, y, _), w in zip(s.pixels, want)]
        runs = [("%s, %d threads" % w, got[s.name, w][0]) for w in ways] + ([("melonDS", ref[s.name])] if m.has_melonds else [])
        for run, seen in runs:
            if run == "melonDS" and s.name in KNOWN:
                n.known(s.name, {"%04X" % x for x in seen[2:]}, {"%04X" % x for x in want}, {"%04X" % KNOWN[s.name]})
                continue
            n.check("%s (%s)" % (s.name, run), wrong(s.name, pixels, seen[2:]), [])
            n.check("%s (%s): its own verdict, and how many pixels" % (s.name, run), ("%08X" % seen[0], seen[1]), ("%08X" % verdict, len(want)))
        n.check("%s: one picture, however it is run" % s.name, len({got[s.name, w][1] for w in ways}), 1)
    sums = {s.name: got[s.name, ways[0]][1] for s in names}
    n.check("the pictures differ from each other (window and sprite)", sums["a window"] != sums["a window over the side"], True)
    print("blend: %d scenes; 2D of \"8/8\" %s, of \"a window\" %s" % (len(names), sums["8/8"], sums["a window"]))
    if not m.has_melonds:
        n.missing(len(names), "blend in melonDS: no mdsrun")
    for off, code in ((0, 0), (1, 1)):                  # (the compositor; and wanted a step too red: every row must fail)
        p = subprocess.run([m.compose, str(off)], capture_output=True, text=True, timeout=60, env=runenv.clean())
        ran, bad = (int(x) for x in re.search(r"composed: (\d+) run, (\d+) failed", p.stdout).groups())
        if not off:
            n.run, n.failed = n.run + ran, n.failed + bad
            print(p.stdout.strip())
            n.skipped += int(re.search(r"(\d+) known", p.stdout)[1])
        else:
            n.check("the compositor's test can fail", (p.returncode, bad), (code, ran))


# ---- jobs and raster: the 3D -------------------------------------------------------------------------------
BOTH, SHADOW, DEPTH, EQUAL = 0xC0, 3 << 4, 1 << 11, 1 << 14     # POLYGON_ATTR: both sides drawn, mode 3, depth written, "equal"
MAIN = (64, 48, 192, 144)
Quad = collections.namedtuple("Quad", "colour alpha id rect z w flags", defaults=(MAIN, 0, 0x1000, 0))
CLEAR = 0x3F1F0000 | 8 | 8 << 5 | 8 << 10               # grey (8, 8, 8), opaque, ID 63
GREY = (69, 69, 69)                                     # 8 is 17 of 63 inside (GBATEK: x * 2 + 1), 8 bits: 17 << 2 | 17 >> 4


def port(cmd):
    return 0x04000400 + 4 * cmd


def draw(s, q):
    """A quad facing the eye, its corners on whole pixels: the projection leaves x, y, z and makes w = q.w."""
    s.w32(port(0x10), 0)
    for v in (0x1000, 0, 0, 0, 0, 0x1000, 0, 0, 0, 0, 0x1000, 0, 0, 0, 0, q.w):
        s.w32(port(0x16), v)
    s.w32(port(0x29), BOTH | q.flags | q.alpha << 16 | q.id << 24)
    s.w32(port(0x20), q.colour)
    s.w32(port(0x40), 1)
    x0, y0, x1, y1 = q.rect
    for x, y in ((x0, y1), (x1, y1), (x1, y0), (x0, y0)):
        cx, cy = math.ceil((x - 128) * q.w / 128), math.floor((96 - y) * q.w / 96)
        s.w32(port(0x23), cx & 0xFFFF | (cy & 0xFFFF) << 16)
        s.w32(port(0x23), q.z & 0xFFFF)
    s.w32(port(0x41), 0)


def start3d(s, blending=True):
    s.w16(0x04000304, 0x820F)
    s.w16(0x04000060, 8 if blending else 0)             # DISP3DCNT: blending
    s.w32(0x04000350, CLEAR)
    s.w16(0x04000354, 0x7FFF)
    s.w32(port(0x60), 0xBFFF0000)                       # VIEWPORT: all
    for mode in (0, 1):
        s.w32(port(0x10), mode)
        s.w32(port(0x15), 0)
    s.w32(port(0x2A), 0)                                # no texture
    s.w32(0x04000000, 0x00010108)                       # DISPCNT: BG0, the 3D


class Scene3D(Scene):
    """Quads in the order given; drawn: their order in the job (the one given, unless said); at: colours melonDS must
    draw ({pixel: 8-bit RGB}); (8, 8) must stay the clear colour in all of them."""

    def __init__(self, name, quads, at, drawn=None, blending=True, manual=True, wbuffer=False):
        super().__init__(name)
        self.quads, self.at, self.wbuffer, self.blending = quads, {(8, 8): GREY, **at}, wbuffer, blending
        self.drawn = drawn or list(range(len(quads)))
        start3d(self, blending)
        self.vblanks(1)
        for q in quads:
            draw(self, q)
        self.w32(port(0x50), manual | wbuffer << 1)


SWAPPED = "a shadow before its mask"


def threes():
    """6-bit colours (31 is 63 inside) as 8 bits: 63 is 255, 31 is 125, 15 is 60. Alpha 15: 16 of 32 of each, rounded down."""
    red, blue, mix, mid = (255, 0, 0), (0, 0, 255), (125, 0, 125), (128, 96)
    out = []

    def add(*a, **k):
        out.append(Scene3D(*a, **k))
    # the order: opaque ones first, then translucent ones by their lowest line, or as given
    a, b, c = Quad(RED, 15, 1, (64, 100, 192, 150)), Quad(BLUE, 15, 2, (64, 10, 192, 50)), Quad(GREEN, 31, 3, (64, 60, 192, 90))
    add("sorted by the DS", [a, b, c], {(128, 75): (0, 255, 0)}, drawn=[2, 1, 0], manual=False)
    add("in the game's order", [a, b, c], {(128, 75): (0, 255, 0)}, drawn=[2, 0, 1])
    # translucent polygons
    under, over = Quad(RED, 31, 1), Quad(BLUE, 15, 2, z=-0x100)
    add("alpha 15 over red", [under, over], {mid: mix})
    add("alpha 15 over red, blending off", [under, over], {mid: blue}, blending=False)
    add("alpha 31 over red", [under, over._replace(alpha=31)], {mid: blue})
    left, right = over._replace(rect=(64, 48, 160, 144)), Quad(GREEN, 15, 2, (96, 48, 192, 144), -0x200)
    add("two of one ID", [under, left, right], {mid: mix, (80, 96): mix, (176, 96): (125, 125, 0)})
    add("two of two IDs", [under, left, right._replace(id=4)], {mid: (60, 125, 60), (80, 96): mix, (176, 96): (125, 125, 0)})
    # shadows: the mask marks where it lies behind what is drawn, the shadow darkens those pixels of other IDs
    mask = Quad(0, 15, 0, (96, 72, 160, 120), 0x100, flags=SHADOW)
    shadow = Quad(0, 15, 3, (80, 60, 176, 132), -0x100, flags=SHADOW)
    dark, beside = (125, 0, 0), {(88, 96): red, (66, 50): red}
    add("a shadow", [under, mask, shadow], {mid: dark, **beside})
    add("a shadow of the ground's own ID", [under, mask, shadow._replace(id=1)], {mid: red, **beside})
    add("a mask in front of the ground", [under, mask._replace(z=-0x100), shadow], {mid: red, **beside})
    add("a shadow without a mask", [under, shadow], {mid: red, **beside})
    add(SWAPPED, [under, shadow, mask], beside)         # (what it draws is not asked: its order is wrong, jobs sees it)
    # depth. Z: at w = 4 one step of z is 0x200 of the depth, the "equal" test's room; W: 0xFF of it (melonDS's
    # DepthTest_Equal_Z, _W; GBATEK, "Depth Test"). The first is red, the second blue, a third green.
    green = (0, 255, 0)
    for w, room, one in ((False, 1, 1), (True, 255, 1)):
        def at(d, colour, flags=0, w=w):
            return Quad(colour, 31, 1, MAIN, 0, 0x1000 + d, flags) if w else Quad(colour, 31, 1, MAIN, d, 0x4000, flags)
        by = "W" if w else "Z"
        for what, d, flags, want in (("nearer", -one, 0, blue), ("farther", one, 0, red), ("the same depth", 0, 0, red), ("the same depth, equal", 0, EQUAL, blue),
                                     ("behind by the room, equal", room, EQUAL, blue), ("behind by more, equal", room + 1, EQUAL, red),
                                     ("nearer by the room, equal", -room, EQUAL, blue), ("nearer than its room, equal", -room - 1, EQUAL, red)):
            add("%s: %s" % (by, what), [at(0, RED), at(d, BLUE, flags)], {mid: want}, wbuffer=w)
        add("%s: what comes after an equal one" % by, [at(0, RED), at(0, BLUE, EQUAL), at(-100 if w else -1, GREEN)], {mid: green}, wbuffer=w)
    return out


HEAD, VERTEX, POLY = struct.Struct("<8sIIHBIHHB8HIH32s32H"), struct.Struct("<4i2h5f"), struct.Struct("<5I2B")


def read_job(data):
    """gx_dump_job's file: (its head, its polygons, each with its corners)."""
    h = HEAD.unpack_from(data)
    if h[0] != b"NDS3D2\0\0" or len(data) != HEAD.size + h[1] * VERTEX.size + h[2] * POLY.size + 0x80000 + 0x18000:
        raise ValueError("not a whole 3D job")
    v = [VERTEX.unpack_from(data, HEAD.size + k * VERTEX.size) for k in range(h[1])]
    at = HEAD.size + h[1] * VERTEX.size
    p = [POLY.unpack_from(data, at + k * POLY.size) for k in range(h[2])]
    return {"vertices": h[1], "disp3dcnt": h[3], "wbuffer": h[4], "clear": h[5], "depth": h[6]}, [(q, v[q[0]:q[0] + q[1]]) for q in p]


def described(q, corners):
    """A polygon of a job in the words of Quad, for a line that can be read."""
    first, n, attr, tex, pal, translucent, front = q
    xs, ys = [c[4] for c in corners], [c[5] for c in corners]
    zw = {(c[2], c[3]) for c in corners}
    colours = {tuple(int(x) for x in c[6:9]) for c in corners}
    return (n, "mode %d" % (attr >> 4 & 3), "alpha %d" % (attr >> 16 & 31), "ID %d" % (attr >> 24 & 63), "translucent" if translucent else "opaque",
            "front" if front else "back", "depth written" if attr & DEPTH else "", "equal" if attr & EQUAL else "",
            (min(xs), min(ys), max(xs), max(ys)), sorted(zw), sorted(colours))


def wanted(q):
    colour = (q.colour & 31, q.colour >> 5 & 31, q.colour >> 10 & 31)
    return (4, "mode %d" % (q.flags >> 4 & 3), "alpha %d" % q.alpha, "ID %d" % q.id, "opaque" if q.alpha == 31 else "translucent", "front",
            "depth written" if q.flags & DEPTH else "", "equal" if q.flags & EQUAL else "", q.rect, [(q.z, q.w)], [colour])


def job(m, s):
    """The scene's 3D job, as a file."""
    _, d = m.go(s, SHOT + 1, NDS_SHOTS=SHOT, NDS_DUMP_3D=1)
    return os.path.join(d, "%d.3d" % SHOT)


def scenes3d(m):
    return [s for s in m.scenes if isinstance(s, Scene3D)]


def order(polygons):
    """A shadow's mask (mode 3, ID 0) comes before the shadow it is for."""
    kinds = ["mask" if not q[2] >> 24 & 63 else "shadow" for q, _ in polygons if q[2] >> 4 & 3 == 3]
    return kinds == sorted(kinds)


def jobs(m, n):
    for s, path in m.files.items():
        with open(path, "rb") as f:
            data = f.read()
        head, polygons = read_job(data)
        n.check("%s: the job's registers" % s.name, head, {"vertices": 4 * len(s.quads), "disp3dcnt": 8 * s.blending, "wbuffer": int(s.wbuffer),
                                                         "clear": CLEAR, "depth": 0x7FFF})
        n.check("%s: how many polygons" % s.name, len(polygons), len(s.quads))
        for k, ((q, corners), want) in enumerate(zip(polygons, (s.quads[i] for i in s.drawn))):
            n.check("%s: polygon %d" % (s.name, k), described(q, corners), wanted(want))
        if any(q.flags & SHADOW for q in s.quads):
            n.check("%s: the mask before the shadow" % s.name, order(polygons), s.name != SWAPPED)
        n.check("%s: cut short, it is no job" % s.name, broken(data[:-1]), True)
    print("jobs: %d scenes" % len(m.files))


def broken(data):
    try:
        read_job(data)
    except (ValueError, struct.error):
        return True
    return False


def differing(a, b):
    """How many pixels of two RGB pictures are not the same."""
    return sum(a[i:i + 3] != b[i:i + 3] for i in range(0, len(a), 3)) + abs(len(a) - len(b)) // 3


def raster(m, n):
    ref3d = os.path.join(MDSRUN, "ref3d")
    if not os.path.isfile(ref3d):
        n.missing(len(m.files), "raster: no ref3d; the jobs were not drawn")
        return

    def drawn(path):
        png = path[:-3] + "-ref3d.png"
        p = subprocess.run([ref3d, path, png], capture_output=True, text=True, timeout=60)
        return p.returncode, png
    with concurrent.futures.ThreadPoolExecutor(m.jobs) as ex:
        pictures = dict(zip(m.files, ex.map(drawn, m.files.values())))
    for s, (code, png) in pictures.items():
        if not n.check("%s: ref3d's exit code" % s.name, code, 0):
            continue
        w, h, rgb = read_png(png)
        for (x, y), want in s.at.items():
            n.check("%s: melonDS at %d, %d" % (s.name, x, y), tuple(rgb[(y * w + x) * 3:][:3]), want)
    # files that are no job: said so, and no picture
    first, path = next(iter(m.files.items()))
    with open(path, "rb") as f:
        whole = f.read()
    for what, data in (("a byte of its name", b"M" + whole[1:]), ("a byte of its count", whole[:8] + bytes([whole[8] + 1]) + whole[9:]), ("cut short", whole[:-1]), ("nothing", b"")):
        bad = os.path.join(m.out, "bad.3d")
        with open(bad, "wb") as f:
            f.write(data)
        code, png = drawn(bad)
        n.check("a job with %s changed: ref3d refuses it, no picture" % what if data else "an empty file: refused", (code, os.path.exists(png)), (1, False))
    rgb = read_png(pictures[first][1])[2]
    ten = bytearray(rgb)
    for k in range(10):
        ten[k * 3001 * 3] ^= 1
    n.check("a picture and itself, and with 10 pixels changed", (differing(rgb, rgb), differing(rgb, bytes(ten))), (0, 10))
    print("raster: %d scenes drawn by melonDS's software renderer; the Switch's own was not run" % len(pictures))


# ---- pace: which VBlanks bring a new 3D picture --------------------------------------------------------------
FROM, SPAN = 24, 60                                     # the VBlanks looked at: 24-83, all of them in the steady part
LAST = FROM + SPAN + 6
COLOURS = [k % 31 + 1 | (k * 7 % 31 + 1) << 5 | (k * 12 % 31 + 1) << 10 for k in range(31)]     # one after another: none twice
SKIPS = "every other VBlank, one left out"
# The 3D's registers written in the VBlank, lines 192-214: we take them at line 215 with the polygons (video.cpp,
# kRenderLine), so they show in the picture that starts there; melonDS takes them at line 192 (GPU3D.cpp, VBlank), one
# picture later. (Polygons go by SWAP_BUFFERS, at the VBlank in both.)
CLEARS = "the clear colour alone, 1 and 3 in turn"


class Pace(Scene):
    """One change after another, `gaps` VBlanks between them, over and over (skip: that one change is left out).
    what: 'quad' (drawn again in the next colour), 'same' (drawn again as it was), 'clear' (the clear colour alone),
    '2d' (the backdrop's colour alone)."""

    def __init__(self, name, gaps, what="quad", skip=None):
        super().__init__(name)
        self.gaps, self.what = gaps, what
        start3d(self)
        at = k = 0
        self.change(0, "quad")
        while at < LAST:
            at += gaps[k % len(gaps)]
            self.vblanks(gaps[k % len(gaps)])
            k += 1
            if k != skip:
                self.change(k, what)

    def change(self, k, what):
        c = COLOURS[k % len(COLOURS)]
        if what == "clear":
            self.w32(0x04000350, 0x3F1F0000 | c)
        elif what == "2d":
            self.w16(0x05000000, c)
        else:
            draw(self, Quad(c if what == "quad" else RED, 31, 1))
            self.w32(port(0x50), 0)


def paces():
    return [Pace("every VBlank", [1]), Pace("every other VBlank", [2]), Pace("every third VBlank", [3]), Pace("1 and 3 in turn", [1, 3]),
            Pace("drawn again as it was", [1], "same"), Pace(CLEARS, [1, 3], "clear"), Pace("the 2D alone", [1], "2d"),
            Pace(SKIPS, [2], skip=20)]


def intervals(changes):
    """The VBlanks between the changes that fall in FROM ... FROM + SPAN - 1, the last before them included."""
    before = [v for v in changes if v < FROM][-1:]
    seen = before + [v for v in changes if FROM <= v < FROM + SPAN]
    return [b - a for a, b in zip(seen, seen[1:])]


def as_scheduled(got, gaps):
    """Is this list of intervals the schedule's, from any point of it on?"""
    n = SPAN * len(gaps) // sum(gaps)
    return any(got == [gaps[(k + s) % len(gaps)] for k in range(n)] for s in range(len(gaps)))


def pace(m, n):
    names = [s for s in m.scenes if isinstance(s, Pace)]
    ways = [("recompiled", 0), ("recompiled", 1), ("recompiled", 2), ("interpreted", 0), ("recompiled", 0)]      # (the first again, last)

    def ours(j):
        s, (way, threads) = j
        text, d = m.go(s, LAST, way, threads, NDS_SERIALS=1, NDS_SHOTS="%d,%d" % (FROM, FROM + 1))
        at = [(int(a), int(b)) for a, b in re.findall(r"^serial (\d+) (\d+)$", text, re.M)]
        with open(os.path.join(d, "%d.png" % FROM), "rb") as f, open(os.path.join(d, "%d.png" % (FROM + 1)), "rb") as g:
            moved = f.read() != g.read()
        return at, moved

    def theirs(s):
        """melonDS's 3D has no number: a new picture is one whose rectangle or clear colour is another."""
        d = m.melonds(s, LAST, NDS_3D_LAYER=1, NDS_SHOTS=",".join(map(str, range(LAST))))
        seen = []
        for k in range(LAST):
            w, _, rgb = read_png(os.path.join(d, "%d-3d.png" % k))
            seen.append((rgb[(96 * w + 128) * 3:][:3], rgb[(8 * w + 8) * 3:][:3]))
        return [k for k in range(1, LAST) if seen[k] != seen[k - 1]]
    todo = [(k, s, w) for s in names for k, w in enumerate(ways)]
    with concurrent.futures.ThreadPoolExecutor(m.jobs) as ex:
        got = dict(zip([(s.name, k) for k, s, _ in todo], ex.map(ours, [(s, w) for _, s, w in todo])))
        ref = dict(zip([s.name for s in names], ex.map(theirs, names))) if m.has_melonds else {}
    lists, seen = {}, {}
    for s in names:
        at, moved = got[s.name, 0]
        for k, w in enumerate(ways[1:], 1):
            n.check("%s: the same VBlanks (%s, %d threads%s)" % (s.name, *w, ", again" if k == 4 else ""), got[s.name, k][0], at)
        n.check("%s: the VBlanks shown" % s.name, [v for v, _ in at if FROM <= v < FROM + SPAN], list(range(FROM, FROM + SPAN)))
        changes = [v for (v, now), (_, before) in zip(at[1:], at) if now != before]
        new = sum(FROM <= v < FROM + SPAN for v in changes)
        lists[s.name] = got_list = intervals(changes)
        if s.what in ("same", "2d"):
            n.check("%s: new 3D pictures" % s.name, (new, got_list), (0, []))
            n.check("%s: does the 2D change" % s.name, moved, s.what == "2d")
        elif s.name == SKIPS:                           # one update left out must be seen: this is no "every other VBlank"
            n.check("%s: new 3D pictures, and the gap" % s.name, (new, sorted(got_list)), (29, [2] * 28 + [4]))
            n.check("%s: is it told from the schedule" % s.name, as_scheduled(got_list, s.gaps), False)
        else:
            n.check("%s: new 3D pictures" % s.name, new, SPAN * len(s.gaps) // sum(s.gaps))
            n.check("%s: as scheduled, %s" % (s.name, got_list), as_scheduled(got_list, s.gaps), True)
        seen[s.name] = [v for v in changes if FROM <= v < FROM + SPAN]
        print("pace: %-34s %2d new 3D pictures in VBlanks %d-%d, every %s" % (s.name, new, FROM, FROM + SPAN - 1, " ".join(map(str, got_list[:8])) or "-"))
    # the average is no test of evenness: 2, 2 and 1, 3 have the same one
    a, b = lists["every other VBlank"], lists["1 and 3 in turn"]
    n.check("two schedules of one average, two lists", (sum(a) / len(a) == sum(b) / len(b), a != b), (True, True))
    if not m.has_melonds:
        n.missing(len(names), "pace in melonDS: no mdsrun")
        return
    # melonDS counts from another VBlank: one shift for all the scenes, found where one update is left out (no other
    # shift fits there), and then the same VBlanks bring a new picture in both
    def shifted(name, by):
        return [v + by for v in ref[name] if FROM <= v + by < FROM + SPAN]
    fits = [by for by in range(-6, 7) if shifted(SKIPS, by) == seen[SKIPS]]
    if n.check("melonDS's start: one shift fits, of %s" % fits, len(fits), 1):
        for s in names:
            late = s.name == CLEARS
            n.check("%s: melonDS's VBlanks%s" % (s.name, ", each one later" if late else ""), shifted(s.name, fits[0] - late), seen[s.name])
            if late:
                n.known("%s: the first of them" % s.name, shifted(s.name, fits[0])[0], seen[s.name][0], seen[s.name][0] + 1)
        print("pace: melonDS brings the same pictures, %+d VBlanks" % -fits[0])


PARTS = {f.__name__: f for f in (blend, jobs, raster, pace)}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("parts", nargs="*", choices=[[], *PARTS])
    ap.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 4))
    ap.add_argument("--out", help="keep the cartridge, the jobs and the pictures here")
    a = ap.parse_args()
    out = os.path.abspath(a.out) if a.out else tempfile.mkdtemp(prefix="nds-nx-scenes-")
    os.makedirs(out, exist_ok=True)
    n = Count()
    parts = a.parts or list(PARTS)
    try:
        m = Machine(blends() + threes() + paces(), out, a.jobs)
        m.jobs, m.has_melonds = a.jobs, os.path.isfile(os.path.join(MDSRUN, "mdsrun"))
        print("the cartridge: CRC %08X, %d scenes" % (m.crc, len(m.scenes)))
        if "jobs" in parts or "raster" in parts:
            with concurrent.futures.ThreadPoolExecutor(a.jobs) as ex:
                still = scenes3d(m)
                m.files = dict(zip(still, ex.map(lambda s: job(m, s), still)))
        for name in parts:
            PARTS[name](m, n)
    finally:
        if not a.out:
            shutil.rmtree(out, ignore_errors=True)
    print("cases: %d run, %d failed, %d skipped, %d incomplete" % (n.run, n.failed, n.skipped, n.incomplete))
    print("scenes: %s" % ("FAILED" if n.failed else "all as expected%s" % ("" if m.has_melonds else ", nothing held to melonDS")))
    return n.failed != 0


if __name__ == "__main__":
    sys.exit(main())
