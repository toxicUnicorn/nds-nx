"""Display captures of the 3D, pixel by pixel: which picture is taken, with what alpha, into which bank and where.

    python3 tests/captures.py [--jobs N]        Needs g++ and core/bin/nds-core (Linux or WSL)

Written before anything about their speed is changed (KAN-420), so that a faster way that takes another picture is found. A
cartridge of tests/scenes.py's kind captures the 3D alone and with the 2D, over a clear plane that lets through, blended with a
bank, in the four sizes, at an offset, into a bank that is not the LCDC's or stops being it for some lines, the 3D changed at each VBlank, the same 3D twice, and after a change of scene; its
ARM9 reads VRAM back itself. The same cartridge runs in melonDS (tools/mdsrun), where that is built.

The colours wanted are worked out by hand from GBATEK ("DS Video Display Capture"): 15 bits and an alpha bit; blended,
(a * EVA * alpha of A + b * EVB * alpha of B) / 16. GBATEK does not say how that is rounded: to the nearest, as melonDS's
source has it (GPU_Soft.cpp, + 8).

KNOWN difference from melonDS (of the kind of KAN-372; which side the DS is on is not known): the 3D blended over the 2D,
n + 1 of 32, is rounded down here (gpu2d_compose, comp_fsh.glsl) and to the nearest there (GPU_ColorOp.h, ColorBlend5).

The 3D is drawn by tests/captures.cpp, not by the Switch's renderer: what the console draws and copies back is not checked
here (KAN-102), nor any time. That each fault of the way back is seen: a picture late by one, a wrong alpha, a read left
out, another bank."""
import argparse
import concurrent.futures
import os
import re
import struct
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "tests"), os.path.join(ROOT, "tools"), ROOT]
import scenes                                           # noqa: E402
from romkit import FAIL, PASS, RES                      # noqa: E402
from scenes import BLUE, GREEN, RED, Quad, port         # noqa: E402

C, D = 0x06840000, 0x06860000                           # the banks captured into, in the LCDC's window
CAP = 0x04000064
ALPHA = 0x8000
OLD = 0x1234                                            # what lies in a bank before
INSIDE, OUTSIDE = (128, 40), (8, 8)
GREY = 8 | 8 << 5 | 8 << 10
SEEN_THROUGH, SOLID = GREY, GREY | 31 << 16             # the clear colour, alpha 0 and 31
AT = (64, 16, 192, 60)                                  # the rectangle drawn, within the smallest capture's lines


class Captured(scenes.Scene):
    def __init__(self, name, clear=SOLID, dispcnt=0x00010108):
        super().__init__(name)
        self.reads = 0                                  # the captures that take the 3D
        scenes.start3d(self)
        self.w32(0x04000240, 0x80808080)                # VRAMCNT A-D: all the LCDC's
        self.w16(0x05000000, BLUE)                      # the backdrop
        self.w32(0x04000350, clear | 63 << 24)
        for bank in (C, D):
            self.fill(bank, OLD | OLD << 16, 0x8000)
        self.w32(0x04000000, dispcnt)
        self.vblanks(1)

    def show(self, colour=RED, alpha=31, rect=AT, more=()):
        for q in (Quad(colour, alpha, 1, rect), *more):
            scenes.draw(self, q)
        self.w32(port(0x50), 1)

    def capture(self, source=0, only3d=True, size=3, bank=3, offset=0, eva=16, evb=0, wait=True):
        self.reads += source != 1
        self.w32(CAP, 1 << 31 | source << 29 | only3d << 24 | size << 20 | offset << 18 | bank << 16 | evb << 8 | eva)
        if wait:
            self.wait(CAP, 1 << 31, 0)

    def line(self, y):
        self.wait(0x04000004, 0x1FF << 16, y << 16)      # VCOUNT

    def at(self, bank, x, y, want, width=256, offset=0):
        """The word at x, y of a picture `width` wide that begins at offset * 32 KiB of a bank."""
        self.steps.append((self.CHECK, bank + offset * 0x8000 + (y * width + x) * 2, want, 0))
        self.pixels.append(("C" if bank == C else "D", x, y, want))


