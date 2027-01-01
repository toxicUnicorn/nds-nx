"""Captured pictures shown at the host's own scale (nds.h, gpu2d_keep): the same picture one frame drawn, the next from VRAM.

    python3 tests/keeps.py [--jobs N]           Needs g++ and core/bin/nds-core (Linux or WSL)

A DS that draws 3D on both screens draws them in turn, and shows each the other frame as it was captured: at the DS's
size. A host that draws the 3D larger showed the screen large and small in turn, and moved, for a corner lies on a whole
pixel at the DS's size and between two at a larger one (KAN-433); and a step darker in turn, for a capture has 5 bits a
colour where the 3D has 6 (KAN-488). Here a cartridge of tests/scenes.py's kind, no game's,
captures and shows captures in the ways the DS has. tests/captures.cpp puts the screens together at 1, 2, 3, 5 and 6 times
the size, as comp_fsh.glsl does.

Held to: a screen does not change while what is on it does not, at any scale; VRAM and the screens at the DS's size are, bit
for bit, as with nothing kept; a kept picture is shown where VRAM still has it, wherever it is mapped, and nowhere else: not
where it was written over (the same value too), captured over, blended, turned or stretched. That the first would be seen:
with nothing kept it fails, at each scale (at 1 by the colours' last bit alone, which the DS has so too); but where both
screens are shown from captures it is still then, and was not with two slots for three pictures.

Not checked here: the shader itself, nor the GPU's time."""
import argparse
import concurrent.futures
import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "tests"), os.path.join(ROOT, "tools"), ROOT]
import scenes                                           # noqa: E402
from captures import Captured, D                        # noqa: E402
from scenes import BLUE, GREEN, RED, Quad, port         # noqa: E402

ALL = 256 * 192
FRAMES, SCALES = 60, (1, 2, 3, 5, 6)
B = 0x04001000                                          # engine B's registers
UPPER, LOWER = (40.4, 20.3, 200.7, 120.6), (70.6, 50.7, 150.3, 180.4)      # corners between the DS's pixels


