"""The Switch's own renderer, on the PC: platform/switch/display_dk.cpp and its shaders, with OpenGL under deko3d's calls.

    python3 tests/render.py [--jobs N] [--build DIR]     --build: only the program, dk_gl, into DIR (tests/dk_gl.cpp says how to run it)

Needs g++, deko3d's and libnx's headers (devkitPro's, where tools/build.py finds them) and an OpenGL 4.5 with EGL that wants
no window (Mesa's llvmpipe); without them it is "incomplete". No game is needed.

  scenes   tests/scenes.py's 3D jobs (order, translucent polygons, shadows, the depth tests in Z and in W) at 1 and 3 times
           the DS's size: the colours melonDS draws of them, worked out by hand there
  depth    made-up jobs whose depth is W: triangles that cut through each other from W 100h to 7FFFFFh, against each pixel's
           nearest worked out here; and the clear depth, near and far
  fog      in W: the clear plane, a clear image and a flat polygon a step past the fog's start
  textures each of the 7 formats, random texels and palettes: every pixel's colour, worked out here
  wraps    textures of other sizes, kept to their sides, gone round, turned over, from before their beginning on; toon and highlight
  shadows  28 of them one after another: each starts from no marks, which costs no layer more
  hidden   what is behind a polygon with no clear texel is not worked out, and shows through one that has some
  decoded  the textures' cache alone (platform/switch/decoded.h, tests/decoded.cpp): every format against GBATEK's, the memory
           changing, too little room; nothing the GPU may still read is written over. And the textures and wraps above once
           more with none decoded
  kinds    textures of texels all clear, all opaque, all between and of each two, in each format: the same rules' colours,
           and only the draws that can show something are given to the GPU (platform/switch/texels.h)
  order    a game that captures its 3D: the small picture for the capture is given to the GPU before the last frame's
           large one, no picture is left out or shown twice, and nothing is waited for that the GPU has not been given
  memory   the display closed after captures kept at the 3D's scale, other scales, none of either: every block of the GPU's
           memory is given back, once, and not while the GPU may be at work (one left keeps the loader from the next .nro)
  stopped  the console stops the GPU (a page fault, say): told with the list that was not done, the display closed and its
           memory given back, with no call to deko3d that would end the program first
  measured "Measure the GPU": off, the GPU is given not one command for it; on, the same lists in the same order
  compiled what uam made of the shaders: no jump by the GPU's stack, no table read as uam reads it wrong
  faults   a shader or a depth put wrong must be seen, and each block not given back

Not checked: what else uam makes of the shaders, the GPU's own rounding, its time (tests/gpu_loads.py, on the console)."""
import argparse
import concurrent.futures
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "tests"), os.path.join(ROOT, "tools"), ROOT]
import build                                            # noqa: E402
import scenes                                           # noqa: E402

SHADERS = os.path.join(ROOT, "platform", "switch", "shaders")
# what libnx's headers want of devkitPro's newlib and of ARM's compiler: enough for their inline functions to be read
STUBS = {
    "sys/lock.h": """#pragma once
#include <stdint.h>
typedef int32_t _LOCK_T;
struct __lock_t { _LOCK_T lock; uint32_t thread_tag, counter; };
typedef struct __lock_t _LOCK_RECURSIVE_T;
typedef uint32_t _COND_T;
""",
    "arm_neon.h": "#pragma once\n",
    "arm_acle.h": "#pragma once\n#include <stdint.h>\n" + "".join(
        "static inline uint32_t __crc32%s(uint32_t, %s) { return 0; }\n" % (c + n, t)
        for c in ("", "c") for n, t in (("b", "uint8_t"), ("h", "uint16_t"), ("w", "uint32_t"), ("d", "uint64_t")))}
# Known differences from the DS. Alpha a of 0-31 is blended here as a / 31 (the GPU's own blending), by the DS as (a + 1) / 32
BLENDED = {(125, 0, 125): (134, 0, 121), (125, 125, 0): (134, 121, 0), (60, 125, 60): (69, 121, 65), (125, 0, 0): (134, 0, 0)}
KNOWN = {"Z: nearer than its room, equal", "W: nearer than its room, equal", "Z: what comes after an equal one", "W: what comes after an equal one"}    # (depth.h)


def compiler_dir():
    """devkitPro's folder, or None."""
    try:
        cc = build.compiler()
    except (SystemExit, Exception):                     # (none here)
        return None
    d = cc and cc.get("dir")                            # (no compiler: None)
    return d if d and os.path.isfile(os.path.join(d, "libnx", "include", "deko3d.h")) else None


def made(out):
    """The program, or why there is none."""
    d = compiler_dir()
    if not d:
        return None, "no deko3d.h (devkitPro)"
    inc = os.path.join(out, "inc")
    for name, text in STUBS.items():
        os.makedirs(os.path.dirname(os.path.join(inc, name)), exist_ok=True)
        with open(os.path.join(inc, name), "w") as f:
            f.write(text)
    exe, sw = os.path.join(out, "dk_gl"), os.path.join(ROOT, "platform", "switch")
    p = subprocess.run(["g++", "-std=c++20", "-O1", "-w", "-fpermissive", "-D__SWITCH__", "-ffunction-sections", "-fdata-sections", "-I" + inc,
                        "-I" + os.path.join(ROOT, "ndskit", "runtime"), "-I" + sw, "-I" + os.path.join(sw, "third_party"), "-isystem", os.path.join(d, "libnx", "include"),
                        "-idirafter", os.path.join(d, "portlibs", "switch", "include"), os.path.join(ROOT, "tests", "dk_gl.cpp"),
                        "-Wl,--gc-sections", "-ldl", "-o", exe], capture_output=True, text=True)
    if p.returncode:
        raise RuntimeError("dk_gl.cpp: " + "\n".join(x for x in p.stderr.splitlines() if "error" in x or "undefined" in x)[:2000])
    return exe, ""


def drawn(exe, jobs, out, shaders=SHADERS, words=None, said=None, boxes=None):
    """[(job file, scale)] -> [the picture's bytes, RGBA8], or None: no OpenGL here. said: a list for (decoded, older) of each; boxes: one for how often
    a box was set to draw in."""
    names = [os.path.join(out, "%d.rgba" % k) for k in range(len(jobs))]
    p = subprocess.run([exe, shaders, *(str(x) for (j, s), n in zip(jobs, names) for x in (j, s, n))], capture_output=True, text=True, timeout=300,
                       env=dict(os.environ, **({} if words is None else {"DK_GL_WORDS": str(words)})))
    if p.returncode == 77:
        return None
    if p.returncode:
        raise RuntimeError("dk_gl: exit code %d: %s" % (p.returncode, (p.stdout + p.stderr)[-600:]))
    if said is not None:
        said += [(int(a), int(b)) for a, b in re.findall(r"^job .* decoded (\d+) older (\d+)$", p.stdout, re.M)]
    if boxes is not None:
        boxes += [int(a) for a in re.findall(r"^job .* boxes (\d+) ", p.stdout, re.M)]
    pictures = []
    for n in names:
        with open(n, "rb") as f:
            pictures.append(f.read())
    return pictures