def all_scenes():
    out = []

    def new(name, **k):
        out.append(Captured(name, **k))
        return out[-1]

    def both(s, inside, outside):
        s.at(D, *INSIDE, inside)
        s.at(D, *OUTSIDE, outside)
        s.at(D, 255, 191, outside)
        s.at(D, AT[0], AT[1], inside)
        s.at(D, AT[0] - 1, AT[1], outside)
        s.at(C, *INSIDE, OLD)
    s = new("the 3D alone")
    s.show(); s.vblanks(2); s.capture()
    both(s, RED | ALPHA, GREY | ALPHA)
    s = new("the 3D alone, a clear plane that lets through", clear=SEEN_THROUGH)
    s.show(); s.vblanks(2); s.capture()
    both(s, RED | ALPHA, GREY)
    s = new("the 3D with the 2D", clear=SEEN_THROUGH)
    s.show(); s.vblanks(2); s.capture(only3d=False)
    both(s, RED | ALPHA, BLUE | ALPHA)
    s = new("a translucent 3D over the 2D", clear=SEEN_THROUGH)
    s.w16(0x04000050, 1 | 1 << 13 | 1 << 6)             # BLDCNT: BG0 over the backdrop
    s.show(alpha=15); s.vblanks(2); s.capture(only3d=False)
    both(s, 15 | 15 << 10 | ALPHA, BLUE | ALPHA)        # 16 of 32 each: 31 of 63, 15 of 31
    s = new("a translucent 3D alone", clear=SEEN_THROUGH)
    s.show(alpha=15); s.vblanks(2); s.capture()
    both(s, RED | ALPHA, GREY)                          # (its alpha is one bit there)
    # blended with bank A, the one DISPCNT's display block names (0): green 16, with its alpha bit but in its upper half
    def mix(a, eva, b, evb):
        return min(31, (a * eva + b * evb + 8) // 16)
    for name, clear, eva, evb in (("blended with a bank, 8/8", SOLID, 8, 8), ("blended with a bank, 16/16", SOLID, 16, 16),
                                  ("blended with a bank, the 3D lets through", SEEN_THROUGH, 8, 8)):
        s = new(name, clear=clear)
        s.fill(0x06800000, (16 << 5 | ALPHA) * 0x10001, 0x8000)
        s.show(rect=(64, 16, 192, 60)); s.vblanks(2); s.capture(source=2, eva=eva, evb=evb)
        s.at(D, *INSIDE, mix(31, eva, 0, evb) | mix(0, eva, 16, evb) << 5 | ALPHA)
        there = 8 if clear == SOLID else 0              # (where the 3D has no alpha it adds nothing)
        s.at(D, *OUTSIDE, mix(there, eva, 0, evb) * 0x401 | mix(there, eva, 16, evb) << 5 | ALPHA)
    s = new("a bank alone, no 3D asked for")
    s.fill(0x06800000, (GREEN | ALPHA) * 0x10001, 0x8000)
    s.show(); s.vblanks(2); s.capture(source=1, eva=0, evb=16)
    both(s, GREEN | ALPHA, GREEN | ALPHA)
    for size, (w, h) in enumerate(((128, 128), (256, 64), (256, 128), (256, 192))):
        s = new("%dx%d" % (w, h))
        s.show(rect=(0, 0, 256, 192)); s.vblanks(2); s.capture(size=size)
        s.at(D, 0, 0, RED | ALPHA, w)
        s.at(D, w - 1, h - 1, RED | ALPHA, w)
        if h < 192:
            s.at(D, 0, h, OLD, w)                       # the line after its last
    s = new("at the last quarter of a bank")
    s.show(rect=(0, 0, 256, 192)); s.vblanks(2); s.capture(size=1, offset=3)
    s.at(D, 0, 0, RED | ALPHA, offset=3)
    s.at(D, 255, 63, RED | ALPHA, offset=3)
    s.at(D, 255, 63, OLD, offset=2)
    s.at(D, 0, 0, OLD)
    s = new("into bank C")
    s.show(); s.vblanks(2); s.capture(bank=2)
    s.at(C, *INSIDE, RED | ALPHA)
    s.at(D, *INSIDE, OLD)
    # A bank that is not the LCDC's is not written: the ARM7's code may lie there
    s = new("into a bank the ARM7 has")
    s.show(rect=(0, 0, 256, 192)); s.vblanks(2); s.w16(0x04000242, 0x8280); s.capture(); s.w16(0x04000242, 0x8080)
    s.reads = 0                                         # (nothing to write: the 3D is not asked for)
    s.at(D, *INSIDE, OLD)
    s.at(D, 255, 191, OLD)
    s = new("into a bank taken away for some lines")
    s.show(rect=(0, 0, 256, 192)); s.vblanks(2); s.capture(wait=False)
    s.line(60); s.w16(0x04000242, 0x8480); s.line(120); s.w16(0x04000242, 0x8080); s.wait(CAP, 1 << 31, 0)
    for y, c in ((0, RED | ALPHA), (58, RED | ALPHA), (62, OLD), (118, OLD), (122, RED | ALPHA), (191, RED | ALPHA)):
        s.at(D, 128, y, c)
    s = new("blended with a bank that is not the LCDC's", clear=SOLID)
    s.fill(0x06800000, (16 << 5 | ALPHA) * 0x10001, 0x8000)
    s.w16(0x04000240, 0x8081)
    s.show(rect=(64, 16, 192, 60)); s.vblanks(2); s.capture(source=2, eva=8, evb=8)
    s.at(D, *INSIDE, mix(31, 8, 0, 8) | ALPHA)
    s.at(D, *OUTSIDE, mix(8, 8, 0, 8) * 0x421 | ALPHA)
    # The bank read is the one DISPCNT names at each line: A, then B, the LCDC's or not
    for name, cnt, later in (("a bank alone, another from line 97 on", 0x8080, BLUE | ALPHA), ("a bank alone, from line 97 on one that is not the LCDC's", 0x8180, 0)):
        s = new(name)
        s.fill(0x06800000, (GREEN | ALPHA) * 0x10001, 0x8000)
        s.fill(0x06820000, (BLUE | ALPHA) * 0x10001, 0x8000)
        s.w16(0x04000240, cnt)
        s.show(); s.vblanks(2); s.capture(source=1, eva=0, evb=16, wait=False)
        s.line(96); s.w32(0x04000000, 0x00050108); s.wait(CAP, 1 << 31, 0)
        for y, c in ((0, GREEN | ALPHA), (95, GREEN | ALPHA), (98, later), (191, later)):
            s.at(D, 128, y, c)
    # Another picture at each VBlank, each captured into another quarter: what is drawn after VBlank v goes to the rendering
    # engine at the next, is shown after that one, and is captured by what is asked for then
    colours = [RED, GREEN, BLUE, RED | GREEN, GREEN | BLUE]
    s = new("another 3D at each VBlank")
    for k in range(6):
        if k < 5:
            s.show(colours[k], rect=(0, 0, 256, 192))
        if k >= 1 and k < 5:
            s.capture(size=1, offset=k - 1, wait=False)
        s.vblanks(1)
    for k in range(4):
        s.at(D, *INSIDE, colours[k] | ALPHA, offset=k)
    s = new("the same 3D twice")
    s.show(); s.vblanks(2); s.capture(size=1); s.capture(size=1, offset=1); s.capture(size=1, bank=2)
    for bank, offset in ((D, 0), (D, 1), (C, 0)):
        s.at(bank, *INSIDE, RED | ALPHA, offset=offset)
        s.at(bank, *OUTSIDE, GREY | ALPHA, offset=offset)
    s = new("the 3D gone, then another")
    s.show(); s.vblanks(2); s.capture(only3d=False, size=1)
    s.w32(0x04000000, 0x00010000)                       # no BG0: the backdrop alone
    s.vblanks(1); s.capture(only3d=False, size=1, offset=1)
    s.w32(0x04000000, 0x00010108)
    s.show(GREEN); s.vblanks(2); s.capture(only3d=False, size=1, offset=2)
    for k, c in enumerate((RED, BLUE, GREEN)):
        s.at(D, *INSIDE, c | ALPHA, offset=k)
    return out


KNOWN = {"a translucent 3D over the 2D": (15 | 15 << 10 | ALPHA, 16 | 15 << 10 | ALPHA)}     # (ours, melonDS's)

# Which scenes a fault must fail, and one it must not
FAULTS = {"late": ("another 3D at each VBlank", "the 3D gone, then another"),
          "alpha": ("a translucent 3D over the 2D",),
          "skip": ("the 3D alone", "another 3D at each VBlank", "the 3D with the 2D")}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 4))
    jobs = ap.parse_args().jobs
    n, names = scenes.Count(), all_scenes()
    # a control: the capture goes to bank C and D is asked
    other = Captured("CONTROL: another bank")
    other.show(); other.vblanks(2); other.capture(bank=2); other.at(D, *INSIDE, RED | ALPHA)
    with tempfile.TemporaryDirectory(prefix="nds-nx-captures-") as out:
        m = scenes.Machine(names + [other], out, jobs, os.path.join(ROOT, "tests", "captures.cpp"))
        melon = os.path.isfile(os.path.join(scenes.MDSRUN, "mdsrun"))

        def ours(j):
            s, way, threads, fault = j
            text, _ = m.go(s, 60, way, threads, NDS_PEEK=",".join("%X" % (RES + 4 * k) for k in range(2 + len(s.pixels))), **({"NDS_3D_FAULT": fault} if fault else {}))
            seen = [int(x, 16) for x in re.findall(r"^peek \w+ (\w+)", text, re.M)]
            return seen, [tuple(map(int, x)) for x in re.findall(r"^read3d (\d+) (\d+)$", text, re.M)]

        def theirs(s):
            with open(os.path.join(m.melonds(s, 60), "main.bin"), "rb") as f:
                f.seek(RES & 0x3FFFFF)
                return list(struct.unpack("<%dI" % (2 + len(s.pixels)), f.read(8 + 4 * len(s.pixels))))
        ways = [("recompiled", 0), ("recompiled", 2), ("interpreted", 0)]
        todo = [(s, *w, None) for s in names + [other] for w in ways] + [(s, "recompiled", 0, f) for f in FAULTS for s in names]
        with concurrent.futures.ThreadPoolExecutor(jobs) as ex:
            got = {(s.name, w, t, f): r for (s, w, t, f), r in zip(todo, ex.map(ours, todo))}
            ref = dict(zip([s.name for s in names], ex.map(theirs, names))) if melon else {}

        def wrong(s, seen):
            return ["%s %d,%d: %04X, not %04X" % (b, x, y, g, w) for (b, x, y, w), g in zip(s.pixels, seen[2:]) if g != w] + \
                   ([] if seen[1] == len(s.pixels) else ["%d of %d pixels looked at" % (seen[1], len(s.pixels))])
        for s in names:
            for w in ways:
                seen, reads = got[(s.name, *w, None)]
                n.check("%s (%s, %d threads)" % (s.name, *w), (wrong(s, seen), "%08X" % seen[0]), ([], "%08X" % PASS))
                n.check("%s (%s, %d threads): how often the 3D is read, and each time the one begun" % (s.name, *w), (len(reads), [a for a, b in reads if a != b]), (s.reads, []))
            if melon and s.name in KNOWN:
                mine, his = KNOWN[s.name]
                n.known(s.name, {"%04X" % g for (_, _, _, w), g in zip(s.pixels, ref[s.name][2:]) if w == mine}, {"%04X" % mine}, {"%04X" % his})
                n.check("%s (melonDS), the others" % s.name, [g for (_, _, _, w), g in zip(s.pixels, ref[s.name][2:]) if w != mine], [w for _, _, _, w in s.pixels if w != mine])
            elif melon:
                n.check("%s (melonDS)" % s.name, wrong(s, ref[s.name]), [])
        n.check("no 3D read for a bank alone", got["a bank alone, no 3D asked for", "recompiled", 0, None][1], [])
        for fault, must in FAULTS.items():
            seen = {s.name for s in names if got[s.name, "recompiled", 0, fault][0][0] != PASS}
            n.check("the fault %r is found by %s (by %d scenes in all)" % (fault, ", ".join(must), len(seen)), set(must) - seen, set())
            n.check("... and not where no 3D is read", "a bank alone, no 3D asked for" in seen, False)
        n.check("another bank is found", got[other.name, "recompiled", 0, None][0][0], FAIL)
        if not melon:
            n.missing(len(names), "captures in melonDS: no mdsrun")
    print("captures: %d scenes" % len(names))
    print("cases: %d run, %d failed, %d skipped, %d incomplete" % (n.run, n.failed, n.skipped, n.incomplete))
    return n.failed != 0


if __name__ == "__main__":
    sys.exit(main())
