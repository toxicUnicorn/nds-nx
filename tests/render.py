"""The Switch's own renderer, on the PC: platform/switch/display_dk.cpp and its shaders, with OpenGL under deko3d's calls.

    python3 tests/render.py [--jobs N] [--build DIR]     --build: only the program, dk_gl, into DIR (tests/dk_gl.cpp says how to run it)

Needs g++, deko3d's and libnx's headers (devkitPro's, where tools/build.py finds them) and an OpenGL 4.5 with EGL that wants
no window (Mesa's llvmpipe); without them it is "incomplete". No game is needed.

  scenes   tests/scenes.py's 3D jobs (order, translucent polygons, shadows, the depth tests in Z and in W) at 1 and 3 times
           the DS's size: the colours melonDS draws of them, worked out by hand there
  depth    made-up jobs whose depth is W: triangles that cut through each other from W 100h to 7FFFFFh, against each pixel's
           nearest worked out here; and the clear depth, near and far
  fog      in W: the clear plane, a clear image and a flat polygon a step past the fog's start
  faults   a shader or a depth put wrong must be seen

Not checked: what uam makes of the shaders, the GPU's own rounding, its time (tests/gpu_loads.py, on the console)."""
import argparse
import concurrent.futures
import os
import random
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
    d = cc.get("dir")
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


def drawn(exe, jobs, out, shaders=SHADERS):
    """[(job file, scale)] -> [the picture's bytes, RGBA8], or None: no OpenGL here."""
    names = [os.path.join(out, "%d.rgba" % k) for k in range(len(jobs))]
    p = subprocess.run([exe, shaders, *(str(x) for (j, s), n in zip(jobs, names) for x in (j, s, n))], capture_output=True, text=True, timeout=300)
    if p.returncode == 77:
        return None
    if p.returncode:
        raise RuntimeError("dk_gl: exit code %d: %s" % (p.returncode, (p.stdout + p.stderr)[-600:]))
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
def job_file(path, tris, clear_depth=0x7FFF, wbuffer=True, disp=0, clear=31 << 16, fog=(0, 0, bytes(32)), tex=bytes(0x80000)):
    """tris: [((ix, iy, w) * 3, 15-bit colour)], opaque, no texture. Each corner's z is its w (a Z frame does not come here)."""
    verts, polys = [], []
    for k, (corners, colour) in enumerate(tris):
        for x, y, w in corners:
            c = [(colour >> 5 * i & 31) + .25 for i in range(3)]        # (well inside a step of the shader's 6 bits)
            verts.append(scenes.VERTEX.pack(round((x / 128 - 1) * w), round((1 - y / 96) * w), 0, w, x, y, *c, 0.0, 0.0))
        polys.append(scenes.POLY.pack(3 * k, 3, 0x001F80C0 | (k % 63 + 1) << 24, 0, 0, 0, 1))
    head = scenes.HEAD.pack(b"NDS3D2\0\0", len(verts), len(polys), disp, wbuffer, clear, clear_depth, 0, 0, *[0] * 8, *fog, *[0] * 32)
    with open(path, "wb") as f:
        f.write(head + b"".join(verts) + b"".join(polys) + tex + bytes(0x18000))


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


FAULTS = {
    "the vertices' depth 1 - 1 / w": ("render_vsh.glsl", "a_pos.z * w, w)", "(1.0 - a_pos.z) * w, w)"),
    "the w depth in half the range": ("render_vsh.glsl", "a_pos.z * w, w)", "(a_pos.z * 0.0009765625 + 0.5) * w, w)"),
    "w brought back by the division alone": ("fog_fsh.glsl", "? w_back(d)", "? uint(1.0 / d + 0.25)"),
    "a polygon's w taken for a clear depth near it": ("fog_fsh.glsl", "floatBitsToInt(d)) <= 1", "floatBitsToInt(d)) <= 8"),
    "the equal test's depth w itself": ("render_fsh.glsl", "gl_FragDepth = 1.0 / max(v_wraw, 1.0);", "gl_FragDepth = v_wraw / 16777215.0;")}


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
    with tempfile.TemporaryDirectory(prefix="nds-nx-render-") as out:
        exe, why = made(out)
        depths = depth_jobs(out) if exe else []
        fogs = fog_jobs(out) if exe else []
        if exe and drawn(exe, [(depths[0][1], 1)], out) is None:
            exe, why = None, "no OpenGL 4.5 without a window"
        if not exe:
            n.missing(1, "the renderer: " + why)
        else:
            with concurrent.futures.ProcessPoolExecutor(a.jobs) as ex:
                sure = list(ex.map(nearest, [d[2] for d in depths], [d[3] for d in depths]))
            these = scene_jobs(out, a.jobs)
            scales = (1, 3)

            def all_of(name, shaders):
                d = os.path.join(out, name)
                os.makedirs(d)
                px = drawn(exe, [(j, s) for _, j in these for s in scales] + [(d[1], 1) for d in depths] + [(f[1], 1) for f in fogs], d, shaders)
                a, b = len(these) * len(scales), len(these) * len(scales) + len(depths)
                return px[:a], px[a:b], px[b:]
            px, dx, fx = all_of("as-it-is", SHADERS)
            for (name, _, want), p in zip(fogs, fx):
                n.check("fog in W, %s" % name, {(v * 63 + 127) // 255 for at in (0, 96 * 256 + 128, 256 * 192 - 1) for v in p[4 * at:4 * at + 3]}, {want})
            scenes_right(n, these, px, scales)
            for (name, *_), (bad, of) in zip(depths, depth_wrong(depths, dx, sure)):
                n.check("%s: enough pixels looked at" % name, of > 5000, True)
                n.check("%s: pixels that show another triangle than the nearest" % name, bad, 0)
            for k, (name, (f, was, now)) in enumerate(FAULTS.items()):
                d = os.path.join(out, "shaders%d" % k)
                shutil.copytree(SHADERS, d)
                with open(os.path.join(d, f), encoding="utf-8") as g:
                    text = g.read()
                n.check("the fault %r can be put in" % name, text.count(was), 1)
                with open(os.path.join(d, f), "w", encoding="utf-8") as g:
                    g.write(text.replace(was, now))
                px, dx, fx = all_of("fault%d" % k, d)
                n.check("the fault %r is seen" % name, scenes_right(n, these, px, scales, False) + sum(b for b, _ in depth_wrong(depths, dx, sure)) +
                        sum((p[1] * 63 + 127) // 255 != want for (_, _, want), p in zip(fogs, fx)) > 0, True)
            print("render: %d scenes at %s times the DS's size, %d jobs of depth, %d of fog, %d faults" % (len(these), " and ".join(map(str, scales)), len(depths), len(fogs), len(FAULTS)))
    print("cases: %d run, %d failed, %d skipped, %d incomplete" % (n.run, n.failed, n.skipped, n.incomplete))
    return n.failed != 0


if __name__ == "__main__":
    sys.exit(main())