def ds(rgba):
    """A pixel as the DS has it, 6 bits a colour, in 8: melonDS's pictures are so. Black where nothing was drawn."""
    if not rgba[3]:
        return 0, 0, 0
    six = [(v * 63 + 127) // 255 for v in rgba[:3]]
    return tuple(v << 2 | v >> 4 for v in six)


# ---- scenes ---------------------------------------------------------------------------------------------------
def in_w():
    """Shadows and translucent polygons in a frame whose depth is W (scenes.py has them in Z): nearer is a lesser w."""
    red, blue, mix, mid = (255, 0, 0), (0, 0, 255), (125, 0, 125), (128, 96)
    Q, dark = scenes.Quad, (125, 0, 0)
    under, over = Q(scenes.RED, 31, 1), Q(scenes.BLUE, 15, 2, w=0xF00)
    mask, shadow = Q(0, 15, 0, (96, 72, 160, 120), w=0x1100, flags=scenes.SHADOW), Q(0, 15, 3, (80, 60, 176, 132), w=0xF00, flags=scenes.SHADOW)
    beside = {(88, 96): red, (66, 50): red}
    return [scenes.Scene3D("in W: " + name, quads, at, wbuffer=True) for name, quads, at in (
        ("alpha 15 over red", [under, over], {mid: mix}), ("alpha 15 behind red", [under, over._replace(w=0x1100)], {mid: red}),
        ("alpha 31 over red", [under, over._replace(alpha=31)], {mid: blue}),
        ("a shadow", [under, mask, shadow], {mid: dark, **beside}), ("a mask in front of the ground", [under, mask._replace(w=0xF00), shadow], {mid: red, **beside}),
        ("a shadow of the ground's own ID", [under, mask, shadow._replace(id=1)], {mid: red, **beside}))]


def scene_jobs(out, jobs):
    these = scenes.threes() + in_w()
    m = scenes.Machine(these, out, jobs)
    with concurrent.futures.ThreadPoolExecutor(jobs) as ex:
        return list(zip(these, ex.map(lambda s: scenes.job(m, s), these)))


def scenes_right(n, these, pictures, scales, say=True):
    """How many colours are not as wanted; with say, each is a check of its own."""
    bad, k = 0, 0
    for s, _ in these:
        for scale in scales:
            px = pictures[k]
            k += 1
            for (x, y), want in s.at.items():
                at = ((y * scale + scale // 2) * 256 * scale + x * scale + scale // 2) * 4
                got = ds(px[at:at + 4])
                # (a known difference: ours is held to what it is, so that another one, or none, is seen)
                ours = (0, 0, 255) if s.name in KNOWN and (x, y) == (128, 96) else BLENDED.get(want, want)
                if ours != want:
                    bad += got != ours
                    if say:
                        n.check("%s, %dx: %d, %d, as known" % (s.name, scale, x, y), got, ours)
                        n.skip(1, "KNOWN difference: %s, %dx: %d, %d: the DS %s, we %s" % (s.name, scale, x, y, want, ours))
                    continue
                bad += got != want
                if say:
                    n.check("%s, %dx: %d, %d" % (s.name, scale, x, y), got, want)
    return bad


# ---- depth: jobs made here ------------------------------------------------------------------------------------
def job_file(path, tris, clear_depth=0x7FFF, wbuffer=True, disp=0, clear=31 << 16, fog=(0, 0, bytes(32)), tex=bytes(0x80000), pal=bytes(0x18000), of=(0, 0, 0), attr=0x001F80C0, ref=0, each=None, st=lambda x, y: (x, y), toon=(0,) * 32):
    """tris: [((ix, iy, w) * 3, 15-bit colour)], opaque. A corner may have a z behind its w; it is 0 else.
    of: the polygons' texture, its palette and whether they are translucent; a texel for each pixel of the DS.
    each: (attributes, texture, translucent) of each polygon, in place of attr and of. st: the texel at a corner."""
    verts, polys = [], []
    for k, (corners, colour) in enumerate(tris):
        for x, y, w, *z in corners:
            # (well inside a step of the shader's 6 bits; 63, the brightest, under a texture: it is left as it is)
            c = [(colour >> 5 * i & 31) + (.75 if of[0] else .25) for i in range(3)]
            verts.append(scenes.VERTEX.pack(round((x / 128 - 1) * w), round((1 - y / 96) * w), z[0] if z else 0, w, x, y, *c, *st(x, y)))
        polys.append(scenes.POLY.pack(3 * k, 3, each[k][0], each[k][1], 0, each[k][2], 1) if each else scenes.POLY.pack(3 * k, 3, attr | (k % 63 + 1) << 24, *of, 1))
    head = scenes.HEAD.pack(b"NDS3D2\0\0", len(verts), len(polys), disp, wbuffer, clear, clear_depth, 0, ref, *[0] * 8, *fog, *toon)
    with open(path, "wb") as f:
        f.write(head + b"".join(verts) + b"".join(polys) + tex + pal)


def nearest(tris, clear_depth):
    """{y * 256 + x: the triangle seen there (-1: the clear plane)}, but where a hair decides: on an edge, or two as near."""
    z24 = clear_depth * 512 + 511
    best, second, unsure = [z24] * (256 * 192), [1e30] * (256 * 192), set()
    who = [-1] * (256 * 192)
    for k, (c, _) in enumerate(tris):
        (x0, y0, w0), (x1, y1, w1), (x2, y2, w2) = c
        area = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)
        if not area:
            continue
        for y in range(max(0, min(y0, y1, y2) - 1), min(192, max(y0, y1, y2) + 1)):
            for x in range(max(0, min(x0, x1, x2) - 1), min(256, max(x0, x1, x2) + 1)):
                px, py = x + .5, y + .5
                a = ((x1 - px) * (y2 - py) - (x2 - px) * (y1 - py)) / area
                b = ((x2 - px) * (y0 - py) - (x0 - px) * (y2 - py)) / area
                g = 1 - a - b
                if min(a, b, g) < -1e-3:
                    continue
                at = y * 256 + x
                if min(a, b, g) < 1e-3:
                    unsure.add(at)
                    continue
                w = 1 / (a / w0 + b / w1 + g / w2)
                if w < best[at]:
                    second[at], best[at], who[at] = best[at], w, k
                elif w < second[at]:
                    second[at] = w
    return {at: who[at] for at in range(256 * 192) if at not in unsure and second[at] - best[at] > best[at] * 1e-5 + .01}


def depth_jobs(out):
    these = []
    for seed, (low, high, clear) in enumerate(((0x100, 0x3000, 0x7FFF), (0x1000, 0x40000, 0x7FFF), (0x400, 0x7FFFFF, 0x7FFF), (0x100000, 0x7FFFFF, 0x7FFF),
                                               (0x1000, 0x40000, 0x100), (1, 0x200, 0x7FFF))):
        r = random.Random(seed)
        tris = [(tuple((r.randrange(-40, 296), r.randrange(-30, 222), round(low * (high / low) ** r.random())) for _ in range(3)), r.randrange(1, 0x7FFF)) for _ in range(40)]
        path = os.path.join(out, "depth%d.3d" % seed)
        job_file(path, tris, clear)
        these.append(("W %X to %X, the clear depth %X" % (low, high, clear), path, tris, clear))
    return these


def depth_wrong(these, pictures, known):
    """How many pixels show another triangle than the nearest, job by job, of how many sure ones."""
    out = []
    for (_, _, tris, clear), px, sure in zip(these, pictures, known):
        # (a vertex colour c is 2c in the shader)
        flat = [tuple(v << 2 | v >> 4 for v in (2 * (colour >> 5 * i & 31) for i in range(3))) for _, colour in tris] + [(0, 0, 0)]
        out.append((sum(ds(px[4 * at:4 * at + 4]) != flat[k] for at, k in sure.items()), len(sure)))
    return out


# ---- fog in W: the clear plane, the clear image and a flat polygon, at the edge of a step --------------------------
def fog_jobs(out):
    """[(name, file, the 6-bit grey wanted)]: white fog over black, its table 0, 127, 127...: (127 of 128 counts as 128)"""
    these, table, white, black = [], bytes([0] + [127] * 31), 0x001F7FFF, 31 << 16 | 0x8000

    def wanted(z, offset, shift):
        q = max(z - offset * 0x200, 0) >> 2 << shift
        at, part = min(q >> 17, 32), q & 0x1FFFF
        if z < offset * 0x200 or at == 32:
            at, part = (0 if z < offset * 0x200 else 32), 0
        a, b = table[max(at - 1, 0)], table[min(at, 31)]
        den = (a * (0x20000 - part) + b * part) >> 17
        return 63 * (128 if den >= 127 else den) >> 7

    def add(name, z, offset, shift, **k):
        path = os.path.join(out, "fog%d.3d" % len(these))
        job_file(path, k.pop("tris", []), k.pop("clear_depth", 0x7FFF), disp=0x80 | shift << 8 | k.pop("disp", 0), clear=black, fog=(white, offset, table), **k)
        these.append((name, path, wanted(z, offset, shift)))
    for depth in (11768, 0x7FFF, 0x4001, 0x2000, 5000, 300, 1):
        z = depth * 512 + 511
        add("the clear plane at %d" % depth, z, depth - 1, 10, clear_depth=depth)
        image = struct.pack("<H", 0x8000) * 0x10000 + struct.pack("<H", 0x8000 | depth) * 0x10000
        add("a clear image at %d" % depth, z, depth - 1, 10, disp=0x4000, tex=bytes(0x40000) + image)
    for w in (0x1000, 0x12345, 0x1FFFFF, 0x200000):
        add("a polygon at w %X" % w, w, (w - 1) // 512 - 1, 10, tris=[(((-300, -300, w), (900, -300, w), (-300, 900, w)), 0)])
    return these


# ---- textures: a texel for each pixel, 256x256 of them --------------------------------------------------------------
def six(c):
    """A 15-bit colour, 6 bits each."""
    return tuple(v and 2 * v + 1 for v in (c & 31, c >> 5 & 31, c >> 10 & 31))


def texels(tex, pal, fmt, addr, base, clear0, size=(256, 192)):
    """The texels of a texture so large, or the 256x192 at the top of one of 256x256, as GBATEK has the formats: (6-bit colours, alpha 0-31). base: as PLTT_BASE has it."""
    colour = [six(c) for c, in struct.iter_unpack("<H", pal)]
    at = base * (4 if fmt == 2 else 8)                  # (in colours: 8 bytes in the format of 4 colours, else 16)

    def entry(k):
        return colour[(at + k) % len(colour)]
    out = []
    for i in range(size[0] * size[1]):
        x, y = i % size[0], i // size[0]
        if fmt == 5:
            block = addr + (y // 4 * (size[0] // 4) + x // 4) * 4
            two = tex[block + y % 4] >> x % 4 * 2 & 3
            info, = struct.unpack_from("<H", tex, 0x20000 + (0x10000 if block >= 0x40000 else 0) + block % 0x20000 // 2)
            mode, first = info >> 14, (info & 0x3FFF) * 2
            p, q = entry(first), entry(first + 1)
            if two < 2:
                got = (p, q)[two]
            elif mode in (0, 2):
                got = entry(first + two) if mode or two == 2 else None
            elif mode == 1:
                got = tuple((u + v) // 2 for u, v in zip(p, q)) if two == 2 else None
            else:
                got = tuple((5 * u + 3 * v) // 8 if two == 2 else (3 * u + 5 * v) // 8 for u, v in zip(p, q))
            out.append((got, 31) if got else ((0, 0, 0), 0))
        elif fmt == 7:
            c, = struct.unpack_from("<H", tex, addr + 2 * i)
            out.append((six(c), 31 * (c >> 15)))
        elif fmt in (1, 6):
            b = tex[addr + i]
            out.append((entry(b & 31), (b >> 5) * 4 + (b >> 6)) if fmt == 1 else (entry(b & 7), b >> 3))
        else:
            bits = {2: 2, 3: 4, 4: 8}[fmt]
            k = tex[addr + i * bits // 8] >> i * bits % 8 & (1 << bits) - 1
            out.append((entry(k), 0 if clear0 and not k else 31))
    return out


def texture_jobs(out):
    """[(name, file, the texels wanted)]"""
    r, these = random.Random(1), []
    tex, pal = bytearray(r.randbytes(0x80000)), r.randbytes(0x18000)
    # the first block of the 4x4 in slot 2: its first pair the palette's last two colours, its second the first two
    tex[0x40000:0x40004], tex[0x30000:0x30002] = b"\xE4" * 4, struct.pack("<H", 2 << 14 | (0xBFFE - 0x1401 * 8) // 2)
    for name, fmt, addr, base, clear0 in (("A3I5", 1, 0x1000, 0x123, 0), ("4 colours", 2, 0x2008, 0x1FFF, 0), ("4 colours, 0 clear", 2, 0x2008, 0x345, 1),
                                          ("16 colours", 3, 0x18, 0x17FF, 0), ("16 colours, 0 clear", 3, 0, 0x77, 1), ("256 colours", 4, 0x30000, 0x17F0, 0),
                                          ("256 colours, 0 clear", 4, 0x30000, 5, 1), ("4x4", 5, 0, 0, 0), ("4x4 in slot 2, its palette past the end", 5, 0x40000, 0x1401, 0),
                                          ("A5I3", 6, 0x70000, 0x17FF, 0), ("colours of its own", 7, 0x20000, 0, 0)):
        path = os.path.join(out, "tex%d.3d" % len(these))
        param = addr >> 3 | 3 << 16 | 5 << 20 | 5 << 23 | fmt << 26 | clear0 << 29
        job_file(path, [(((0, 0, 0x1000), (512, 0, 0x1000), (0, 384, 0x1000)), 0x7FFF)], disp=9, tex=tex, pal=pal, of=(param, base, fmt in (1, 6)))
        these.append((name, path, texels(tex, pal, fmt, addr, base, clear0)))
        if fmt in (1, 6):                               # (and of a polygon that is translucent itself)
            path = os.path.join(out, "tex%d.3d" % len(these))
            job_file(path, [(((0, 0, 0x1000), (512, 0, 0x1000), (0, 384, 0x1000)), 0x7FFF)], disp=9, tex=tex, pal=pal, of=(param, base, True), attr=0x80C0 | 12 << 16)
            these.append((name + " under alpha 12", path, [(c, (a + 1) * 13 - 1 >> 5) for c, a in these[-1][2]]))
    return these


# ---- what can be seen of a polygon (texels.h) ---------------------------------------------------------------------------
def texels_of(r, fmt, kinds):
    """The slots with a 256x192 texture (of 256x256) at 0 whose texels are of these alphas alone: c 0, p 1-30, f 31. Its last texel is each kind's
    first: a texture is not known by its beginning."""
    tex, n = bytearray(0x80000), 65536
    if fmt == 5:
        for b in range(n // 16):
            clear = kinds == "c" or "c" in kinds and b == n // 16 - 1
            struct.pack_into("<I", tex, b * 4, 0xFFFFFFFF if clear else r.getrandbits(32) & 0x55555555)
            struct.pack_into("<H", tex, 0x20000 + b * 2, r.getrandbits(1) << 14 | r.randrange(64) if clear or b & 1 else 2 << 14 | r.randrange(64))
        return tex
    if fmt == 7:
        for i in range(n):
            clear = kinds == "c" or "c" in kinds and i == n - 1
            struct.pack_into("<H", tex, i * 2, r.getrandbits(15) | (not clear) << 15)
        return tex
    bits = {1: 8, 2: 2, 3: 4, 4: 8, 6: 8}[fmt]
    of = {1: {"c": (0, 31), "p": (32, 223), "f": (224, 255)}, 6: {"c": (0, 7), "p": (8, 247), "f": (248, 255)}}.get(fmt, {"c": (0, 0), "f": (1, (1 << bits) - 1)})
    for i in range(n):
        lo, hi = of[kinds[0] if i >= n - len(kinds) + 1 or len(kinds) == 1 else kinds[-1]] if i < n - 1 else of[kinds[0]]
        tex[i * bits // 8] |= r.randint(lo, hi) << i * bits % 8
    return tex


def texels_full(tex, i):
    return tex[i] >= 0xF8                               # (of format 6)


def kinds(n, exe, out):
    r, pal, these = random.Random(2), random.Random(3).randbytes(0x18000), []
    for fmt in range(1, 8):
        for of in ("c", "f", "cf") + (("p", "cp", "pf") if fmt in (1, 6) else ()):
            tex = texels_of(r, fmt, of)
            got = texels(tex, pal, fmt, 0, 0, 1)
            # (the 64 rows under the screen hold the last texel: what the texture has, not what is seen, decides)
            for alpha, decal, ref in ((31, 0, None), (12, 0, None), (31, 1, None), (12, 1, None), (31, 0, 30), (12, 0, 12), (12, 0, 5)):
                path = os.path.join(out, "kind%d.3d" % len(these))
                param = 3 << 16 | 5 << 20 | 5 << 23 | fmt << 26 | 1 << 29
                seen = fmt in (1, 6) or alpha < 31                          # (translucent, as gx.cpp has it)
                job_file(path, [(((0, 0, 0x1000), (512, 0, 0x1000), (0, 384, 0x1000)), 0x7FFF)], disp=9 | (ref is not None) << 2, tex=tex, pal=pal, of=(param, 0, seen),
                         attr=0x80C0 | alpha << 16 | decal << 4, ref=ref or 0)
                want, shown = [], set()
                for colour, a in got:
                    if decal:
                        colour, a = tuple(63 if not a else c if a == 31 else (c * a + 63 * (31 - a)) >> 5 for c in colour), alpha
                    else:
                        a = ((a + 1) * (alpha + 1) - 1) >> 5
                    a = 0 if ref is not None and a <= ref else a
                    shown.add(a and 1 + (a == 31))
                    want.append((colour, a))
                most = alpha if decal or "f" in of else ((30 if "p" in of else 0) + 1) * (alpha + 1) - 1 >> 5
                parts = 0 if most <= (ref or 0) else 1
                if parts and seen and alpha == 31 and not decal:
                    parts = ("f" in of) + ("p" in of and ref is None)
                these.append(("format %d, texels %s, alpha %d%s%s" % (fmt, of, alpha, ", decal" * decal, "" if ref is None else ", none under %d" % (ref + 1)), path, want, parts))
    names = [p + ".rgba" for _, p, _, _ in these]
    p = subprocess.run([exe, SHADERS, *(x for (_, j, _, _), o in zip(these, names) for x in (j, "1", o))], capture_output=True, text=True, timeout=300)
    draws = [int(x.split()[7]) // 3 for x in p.stdout.splitlines() if x.startswith("job ")]
    n.check("what can be seen: all drawn", (p.returncode, len(draws)), (0, len(these)))
    for (name, _, want, parts), o, s in zip(these, names, draws):
        with open(o, "rb") as f:
            n.check("what can be seen, %s: pixels of another colour" % name, texture_wrong(want, f.read()), 0)
        n.check("what can be seen, %s: the draws over the screen" % name, s, parts)
    # a near polygon, then one behind it: what it hides is not worked out where nothing of it is thrown away; and seen through
    # its clear texels, by the colour, the depth and the ID it leaves (a third polygon, translucent, of the near one's ID)
    whole = lambda w: ((0, 0, w), (512, 0, w), (0, 384, w))                                                                                    # noqa: E731
    for of, fmt in (("f", 4), ("cf", 4), ("f", 7), ("cf", 7), ("cf", 5), ("f", 6), ("pf", 6)):
        tex, param = texels_of(r, fmt, of), 3 << 16 | 5 << 20 | 5 << 23 | fmt << 26 | 1 << 29
        if of == "cf":                                      # (half of them clear)
            for i in range(0, 65536, 512):
                if fmt == 4:
                    tex[i:i + 256] = bytes(256)
                elif fmt == 7:
                    tex[2 * i:2 * i + 512] = bytes(512)
        path = os.path.join(out, "hidden.3d")
        flags = 0x8C0 | 31 << 16
        job_file(path, [(whole(0xE00), 0x7FFF), (whole(0x1000), 0x001F), (whole(0xF00), 0x7C00)], disp=9, tex=tex, pal=pal,
                 each=[(flags | 1 << 24, param, fmt == 6), (flags | 2 << 24, 0, 0), (0xC0 | 15 << 16 | 1 << 24, 0, 1)])
        o = path + ".rgba"
        p = subprocess.run([exe, SHADERS, path, "1", o], capture_output=True, text=True, timeout=60)
        with open(o, "rb") as f:
            px = f.read()
        want = [(c, 31) if a == 31 or fmt == 6 and a else None for c, a in texels(tex, pal, fmt, 0, 0, 1)]
        # (the near one's own colour is 62 of 63; behind: red, the blue one of alpha 15 over it, 15 of 31 of the way)
        bad = sum(abs(px[4 * i + k] - (((c[0][k] + 1) * 63 - 1 >> 6) * 255 / 63 if c else (131.6, 0, 123.4)[k])) > 3 for i, c in enumerate(want) if fmt != 6 or c and texels_full(tex, i) for k in range(3))
        n.check("behind a polygon of format %d, texels %s: colours of another" % (fmt, of), bad, 0)
        if of == "f":
            n.check("behind a polygon of format %d, all of it seen: nothing hidden is worked out" % fmt, int(p.stdout.split("shaded ")[1].split()[0]), 256 * 192)
    def rect(x0, y0, x1, y1, w):
        return [((x0, y0, w), (x1, y0, w), (x1, y1, w)), ((x0, y0, w), (x1, y1, w), (x0, y1, w))]
    # opaque polygons in any order, whole and with holes, slanting from the eye to far away, in one plane, of the test
    # "equal", wireframes, then translucent ones and shadows, with and without edges and fog: their depth goes ahead of them
    # (display_dk.cpp, ahead). The picture is that of a frame where it does not: one that begins with a translucent polygon
    # (here of no pixel), which no game's does
    q = random.Random(5)
    whole_tex = texels_of(q, 6, "c")
    for i in range(65536):                              # (format 4: a third of it clear)
        whole_tex[i] = 0 if (i // 256 // 24 + i % 256 // 24) % 3 == 0 else i % 255 + 1
    same = less = more = 0
    for k in range(80):
        byw, polys = k % 2 > 0, []
        for _ in range(q.choice((3, 8, 20))):
            near, far = q.choice(((0xE00, 0xE00), (0xF00, 0xF00), (0x1000, 0x1000), (0x20, 0x200000), (0x800, 0x3000)))
            x, y, sx, sy = q.randrange(-40, 180), q.randrange(-40, 120), q.randrange(40, 300), q.randrange(40, 240)
            alpha = q.choice((31,) * 9 + (0,))
            attr = q.choice((0xC0,) * 5 + (0x40C0,)) | q.randrange(1, 6) << 24 | alpha << 16
            holes = q.random() < .3
            # (Z, of w: the near plane, a hair from it, between, a hair from the far one; each end its own)
            zn, zf = ((round(v * w) for v, w in ((q.choice((-1, -1, -.999, -.5, 0, 0, .5, .999)), near), (q.choice((-1, -.999, 0, 0, .5, .999, 1)), far))))
            polys += [(t, q.choice((0x7FFF, 0x001F, 0x7C1F, 0x03E0, 0x7C00)), attr, 3 << 16 | 5 << 20 | 5 << 23 | 4 << 26 | 1 << 29 if holes else 0, 0)
                      for t in (((x, y, far, zf), (x + sx, y, far, zf), (x + sx, y + sy, near, zn)), ((x, y, far, zf), (x + sx, y + sy, near, zn), (x, y + sy, near, zn)))]
        for _ in range(q.randrange(4)):
            x, y, w = q.randrange(0, 150), q.randrange(0, 100), q.choice((0xD00, 0xF00, 0x1800))
            attr = q.choice((0xC0 | 12 << 16 | 1 << 24, 0x8C0 | 20 << 16 | 2 << 24, 0xF0 | 15 << 16, 0xF0 | 15 << 16 | 3 << 24))
            polys += [(t, 0x7FE0, attr, 0, 1) for t in rect(x, y, x + 90, y + 80, w)]
        first = (((0, 0, 0x1000),) * 3, 0, 0xC0 | 12 << 16, 0, 1)
        seen = []
        for these_polys in (polys, [first] + polys):
            path = os.path.join(out, "ahead%d-%d.3d" % (k, len(seen)))
            job_file(path, [p[:2] for p in these_polys], disp=9 | (0, 0x20, 0xA0, 0x80)[k // 4 % 4] | 10 << 8, tex=whole_tex, pal=pal, wbuffer=byw, fog=(0x1234, 0, bytes(range(0, 128, 4))),
                     clear=0x3F1F8000, each=[(a, x, tr) for _, _, a, x, tr in these_polys])
            p = subprocess.run([exe, SHADERS, path, "3", path + ".rgba"], capture_output=True, text=True, timeout=60)
            with open(path + ".rgba", "rb") as f:
                seen.append((f.read(), int(p.stdout.split("shaded ")[1].split()[0])))
        same += seen[0][0] == seen[1][0]
        less += seen[0][1] < .9 * seen[1][1]
        more += seen[0][1] > seen[1][1]
    n.check("the depth ahead: the pictures without it", same, 80)
    # flat ones over the picture, all of which is seen: on the far plane (a map, a sky), where nothing is farther, a hair before
    # it, between, and on the near one; with others before them in the same run, and the clear depth behind all
    for z in (1, .999999, .5, 0, -.5, -1):
        for byw in (False, True):
            ground = [(tuple((x, y, 0x1000, round(z * 0x1000)) for x, y, _ in t), 0x7FFF) for t in rect(0, 0, 256, 192, 0) * 3]
            path = os.path.join(out, "flat.3d")
            job_file(path, ground + [(tuple((x, y, 0x1000, -0x1000) for x, y, _ in t), 0x001F) for t in rect(0, 0, 64, 192, 0)], disp=9, wbuffer=byw)
            px = drawn(exe, [(path, 3)], out)[0]
            n.check("the depth ahead: flat, at %g of w, by %s" % (z, "W" if byw else "Z"), [tuple(c > 200 for c in px[4 * (288 * 768 + x):][:3]) for x in (400, 700)], [(True,) * 3] * 2)
    n.check("the depth ahead: more worked out for none, a tenth less for a fifth", (more, less >= 16), (0, True))
    # a mask of a shadow, a polygon of which nothing is seen, another mask: the first one's marks are gone
    tri = lambda x0, x1: [((x0, 0, 0x1100), (x1, 0, 0x1100), (x1, 192, 0x1100)), ((x0, 0, 0x1100), (x1, 192, 0x1100), (x0, 192, 0x1100))]      # noqa: E731
    near = lambda q: [tuple((x, y, 0xE00) for x, y, _ in t) for t in q]                                                                        # noqa: E731
    mask, shade, clear = 0x80F0 & 0x30 | 0xC0 | 15 << 16, 0xF0 | 15 << 16 | 3 << 24, 0xC0 | 31 << 16 | 5 << 24
    path = os.path.join(out, "marks.3d")
    polys = [(t, 0x7C00, mask, 0, 1) for t in tri(0, 128)] + [(t, 0x7FFF, clear, 6 << 26 | 5 << 20 | 5 << 23, 1) for t in near(tri(0, 256))] + \
            [(t, 0x7C00, mask, 0, 1) for t in tri(128, 256)] + [(t, 0, shade, 0, 1) for t in near(tri(0, 256))]
    ground = [(tuple((x, y, 0x1000) for x, y, _ in t), 0x001F, 0xC0 | 31 << 16 | 1 << 24, 0, 0) for t in tri(0, 256)]
    job_file(path, [p[:2] for p in ground + polys], disp=9, each=[(a, x, tr) for _, _, a, x, tr in ground + polys])
    px = drawn(exe, [(path, 1)], out)[0]
    n.check("nothing seen between two masks: the first one's marks are gone", [px[4 * (96 * 256 + x)] > 200 for x in (64, 192)], [True, False])
    job_file(path, [p[:2] for p in ground + polys], disp=13, ref=15, each=[(a, x, tr) for _, _, a, x, tr in ground + polys])
    px = drawn(exe, [(path, 1)], out)[0]
    n.check("a mask and a shadow of alpha 15, none under 16: no shadow", [px[4 * (96 * 256 + x)] > 200 for x in (64, 192)], [True, True])
    # shadows under many figures, one after another: each mask begins with no marks (one that was not taken away would show
    # in the last shadow, which lies over all), and to take them away costs no layer over the screen
    spots, polys = [(16 + 32 * (k % 7), 8 + 45 * (k // 7)) for k in range(28)], []
    for x, y in spots:
        polys += [(t, 0x7C00, mask, 0, 1) for t in rect(x, y, x + 12, y + 9, 0x1100)] + [(t, 0, shade, 0, 1) for t in rect(x, y, x + 6, y + 9, 0xE00)]
    polys += [(t, 0, shade | 1 << 24, 0, 1) for t in rect(0, 0, 256, 192, 0xD00)]
    path = os.path.join(out, "figures.3d")
    job_file(path, [p[:2] for p in ground + polys], disp=9, each=[(a, x, tr) for _, _, a, x, tr in ground + polys])
    for scale in (1, 3):
        o = path + ".rgba"
        p = subprocess.run([exe, SHADERS, path, str(scale), o], capture_output=True, text=True, timeout=60)
        with open(o, "rb") as f:
            px = f.read()
        dark = [[px[4 * (((y + 4) * scale + 1) * 256 * scale + (x + dx) * scale + 1)] < 200 for dx in (3, 9, 20)] for x, y in spots]
        n.check("28 shadows at %dx: each where its own mask is, the last where the last mask is" % scale, dark, [[True, False, False]] * 27 + [[True, True, False]])
        n.check("28 shadows at %dx: layers over the screen worked out" % scale, int(p.stdout.split("shaded ")[1].split()[0]) / (49152 * scale * scale) < 1.5, True)
    return len(these)


def wrap_jobs(out):
    """[(name, file, the pixels wanted)]: each way a texture goes on past its sides, the formats and sizes in turn."""
    r, these = random.Random(4), []
    tex, pal, toon = r.randbytes(0x80000), r.randbytes(0x18000), [r.getrandbits(15) for _ in range(32)]

    def on(v, size, again, over):
        if not again:
            return min(max(v, 0), size - 1)
        return size - 1 - v % size if over and v // size & 1 else v % size
    for k in range(48):
        ways, fmt, mode = k & 15, (3, 5, 7, 4, 2, 1, 6)[k % 7], ("", "toon", "highlight")[k // 16]
        a, b = r.randrange(5), r.randrange(5)
        # (from anywhere: past the slots' end the texture goes on at their beginning)
        w, h, addr, base, red = 8 << a, 8 << b, 0x7FFF8 - 8 * (k // 7) if fmt in (3, 7) else r.randrange(0x10000 >> 3) << 3, r.randrange(0x1800), r.randrange(32)
        path = os.path.join(out, "wrap%d.3d" % k)
        seen = texels(tex + tex[:0x20000], pal, fmt, addr, base, 1, (w, h))
        job_file(path, [(((0, 0, 0x1000), (512, 0, 0x1000), (0, 384, 0x1000)), red | 9 << 5 | 20 << 10)], disp=9 | (mode == "highlight") << 1, tex=tex, pal=pal,
                 of=(addr >> 3 | ways << 16 | a << 20 | b << 23 | fmt << 26 | 1 << 29, base, fmt in (1, 6)), attr=0x001F80C0 | bool(mode) << 5, st=lambda x, y: (2 * x - 200, 3 * y - 250), toon=toon)
        under = six(toon[red]) if mode == "toon" else (2 * red + 1,) * 3 if mode else (2 * red + 1, 19, 41)
        more = six(toon[red]) if mode == "highlight" else (0, 0, 0)
        want = []
        for i in range(256 * 192):
            c, alpha = seen[on(3 * (i >> 8) - 250, h, ways & 2, ways & 8) * w + on(2 * (i & 255) - 200, w, ways & 1, ways & 4)]
            want.append((tuple(min(((u + 1) * (v + 1) - 1 >> 6) + m, 63) for u, v, m in zip(c, under, more)), alpha))
        these.append(("format %d, %dx%d, ways %X%s" % (fmt, w, h, ways, mode and ", " + mode), path, want))
    return these


def texture_wrong(want, px, one=False):
    """How many pixels have another colour (one: 1 as soon as there is one). (Blended, a / 31 over black: the GPU's rounding may be a step of 63 off.)"""
    bad = abs(len(px) - 4 * len(want))
    for i, (c, a) in enumerate(want):
        got = [(v * 63 + 127) // 255 for v in px[4 * i:4 * i + 3]]
        bad += any(abs(g - v * a / 31) > (0 if a in (0, 31) else 1) for g, v in zip(got, c))
        if one and bad:
            return 1
    return bad


FAULTS = {
    "the vertices' depth 1 - 1 / w": ("render_vsh.glsl", "a_pos.z * w, w)", "(1.0 - a_pos.z) * w, w)"),
    "the w depth in half the range": ("render_vsh.glsl", "a_pos.z * w, w)", "(a_pos.z * 0.0009765625 + 0.5) * w, w)"),
    "w brought back by the division alone": ("fog_fsh.glsl", "? w_back(d)", "? uint(1.0 / d + 0.25)"),
    "a polygon's w taken for a clear depth near it": ("fog_fsh.glsl", "floatBitsToInt(d)) <= 1", "floatBitsToInt(d)) <= 8"),
    "the equal test's depth w itself": ("render_fsh.glsl", "return 1.0 / max(v_wraw, 1.0);", "return v_wraw / 16777215.0;"),
    "the second pair of a 4x4 block's colours": ("render_fsh.glsl", "(second ? 2u : 0u)", "0u"),
    "a texture turned over where it only goes round": ("render_vsh.glsl", "mix(uvec2(0u), size, turned)", "size"),
    "a palette's end not gone round": ("render_fsh.glsl", "min(i, i - 0xC000u)", "min(i, 0xBFFFu)"),
    "a decoded colour mixed one too high": ("render_fsh.glsl", "* 0.015625 + 0.015625) - 0.015625)", "* 0.015625 + 0.015625))"),
    "a decoded texture's clear texels drawn": ("render_fsh.glsl", "if (!seen) discard;", ""),
    "a decoded texture not turned over": ("render_fsh.glsl", "v ^= mix(uvec2(0u), v_wrap.xy, notEqual(v & v_wrap.zw, uvec2(0u)));\n#endif", "#endif"),
    "a highlight's colour not added": ("render_fsh.glsl", "min(rgb + shade, 63.0)", "rgb"),
    "a toon's colour as the vertices give it": ("render_fsh.glsl", "high ? col.rrr : shade", "col.rrr"),
    "a decoded texture's own alpha not mixed": ("render_fsh.glsl", "(float(own) + 1.0) * v_flat.w - 0.03125", "float(own)")}


# ---- the order of the lists: steps (dk_gl.cpp) and what the GPU is given. o1: the 3D of job 1 for a capture, p1: its picture --
ORDERS = {
    "no captures: each picture at once": ("lvlvlv", "p1 p2 p3"),
    "a capture in every frame": ("LrvLrvLrvLrv", "o1 o2 p1 o3 p2 o4 p3"),
    "a capture expected, none made": ("LvLvLvL", "o1 o2 p1 o3 p2 o4 p3"),
    "the captures stop": ("LrvLrvlvlv", "o1 o2 p1 p2 p3 p4"),
    "two pictures with no line 215 between": ("LrvvvLrv", "o1 p1 p1 o2 p1"),
    "a capture not expected": ("lvlrvlv", "p1 o2 p2 p3"),
    "all done, with a picture not sent yet": ("LrvLrvx", "o1 o2 p1 p2")}


# ---- the GPU's memory when the display closes: steps, and how many blocks they make (code, time, read, images, data, decoded textures; the 3D's
# two targets; the kept pictures; one more target for each other scale) --
CLOSED = {
    "while it was being opened": ("!", 3),
    "nothing drawn": ("c", 8),
    "no captures": ("lvlvc", 8),
    "a captured picture kept": ("lklkc", 9),
    "kept, a picture not sent yet": ("LrkLrkc", 9),
    "kept, then another scale": ("lk3lvc", 10),
    "kept at two scales": ("lk3lkc", 11),
    "kept, then the DS's own size": ("lk1lkc", 10)}


def closed(n, exe):
    def said(*args):
        p = subprocess.run([exe, SHADERS, "order", *args], capture_output=True, text=True, timeout=60)
        return p.returncode, [x for x in p.stdout.splitlines() if x.startswith("closed") or x in ("in use", "again", "none")]
    for name, (steps, made) in CLOSED.items():
        n.check("the display closed, %s (%s)" % (name, steps), said(steps), (0, ["closed, %d blocks made, 0 left" % made]))
    steps, made = CLOSED["kept at two scales"]
    for k in range(1, made + 1):
        n.check("block %d not given back is seen" % k, said(steps, str(k)), (0, ["closed, %d blocks made, 1 left" % made]))


# ---- the GPU stopped by the console: steps, and what is told as not done --
def kept_whole(n, exe):
    """The pictures kept of captures: the image a frame was drawn into goes to the slot, not a copy of it, so the frames after it
    must be drawn elsewhere, whatever is kept when, the same 3D twice included, with a pass over the picture or none."""
    for steps in ("lkhlvhlkhlvhlkhlkh", "lkkhlvhkhlvh", "lkvkhlkhvhkhlvlvh", "LrkhLrkhLrvhLrkh", "glkhlkhlvhkkhlvh", "lkh3lvhlkhlkhlvh"):
        p = subprocess.run([exe, SHADERS, "order", steps], capture_output=True, text=True, timeout=60)
        n.check("the kept pictures stay as they were (%s)" % steps, (p.returncode, [x for x in p.stdout.splitlines() if x in ("held", "lost")]), (0, ["held"] * steps.count("h")))


def screens(n, exe):
    """The shader that puts the screens together, on words, 3D and kept pictures made up, against whole numbers."""
    for steps in ("lvCCCC", "lkvlkvlvCCCCCCCC", "3lkvlkvlvCCCC"):
        p = subprocess.run([exe, SHADERS, "order", steps], capture_output=True, text=True, timeout=100)
        said = [x for x in p.stdout.splitlines() if x in ("alike", "differs") or x.startswith("screens")]
        n.check("the screens put together (%s)" % steps, (p.returncode, said), (0, ["alike"] * steps.count("C")))


def measured(n, exe):
    """"Measure the GPU" off: not one command more; on: the times asked for and one barrier after a capture's copy, no other list or order."""
    def said(steps):
        """Up to each "#": (the counters asked for, the barriers), and what was given and shown."""
        p = subprocess.run([exe, SHADERS, "order", steps], capture_output=True, text=True, timeout=60)
        parts, seen = [], []
        for x in p.stdout.splitlines():
            if x.startswith("asked"):
                parts.append((int(x.split()[1]), int(x.split()[3]), seen))
                seen = []
            elif not x.startswith("llvmpipe"):
                seen.append(x)
        n.check("the GPU's time, %s: done to its end" % steps, (p.returncode, len(parts), seen), (0, steps.count("#"), []))
        return parts
    # (a list: its beginning, each of its passes, and four counts round the 3D's draws)
    # (a captured picture is kept by a change of images, not by a copy: no pass and no barrier for it)
    for name, steps, asked, copies, barriers, once in ("no captures", "lvlvlv", 3 * 9, 0, 3 * 3, 0), ("a capture in every frame", "LrvLrvLrv", 3 * 9 + 3 * 7, 3, 3 * 3 + 3 * 2, 0), ("fog, and pictures kept", "glklkLrklv", 4 * 10 + 3 + 3, 1, 4 * 4 + 2 * 2, 1):
        off, again = said("x#" + steps + "x#" + steps + "x#")[1:]       # (the first time and once more: what stays bound or is made once)
        on, put_off = said("xm#" + steps + "xM#" + steps + "x#")[1:]
        n.check("the GPU's time, %s: off, the GPU is asked for nothing, and has the barriers the pictures want" % name, (off[:2], again[:2]), ((0, barriers + once), (0, barriers)))
        n.check("the GPU's time, %s: on, it is asked at each pass, and waits after each capture's copy" % name, (on[0], on[1] - off[1]), (asked, copies))
        n.check("the GPU's time, %s: the lists the same on and off" % name, on[2], off[2])
        n.check("the GPU's time, %s: put off again, as it was before" % name, put_off, again)


def compiled(n):
    """What uam made for the Switch, which nothing here can run: no jump by the stack that a return from the middle of main()
    becomes (PRET, RET), and no source that picks a vector's component by an index, which uam takes for its x."""
    d = os.path.join(SHADERS, "dksh")
    names = sorted(x for x in os.listdir(d) if x.endswith(".dksh"))
    n.check("the Switch's shaders: each that the builder lists, no other", names, sorted(s + ".dksh" for s in build.SHADERS))
    for name in names:
        with open(os.path.join(d, name), "rb") as f:
            b = f.read()
        _, _, at, size, programs, _ = struct.unpack_from("<6I", b)
        entry = struct.unpack_from("<2I", b, programs)[1]
        words = [struct.unpack_from("<Q", b, at + k)[0] >> 52 for k in range(entry + 0x50 & ~7, size, 8) if (k - 0x80) % 32]
        n.check("%s: it ends (EXIT is there), and has no PRET, no RET" % name, (0xE30 in words, 0xE27 in words, 0xE32 in words), (True, False, False))
    for name in sorted(x for x in os.listdir(SHADERS) if x.endswith(".glsl")):
        with open(os.path.join(SHADERS, name), encoding="utf-8") as f:
            text = re.sub(r"//.*", "", f.read())
        n.check("%s: no component of a vector by an index that is not a number" % name, re.findall(r"\]\s*\[[^\]]*[A-Za-z][^\]]*\]", text), [])


def picture(n):
    return "the picture of VBlank %d at 2x" % n


def capture(n):
    return "the 3D for a capture of VBlank %d at 1x" % n


STOPPED = {
    "seen when the slot's turn comes": ("lvlvflv", [picture(1), picture(2)]),
    "seen as a list is given": ("lvFlv", [picture(1), picture(2)]),
    "seen as a capture's list is given": ("lvFLr", [picture(1), capture(2)]),
    "seen while a capture is waited for": ("Lfr", [capture(1)]),
    "a picture held back": ("LrvFLrv", [capture(2)]),
    "after a capture that was waited for, and the picture before it": ("lvLrFvl", [picture(2)]),
    "seen while the scale changes": ("lvf3", [picture(1)]),
    "seen at the end": ("lvfc", [picture(1)])}


def decoded(n, out):
    exe = os.path.join(out, "decoded")
    p = subprocess.run(["g++", "-std=c++20", "-O2", "-Wall", "-Wextra", "-fsanitize=address,undefined", "-I" + os.path.join(ROOT, "ndskit", "runtime"),
                        os.path.join(ROOT, "tests", "decoded.cpp"), "-o", exe], capture_output=True, text=True)
    n.check("decoded.cpp builds, with no warning", (p.returncode, p.stderr[-600:]), (0, ""))
    if p.returncode:
        return
    seeds = {"random": 5, "churn": 2, "largest": 7}         # (largest: each format)
    runs = [(c, str(k)) for c in subprocess.run([exe, "list"], capture_output=True, text=True).stdout.split() for k in range(seeds.get(c, 1))]
    n.check("the decoded textures' cases", len(runs), 20)
    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        for a, p in zip(runs, ex.map(lambda a: subprocess.run([exe, *a], capture_output=True, text=True, timeout=120), runs)):
            n.check("the decoded textures, %s %s" % a, (p.returncode, [x for x in p.stdout.splitlines() if x.startswith("FAILED")][:3], p.stderr[-300:]), (0, [], ""))


# ---- what a list reads stays until the GPU is done with it (display_dk.cpp, oldest_list) ----------------------------
LIVES = {
    "frame after frame": "lv" * 30, "a capture in every frame": "Lrv" * 30, "captures now and then": "lvlvLrvlvLrLrv" * 6,
    "a picture held back, and captures behind it": "Lrv" + "LrvrLrLrv" * 8, "pictures and no 3D between them": "lvvvLrvvLvvv" * 6,
    "the scale changed": "lvLrv2lvLrv3Lrvlv1lvLrv" * 2, "kept pictures": "LrkLrklklk" * 5, "all waited for": "LrvlvxLrvx" * 6}


def lives(n, exe):
    r = random.Random(3)
    these = dict(LIVES, **{"steps at random %d" % k: "".join(r.choice(("lv", "Lrv", "Lr", "Lv", "v", "lk", "Lrk", "x")) for _ in range(60)) for k in range(6)})

    def said(steps):
        p = subprocess.run([exe, SHADERS, "order", steps], capture_output=True, text=True, timeout=100)
        x = p.stdout.splitlines()
        return p.returncode, x.count("written over"), [w for w in ("lost", "wait", "twice", "another", "none") if w in x], [int(v) for v in x[-1].split()[1::2] if v.isdigit()][:1] or [0], x[-1]
    with concurrent.futures.ThreadPoolExecutor(6) as ex:
        for (name, steps), (code, over, wrong, read, last) in zip(these.items(), ex.map(lambda s: said("t" + s), these.values())):
            n.check("what the GPU still reads is left alone, %s" % name, (code, over, wrong, read[0] >= 10), (0, 0, [], True))
        for (name, steps), (code, over, *_) in zip(LIVES.items(), ex.map(lambda s: said("T" + s), LIVES.values())):
            if name != "all waited for":
                n.check("lists forgotten are seen, %s" % name, over > 0, True)


# ---- the short shaders and the older ones in one picture ------------------------------------------------------------
def mixed(n, exe, out):
    """Pictures of everything at once, in no order: each format and none, opaque, translucent, shadows, toon, decals, lines, the
    test "equal", fog, edges, the alpha test, by Z and by W; more polygons than there are runs. With all textures decoded, with
    room for some, for none: the same bytes. In a third of them the textures are clear but for a patch, and the polygons lean away:
    what cut.h leaves out of a decoded one with an alpha of its own, and the older shaders go over all the same."""
    jobs = []
    for k in range(36):
        r = random.Random(100 + k)
        tex, pal = r.randbytes(0x80000), r.randbytes(0x18000)
        many = 3600 if k % 12 == 11 else r.randrange(20, 90)
        if patches := k % 3 == 1:
            clear = bytearray(0x80000)
            for at in range(0, 0x20000, 0x1000):            # (each place that a texture here begins at, 64 texels wide)
                s0, t0 = r.randrange(56), r.randrange(56)
                s1, t1 = r.randrange(s0 + 1, 65), r.randrange(t0 + 1, 65)
                for t in range(t0, t1):
                    clear[at + 64 * t + s0:at + 64 * t + s1] = tex[at + 64 * t + s0:at + 64 * t + s1]
            tex = bytes(clear)
        tris, each = [], []
        for i in range(many):
            x, y, s = r.randrange(-40, 240), r.randrange(-40, 180), 12 if many > 1000 else r.randrange(20, 200)
            w = r.randrange(0x800, 0x2000)
            w2, w3 = [r.randrange(0x400, 0x8000) for _ in "23"] if patches else (w, w)
            tris.append((((x, y, w, r.randrange(-w, w)), (x + s, y + r.randrange(20), w2, 0), (x + r.randrange(20), y + s, w3, 0)), r.getrandbits(15)))
            fmt = r.choice((1, 6, 6, 5) if patches else (0, 1, 2, 3, 4, 5, 5, 5, 6, 7))
            alpha = r.choice((31, 31, 31, 31, 0, 12, 24))
            mode = r.choice((0,) * 8 + (1, 2, 3))
            seen = mode == 3 or 0 < alpha < 31 or fmt in (1, 6)
            attr = 0xC0 | mode << 4 | r.getrandbits(1) << 11 | (r.randrange(4) == 0) << 14 | r.getrandbits(1) << 15 | alpha << 16 | r.randrange(0, 8) << 24
            param = r.randrange(12) << 9 | r.randrange(16) << 16 | r.randrange(4) << 20 | r.randrange(4) << 23 | fmt << 26 | r.getrandbits(1) << 29
            each.append((attr, param, seen))
        order = sorted(range(many), key=lambda i: each[i][2])       # (the translucent ones last, as the DS has them)
        path = os.path.join(out, "mixed%d.3d" % k)
        job_file(path, [tris[i] for i in order], wbuffer=bool(k & 1), disp=1 | r.getrandbits(1) << 1 | (k >> 1 & 1) << 2 | (k % 5 != 0) << 3 | (k >> 2 & 1) << 5 | (k >> 3 & 1) << 7 | 4 << 8,
                 ref=r.randrange(20), fog=(0x001F7C1F, 0x2000, bytes(min(127, 4 * i) for i in range(32))), tex=tex, pal=pal, each=[each[i] for i in order],
                 st=lambda x, y: (x * .7 - 20, y * .9 - 30), toon=[r.getrandbits(15) for _ in range(32)])
        jobs += [(path, 1), (path, 3)]
    if exe is None:
        return jobs
    ways = {"all decoded": None, "room for some": 6000, "for a few": 700, "none": 0}
    for w in ways:
        os.makedirs(os.path.join(out, "mixed-" + w))
    said, boxes = {w: [] for w in ways}, {w: [] for w in ways}
    with concurrent.futures.ThreadPoolExecutor(4) as ex:
        px = dict(zip(ways, ex.map(lambda w: drawn(exe, jobs, os.path.join(out, "mixed-" + w), SHADERS, ways[w], said[w], boxes[w]), ways)))
    # (that the ways are what they are called: in how many pictures there are both kinds of polygon, decoded ones alone, others alone)
    kinds = {w: (len(said[w]), sum(a > 0 < b for a, b in said[w]), sum(a > 0 == b for a, b in said[w]), sum(b > 0 == a for a, b in said[w])) for w in ways}
    # (but for the three pictures of 3,600 polygons, whose textures are more than one frame may decode)
    n.check("all decoded: with nothing but decoded ones", kinds["all decoded"], (len(jobs), 6, len(jobs) - 6, 0))
    n.check("none: with nothing but others", kinds["none"], (len(jobs), 0, 0, len(jobs)))
    n.check("room for some, for a few: both in most pictures", [kinds[w][1] > len(jobs) // 2 for w in ("room for some", "for a few")], [True, True])
    for w in list(ways)[:3]:
        n.check("polygons of every kind in one picture, %s against none: pictures that differ" % w, [os.path.basename(j) + " at %d" % s for (j, s), a, b in zip(jobs, px[w], px["none"]) if a != b], [])
    n.check("polygons drawn only where they have something to show", sum(boxes["all decoded"]) - sum(boxes["none"]) > 300, True)
    n.check("... and they are not alike", len(set(px["none"])) > 60, True)


def stopped(n, exe):
    for name, (steps, left) in STOPPED.items():
        p = subprocess.run([exe, SHADERS, "order", steps], capture_output=True, text=True, timeout=60)
        said = [x for x in p.stdout.splitlines() if x in ("GPU_FAULT", "ended by deko3d", "in use", "again", "none") or x.startswith("closed")]
        why = [x for x in p.stderr.splitlines() if "stopped" in x]
        n.check("the GPU stopped, %s (%s)" % (name, steps), (p.returncode, said[:1], [x.split(", ")[-1] for x in said[1:]], why),
                (1, ["GPU_FAULT"], ["0 left"], ["display: the GPU was stopped: page fault, a write at 0123456789, info 00000011 (notice 31, memory fault); not done: " + "; ".join(left)]))


def orders(n, exe):
    for name, (steps, want) in ORDERS.items():
        p = subprocess.run([exe, SHADERS, "order", steps], capture_output=True, text=True, timeout=60)
        got = [x for x in p.stdout.splitlines() if not x.startswith("llvmpipe")]
        said = " ".join(got).replace("one ", "o").replace("view ", "p")
        n.check("the order, %s (%s)" % (name, steps), (p.returncode, said), (0, " ".join(w + " show" * (w[0] == "p") for w in want.split())))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 4))
    ap.add_argument("--build", metavar="DIR")
    a = ap.parse_args()
    if a.build:
        os.makedirs(a.build, exist_ok=True)
        exe, why = made(a.build)
        print(exe or why)
        return not exe
    n = scenes.Count()
    compiled(n)
    with tempfile.TemporaryDirectory(prefix="nds-nx-render-") as out:
        exe, why = made(out)
        depths = depth_jobs(out) if exe else []
        fogs = fog_jobs(out) if exe else []
        images = texture_jobs(out) + wrap_jobs(out) if exe else []
        if exe and drawn(exe, [(depths[0][1], 1)], out) is None:
            exe, why = None, "no OpenGL 4.5 without a window"
        if not exe:
            n.missing(1, "the renderer: " + why)
        else:
            with concurrent.futures.ProcessPoolExecutor(a.jobs) as ex:
                sure = list(ex.map(nearest, [d[2] for d in depths], [d[3] for d in depths]))
            orders(n, exe)
            closed(n, exe)
            stopped(n, exe)
            kept_whole(n, exe)
            screens(n, exe)
            measured(n, exe)
            looks = kinds(n, exe, out)
            decoded(n, out)
            lives(n, exe)
            mixed(n, exe, out)
            these = scene_jobs(out, a.jobs)
            scales = (1, 3)

            def all_of(name, shaders):
                d = os.path.join(out, name)
                os.makedirs(d)
                px = drawn(exe, [(j, s) for _, j in these for s in scales] + [(d[1], 1) for d in depths] + [(f[1], 1) for f in fogs + images], d, shaders)
                a, b = len(these) * len(scales), len(these) * len(scales) + len(depths)
                os.makedirs(d + "-plain")
                plain = drawn(exe, [(f[1], 1) for f in images], d + "-plain", shaders, 0)      # (by the shaders that read the DS's formats)
                return px[:a], px[a:b], px[b:b + len(fogs)], px[b + len(fogs):] + plain
            images_both = images + [("not decoded, " + name, path, want) for name, path, want in images]
            px, dx, fx, tx = all_of("as-it-is", SHADERS)
            for (name, _, want), p in zip(images_both, tx):
                n.check("a texture, %s: pixels of another colour" % name, texture_wrong(want, p), 0)
            for (name, _, want), p in zip(fogs, fx):
                n.check("fog in W, %s" % name, {(v * 63 + 127) // 255 for at in (0, 96 * 256 + 128, 256 * 192 - 1) for v in p[4 * at:4 * at + 3]}, {want})
            scenes_right(n, these, px, scales)
            for (name, *_), (bad, of) in zip(depths, depth_wrong(depths, dx, sure)):
                n.check("%s: enough pixels looked at" % name, of > 5000, True)
                n.check("%s: pixels that show another triangle than the nearest" % name, bad, 0)
            def fault(k, f, was, now):
                d = os.path.join(out, "shaders%d" % k)
                shutil.copytree(SHADERS, d)
                with open(os.path.join(d, f), encoding="utf-8") as g:
                    text = g.read()
                with open(os.path.join(d, f), "w", encoding="utf-8") as g:
                    g.write(text.replace(was, now))
                px, dx, fx, tx = all_of("fault%d" % k, d)
                return text.count(was), (scenes_right(scenes.Count(), these, px, scales, False) or any((p[1] * 63 + 127) // 255 != want for (_, _, want), p in zip(fogs, fx)) or
                                         any(texture_wrong(want, p, True) for (_, _, want), p in zip(images_both, tx)) or sum(b for b, _ in depth_wrong(depths, dx, sure)))
            with concurrent.futures.ThreadPoolExecutor(a.jobs) as ex:
                for name, (there, wrong) in zip(FAULTS, ex.map(lambda x: fault(x[0], *x[1]), enumerate(FAULTS.values()))):
                    n.check("the fault %r can be put in" % name, there, 1)
                    n.check("the fault %r is seen" % name, wrong > 0, True)
            print("render: %d scenes at %s times the DS's size, %d jobs of depth, %d of fog, %d of textures, %d of what can be seen, %d orders, %d closings, %d times the GPU stopped, %d faults" % (len(these), " and ".join(map(str, scales)), len(depths), len(fogs), len(images), looks, len(ORDERS), len(CLOSED), len(STOPPED), len(FAULTS)))
    print("cases: %d run, %d failed, %d skipped, %d incomplete" % (n.run, n.failed, n.skipped, n.incomplete))
    return n.failed != 0


if __name__ == "__main__":
    sys.exit(main())