def bitmap_b(s, scroll=0, step=0x100, sprites=True):
    """Engine B: BG3 a direct-colour bitmap (bank C there), and twelve bitmap sprites side by side (bank D there)."""
    s.w16(B + 0x0E, 0x4084)
    for r, v in ((0x30, step), (0x32, 0), (0x34, 0), (0x36, 0x100)):
        s.w16(B + r, v)
    s.w32(B + 0x38, scroll << 8)
    s.w32(B + 0x3C, 0)
    s.fill(0x07000400, 0x200, 256)                      # every sprite off
    for k in range(12 if sprites else 0):
        x, y = k % 4 * 64, k // 4 * 64
        s.w32(0x07000400 + 8 * k, y | 3 << 10 | (x | 0xC000) << 16)
        s.w16(0x07000404 + 8 * k, 15 << 12 | y // 8 * 32 + x // 8)
    s.w32(B, 0x00010000 | 5 | 0x800 | 0x1000 | 0x20)    # mode 5, BG3, the sprites, their bitmaps 256 wide


def in_turn(name, only3d=False, brightness=0, late=False):
    """Both screens 3D, in turn: engine A draws one and captures it, engine B shows the other from bank C or D. late: engine A
    shows the bank as it is while it captures into it, so both screens are of captures, and the new one is a third."""
    s = Captured(name)
    s.w16(0x04000050, 1 | 1 << 13 | 1 << 6)             # BG0 over the backdrop: the 3D's own alpha
    bitmap_b(s)
    s.w16(B + 0x6C, brightness)
    for v in range(24):                                 # (what is drawn now is shown after the next VBlank)
        odd = v % 2
        for q in ((Quad(RED, 31, 1, UPPER), Quad(BLUE, 15, 2, (10.3, 100.2, 90.8, 150.9))) if odd else (Quad(GREEN, 31, 1, LOWER),)):
            scenes.draw(s, q)
        s.w32(port(0x50), 1)
        # the frame that begins shows the picture drawn before: at an odd VBlank the lower one, captured into C
        s.w16(0x04000304, 0x020F if odd else 0x820F)
        if late:
            s.w32(0x04000000, 0x000A0108 if odd else 0x000E0108)
        s.w32(0x04000240, 0x84808080 if odd else 0x80848080)
        s.w32(0x04000064, 1 << 31 | 3 << 20 | only3d << 24 | (2 if odd else 3) << 16 | 16)
        s.vblanks(1)
    return s


def one(name, after=lambda s: None, only3d=True, size=3, show=0x00860000, pieces=()):
    """One capture into D, then shown by engine B (its sprites or BG3) or by engine A as the bank is, after `after`."""
    s = Captured(name)
    s.show(RED, 31, UPPER, more=pieces)
    s.vblanks(2)
    s.capture(only3d=only3d, size=size)
    after(s)
    s.vblanks(2)
    return s


def as_it_is(s):
    s.w32(0x04000000, 0x000E0000)                       # DISPCNT: VRAM display, bank D


def sprites(s, alpha=15, **k):
    bitmap_b(s, **k)
    if alpha < 15:
        s.w16(B + 0x50, 1 << 13)                        # the backdrop: a second target
        for n in range(12):
            s.w16(0x07000404 + 8 * n, alpha << 12 | n // 4 * 64 // 8 * 32 + n % 4 * 8)
    s.w32(0x04000240, 0x84808080)


def background(s, **k):
    """The capture is in C here."""
    bitmap_b(s, sprites=False, **k)
    s.w32(0x04000240, 0x80848080)


def into_c(name, after):
    s = Captured(name)
    s.show(RED, 31, UPPER)
    s.vblanks(2)
    s.capture(bank=2)
    after(s)
    s.vblanks(2)
    return s


def then(*steps):
    def go(s):
        for f in steps:
            f(s)
    return go


def written_below():
    """A bank shown as it is down to line 100, then graphics, and the bank written over at once: the lines above, drawn by
    another thread maybe, are of what was there."""
    s = one("written while its lines are drawn", as_it_is)
    for k in range(12):
        s.w32(0x04000000, 0x000E0000)
        s.vblanks(1)
        s.wait(0x04000004, 0x01FF0000, 100 << 16)
        s.w32(0x04000000, 0x00010000)
        s.fill(D, (k + 1) * 0x04210421, 0x3000)
    s.vblanks(1)
    return s


def cases():
    """(the scene, how many of the DS's pixels are of a kept picture at the end, upper and lower)"""
    def write(y, value=None, words=1):
        # (the value there already: the clear colour, opaque; or another)
        there = 8 | 8 << 5 | 8 << 10 | 0x8000
        return lambda s: s.fill(D + y * 512, (there if value is None else value) * 0x10001, words)

    def again(size, offset, source=0):
        return lambda s: s.capture(source=source, size=size, offset=offset, eva=0 if source else 16, evb=16 if source else 0)
    def shown_meanwhile(s):
        # engine A shows bank D as it is, and captures its graphics, the 3D with the backdrop, into C all the same
        s.w32(0x04000000, 0x000E0108)
        s.vblanks(1)
        s.capture(only3d=False, bank=2)
        s.w32(0x04000000, 0x000A0000)

    def at_vblank(s):
        # a DMA writes the first ten lines as they were, in the VBlank that ends the captured frame, before the host has it
        s.w32(0x02200000, (8 | 8 << 5 | 8 << 10 | 0x8000) * 0x10001)
        s.capture(wait=False)
        s.w32(0x040000D4, 0x02200000)
        s.w32(0x040000D8, D)
        s.w32(0x040000DC, 1 << 31 | 1 << 27 | 1 << 26 | 2 << 23 | 10 * 128)
        s.vblanks(1)
        as_it_is(s)

    def away(s):
        # captured over from bank A, but for the lines 61 to 120, at which the bank is not the LCDC's
        s.capture(source=1, eva=0, evb=16, wait=False)
        s.line(60)
        s.w16(0x04000242, 0x8480)
        s.line(120)
        s.w16(0x04000242, 0x8080)
        s.wait(0x04000064, 1 << 31, 0)

    def one_more(s):
        s.capture(bank=2)                               # every slot in use, the first one on the screen
        s.capture(bank=0)
        s.w32(0x04000000, 0x000E0108)
        s.vblanks(1)
        s.capture(only3d=False, bank=1)

    def the_2d(s):
        s.capture(bank=2)                               # every slot in use, then a picture with no 3D in it
        s.capture(bank=0)
        s.w32(0x04000000, 0x00010000)
        s.capture(only3d=False, bank=1)
    return [
        (one("the bank as it is", as_it_is), ALL, 0),
        (one("ten lines written as they were, by the VBlank's DMA", at_vblank), ALL - 10 * 256, 0),
        (one("a fourth captured while one of three is shown", one_more), ALL, 0),
        (one("captured while another bank is shown", shown_meanwhile), ALL, 0),
        (one("a capture of the 2D alone, three pictures kept", then(the_2d, as_it_is)), ALL, 0),
        (one("128x128", as_it_is, size=0), 128 * 128, 0),
        # (the second one is in the bank's last 64 lines and its first 128; the lines between are still the first one's)
        (one("from the last quarter of the bank on to its first", then(again(3, 3), as_it_is)), ALL, 0),
        (one("the bank as it is, captured with the 2D", as_it_is, only3d=False), ALL, 0),
        (one("as sprites", sprites), 0, ALL),
        (into_c("as a background", background), 0, ALL),
        (into_c("a background moved by 8", lambda s: background(s, scroll=8)), 0, (256 - 8) * 192),
        (into_c("a background at half its width", lambda s: background(s, step=0x200)), 0, 0),
        (one("sprites that let through", lambda s: sprites(s, alpha=7)), 0, 0),
        (one("one word written", then(write(100, GREEN | 0x8000), as_it_is)), ALL - 256, 0),
        (one("one word written, as it was", then(write(2), as_it_is)), ALL - 256, 0),
        (one("all of it written, as it was at the corners", then(write(0, words=0x6000), as_it_is)), 0, 0),
        (one("a bank captured over a third of it", then(again(1, 1, source=1), as_it_is)), 128 * 256, 0),
        (one("a third of it captured over, blended to the same colours",
             then(lambda s: s.capture(source=2, size=1, eva=16, evb=0), as_it_is)), 128 * 256, 0),
        (one("captured over but for the lines at which the bank was away", then(away, as_it_is)), 60 * 256, 0),
        (one("captured again, over a third of it", then(again(1, 1), as_it_is)), ALL, 0),
        (one("256x128", as_it_is, size=2), 256 * 128, 0),
        (one("blended with a bank, 8/8", then(lambda s: s.capture(source=2, eva=8, evb=8), as_it_is)), 0, 0),
    ]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 4))
    jobs = ap.parse_args().jobs
    n = scenes.Count()
    turns = [in_turn("both screens in turn"), in_turn("both screens in turn, the 3D alone captured", only3d=True),
             in_turn("both screens in turn, the lower engine darker", brightness=2 << 14 | 8),
             in_turn("both screens in turn, each from a capture", late=True)]
    still = cases()
    names = turns + [s for s, _, _ in still] + [written_below()]
    with tempfile.TemporaryDirectory(prefix="nds-nx-keeps-") as out:
        m = scenes.Machine(names, out, jobs, os.path.join(ROOT, "tests", "captures.cpp"))

        def run(j):
            s, scale, off, way, threads, *skip = j
            text, _ = m.go(s, FRAMES, way, threads, NDS_KEEP=scale, **({"NDS_KEEP_OFF": 1} if off else {}), **({"NDS_KEEP_SKIP": 1} if skip else {}))
            return [tuple(x.split()[2:]) for x in text.splitlines() if x.startswith("nx ")]
        ways = [("recompiled", 0), ("recompiled", 2), ("interpreted", 0)]
        todo = [(s, k, off, "recompiled", 0) for s in names for k in SCALES for off in (False, True)]
        todo += [(s, 2, False, *w) for s in names for w in ways[1:]]
        todo += [(s, 2, False, "recompiled", 0, "skip") for s, _, _ in still]
        with concurrent.futures.ThreadPoolExecutor(jobs) as ex:
            got = {(s.name, *r): x for (s, *r), x in zip(todo, ex.map(run, todo))}
    for s in names:
        for k in SCALES:
            a, b = got[s.name, k, False, "recompiled", 0], got[s.name, k, True, "recompiled", 0]
            n.check("%s, %dx: VRAM and the screens at the DS's size, as with nothing kept" % (s.name, k), [x[4:] for x in a], [x[4:] for x in b])
            n.check("%s, %dx: nothing kept, nothing of it shown" % (s.name, k), {x[2:4] for x in b}, {("0", "0")})
        for w in ways[1:]:
            n.check("%s (%s, %d threads)" % (s.name, *w), got[s.name, 2, False, *w], got[s.name, 2, False, "recompiled", 0])
    for s in turns:
        for k in SCALES:
            for off in (False, True):
                x = got[s.name, k, off, "recompiled", 0][16:26]     # (well within its 24 frames)
                same = [len({f[i] for f in x}) == 1 for i in (0, 1)]
                if s is turns[2]:                       # its brightness is engine B's alone: each screen has two pictures
                    same = [len({f[i] for f in x[j::2]}) == 1 for i in (0, 1) for j in (0, 1)]
                    n.check("%s, %dx, %s: a picture in two the same" % (s.name, k, "nothing kept" if off else "kept"), same, [True] * 4)
                    continue
                # (both from captures: as still with nothing kept, on the DS too)
                n.check("%s, %dx, %s: the screens stay as they are" % (s.name, k, "nothing kept" if off else "kept"), same, [not off or s is turns[3]] * 2)
            shown = [tuple(map(int, f[2:4])) for f in got[s.name, k, False, "recompiled", 0][16:26]]
            n.check("%s, %dx: what is kept of the two screens" % (s.name, k), sorted(set(shown)), [(ALL, ALL)] if s is turns[3] else [(0, ALL), (ALL, 0)])
    for s, upper, lower in still:
        for k in SCALES:
            n.check("%s, %dx: its pixels from what is kept" % (s.name, k), tuple(map(int, got[s.name, k, False, "recompiled", 0][-1][2:4])), (upper, lower))
    # a captured frame the host did not draw: nothing is kept of it, nor another frame's 3D in its place
    for s, _, _ in still:
        n.check("%s, its frame not drawn: from VRAM" % s.name, {x[2:4] for x in got[s.name, 2, False, "recompiled", 0, "skip"]}, {("0", "0")})
    print("keeps: %d scenes, %d scales" % (len(names), len(SCALES)))
    print("cases: %d run, %d failed, %d skipped, %d incomplete" % (n.run, n.failed, n.skipped, n.incomplete))
    return n.failed != 0


if __name__ == "__main__":
    sys.exit(main())
