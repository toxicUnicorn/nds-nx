"""Who gave the geometry engine its commands (NDS_GX_TRACE, tools/gxwork.py), on a cartridge whose every command is known:
by the ports and by GXFIFO, from ARM and Thumb, from three overlays that take turns at one address within a frame, and by
DMA, of a list the program wrote and of one that came with the cartridge.

    python3 tests/gx_trace.py [--jobs N]        Needs g++, CMake, Ninja and core/bin/nds-core (Linux or WSL)

Then what must stop it or be told: another cartridge, another list, a trace with a word missing, a function not listed."""
import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import struct
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "tests"), os.path.join(ROOT, "tools"), ROOT]
import build                                            # noqa: E402
import decomp                                           # noqa: E402
import gxwork                                           # noqa: E402
import runenv                                           # noqa: E402
from romkit import BASE7, BASE9, GE, LT, NE, Prog, call, idle7       # noqa: E402

OV, LIST, FIFO = 0x02100000, 0x02200000, 0x04000400
FROM, TO = 8, 10                                        # the frames traced
COLOUR = 0x20                                           # a command of one word: two with its own


def send(a, n):
    """n COLOR commands to GXFIFO, a store each word, ARM."""
    a.li(0, FIFO)
    for k in range(n):
        a.li(1, COLOUR)
        a.str_(1, 0)
        a.li(1, k)
        a.str_(1, 0)


def overlays():
    """(state, code) of each: 2 commands from ARM, 3 from Thumb, 4 from ARM."""
    out = []
    for n, thumb in ((2, False), (3, True), (4, False)):
        a = Prog(OV)
        if thumb:                                       # r0: GXFIFO, given by the caller
            for k in range(n):
                a.t_movi(1, COLOUR)
                a.t_memi("str", 1, 0, 0)
                a.t_movi(1, k)
                a.t_memi("str", 1, 0, 0)
            a.t_bx(14)
        else:
            send(a, n)
            a.bx(14)
            a.pool()
        code = a.assemble()
        out.append((thumb, code + bytes(-len(code) % 4)))
    return out


def program():
    """(its code, {function: (address, size, Thumb)})"""
    a, at, ovs = Prog(BASE9), {}, overlays()

    def function(name, emit):
        at[name] = a.pc
        a.label(name)
        emit()
        a.bx(14)
        a.pool()
        at[name] = at[name], a.pc - at[name], False
    a.put(0x04000304, 0x820F, half=True)
    a.put(0x04000000, 0x00010108)
    a.put(0x04000580, 0xBFFF0000)
    a.put(0x04000354, 0x7FFF, half=True)                # the clear depth: the farthest
    a.label("loop")
    for to, cond in (("out", GE), ("in", LT)):
        a.label(to)
        a.li(0, 0x04000006)
        a.word(0xE1D010B0)
        a.dp("cmp", rn=1, imm=192)
        a.b(to, cond=cond)
    call(a, "ports")
    for k, (thumb, code) in enumerate(ovs):             # each overlay copied there and called, one after another
        a.li(0, OV)
        a.li(1, "ov%d" % k)
        a.li(2, len(code) // 4)
        call(a, "copy")
        a.li(0, FIFO)
        a.li(3, OV | thumb)
        a.dp("mov", 14, rm=15)
        a.bx(3)
    call(a, "write")
    call(a, "start")
    a.put(0x04000540, 0)                                # SWAP_BUFFERS: from here
    a.b("loop")
    a.pool()

    def ports():                                        # a triangle: 6 commands, 9 words; a colour between a vertex's two
        for port, v in ((0x4A4, 0x001F00C0), (0x500, 0), (0x48C, 0), (0x48C, 0), (0x48C, 0x1000), (0x480, 0x7FFF), (0x48C, 0), (0x48C, 0x10000000), (0x48C, 0)):
            a.put(0x04000000 + port, v)

    def copy():
        a.label("copy1")
        a.mem(True, 3, 1, 4, pre=False)
        a.mem(False, 3, 0, 4, pre=False)
        a.dp("sub", 2, 2, imm=1, s=True)
        a.b("copy1", cond=NE)

    def write():                                        # a list of 5 commands
        a.li(0, LIST)
        for k in range(5):
            a.li(1, COLOUR)
            a.mem(False, 1, 0, 4, pre=False)
            a.li(1, k)
            a.mem(False, 1, 0, 4, pre=False)

    def start():                                        # that list by DMA 3, then the cartridge's own, 6 commands, by DMA 2
        for ch, src, n in ((3, LIST, 10), (2, "given", 12)):
            base = 0x040000B0 + 12 * ch
            a.put(base, src)
            a.put(base + 4, FIFO)
            a.put(base + 8, 0x84400000 | n)
    for name, emit in (("ports", ports), ("copy", copy), ("write", write), ("start", start)):
        function(name, emit)
    a.label("given")
    for k in range(6):
        a.word(COLOUR)
        a.word(k)
    for k, (_, code) in enumerate(ovs):
        a.label("ov%d" % k)
        for (w,) in struct.iter_unpack("<I", code):
            a.word(w)
    return a.assemble(), at


def cartridge():
    c9, at = program()
    c7, ovs = idle7().assemble(), [c for _, c in overlays()]
    h = bytearray(0x200)
    h[:16] = b"GXTRACE\0\0\0\0\0NGXT"
    out = bytearray(h)

    def put(data):
        out.extend(bytes(-len(out) % 0x200))
        out.extend(data)
        return len(out) - len(data)
    o9, o7 = put(c9), put(c7)
    files = [put(c) for c in ovs]
    fat = put(b"".join(struct.pack("<2I", f, f + len(c)) for f, c in zip(files, ovs)))
    ovt = put(b"".join(struct.pack("<8I", k, OV, len(c), 0, 0, 0, k, 0) for k, c in enumerate(ovs)))
    out[0x20:0x40] = struct.pack("<8I", o9, BASE9, BASE9, len(c9), o7, BASE7, BASE7, len(c7))
    out[0x48:0x58] = struct.pack("<4I", fat, 8 * len(ovs), ovt, 32 * len(ovs))
    out.extend(bytes(-len(out) % 0x200))
    out[0x80:0x84] = struct.pack("<I", len(out))
    return bytes(out), at


def listed(folder, at, leave=()):
    """The functions as a decompilation project would list them."""
    os.makedirs(folder, exist_ok=True)
    rows = [("main", a, n, t) for name, (a, n, t) in at.items() if name not in leave]
    rows += [("ov%d" % k, OV, len(c), t) for k, (t, c) in enumerate(overlays())]
    with open(os.path.join(folder, "functions.tsv"), "w") as f:
        f.write("".join("%s\t%08X\t%d\t%s\n" % (m, a, n, "T" if t else "A") for m, a, n, t in rows))
    return folder


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 4))
    jobs = ap.parse_args().jobs
    ran, bad = 0, 0

    def check(what, got, want):
        nonlocal ran, bad
        ran += 1
        if got != want:
            bad += 1
            print("FAILED: %s: %s, not %s" % (what, got, want))
    core = build.core() or sys.exit("the recompiler is not built: bash core/build.sh")
    was = decomp.BASELINE
    with tempfile.TemporaryDirectory(prefix="nds-nx-gxtrace-") as d:
        data, at = cartridge()
        rom, code, made = (os.path.join(d, x) for x in ("game.nds", "code", "build"))
        with open(rom, "wb") as f:
            f.write(data)
        subprocess.run([core, "recompile", rom, "--out", code, "--jobs", "1"], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["cmake", "-G", "Ninja", "-S", os.path.join(ROOT, "platform", "headless"), "-B", made, "-DRECOMP_DIR=" + code, "-DGXTRACE=1",
                        "-DCMAKE_BUILD_TYPE=None"], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["ninja", "-C", made, "-j", str(jobs)], check=True, stdout=subprocess.DEVNULL)

        def go(name, **env):
            out = os.path.join(d, name)
            os.mkdir(out)
            env = {"NDS_INTERP": 1, "NDS_GX_TRACE": "%d-%d" % (FROM, TO), **env}
            p = subprocess.run([os.path.join(made, "headless"), rom, str(TO + 1)], capture_output=True, text=True, timeout=60,
                               env=runenv.clean(NDS_OUT=out, NDS_SHOTS=TO, NDS_DUMP_3D=1, NDS_2D_THREADS=0, **env))
            t = os.path.join(out, "gx.trace")
            with open(t) if os.path.exists(t) else io.StringIO() as f:
                return p.returncode, f.read(), out
        rc, text, out = go("one")
        check("it runs", rc, 0)
        check("twice the same trace", go("two")[1] == text and bool(text), True)
        check("recompiled code does not say where it is: refused", go("three", NDS_INTERP=0)[0] != 0, True)

        cmds, made_, owners, codes, frames, wrong = gxwork.read_trace(os.path.join(out, "gx.trace"))
        check("frames, and the words add up", (frames, wrong), (TO - FROM + 1, []))
        folder = listed(os.path.join(d, "list"), at)
        theirs = decomp.replumbed(folder)
        functions = gxwork.Functions(decomp.segments(decomp.Rom(data)), theirs)

        def name(f):
            a, n, t = at[f]
            return "- %08X %s %d" % (a, "T" if t else "A", n)
        ov = ["ov%d %08X %s %d" % (k, OV, "T" if t else "A", len(c)) for k, (t, c) in enumerate(overlays())]
        exe = gxwork.counter()
        job = gxwork.count(exe, 1, [os.path.join(out, "%d.3d" % TO)])[0]
        of, how = gxwork.group("it", cmds, made_, owners, codes, functions, job)
        # a frame: commands, words, vertices, polygons, kept
        want = {name("ports"): [6, 9, 3, 1, 1], ov[0]: [2, 4, 0, 0, 0], ov[1]: [3, 6, 0, 0, 0], ov[2]: [4, 8, 0, 0, 0], name("write"): [5, 10, 0, 0, 0],
                "unknown (a DMA begun by %s)" % name("start"): [6, 12, 0, 0, 0], "outside the list": [1, 1, 0, 0, 0]}
        check("each function's commands, words, vertices, polygons", {k: [x / frames for x in v[:5]] for k, v in of.items()}, want)
        check("by what way", {k: v / frames for k, v in how.items() if "more than one" not in k},
              {"the CPU, the ports": 10, "the CPU, GXFIFO": 18, "DMA": 22, "words of a DMA, author not known": 12})
        check("each port gathers its own words", sorted({(c.cmd, c.words) for c in cmds.values() if c.how == "port"}), [(0x20, 1), (0x23, 2), (0x29, 1), (0x40, 1), (0x50, 1)])
        check("DMA: the channel and where its words were", sorted({(c.ch, c.src) for c in cmds.values() if c.how == "dma" and c.src >> 20 == LIST >> 20}),
              [(3, LIST + 8 * k + 4) for k in range(5)])
        check("the picture's triangle is the ports'", (len(job.polys), of[name("ports")][5], of[name("ports")][6] > 1000), (1, 1, True))

        # the whole tool, and what stops it
        kept = {"NGXT": {"rom_sha1": hashlib.sha1(data).hexdigest(), "list_sha256": gxwork.facts(theirs), "revision": "made up"}}
        decomp.BASELINE = os.path.join(d, "baseline.json")
        with open(decomp.BASELINE, "w") as f:
            json.dump(kept, f)

        def tool(rom=rom, folder=folder, d=out):
            with contextlib.redirect_stdout(io.StringIO()) as said:
                rc = gxwork.main(["trace", rom, "it=" + d, "--list", "replumbed", folder])
            return rc, said.getvalue()
        rc, said = tool()
        check("the tool's own table", (rc, "unknown 24.0% of the words, outside the list 2.0%" in said, ov[1] in said), (0, True, True))
        other = os.path.join(d, "other.nds")
        with open(other, "wb") as f:
            f.write(data[:-1] + b"\1")
        rc, said = tool(rom=other)
        check("another cartridge stops it, with no table", (rc, said.startswith("stopped: the cartridge"), said.count("\n")), (2, True, 1))
        short = listed(os.path.join(d, "short"), at, leave=("write",))
        rc, said = tool(folder=short)
        check("another list stops it, with no table", (rc, said.startswith("stopped: the list"), said.count("\n")), (2, True, 1))
        left = gxwork.group("it", cmds, made_, owners, codes, gxwork.Functions(decomp.segments(decomp.Rom(data)), decomp.replumbed(short)), job)[0]
        check("a function that is not listed: its words outside the list", left["outside the list"][1] / frames, 11)
        # the overlays' bytes lost: not guessed
        blind = gxwork.group("it", cmds, made_, owners, {}, functions, job)[0]
        check("with no bytes, nothing is said to be anyone's", {k.split(" (")[0] for k in blind}, {"unknown"})
        cut = os.path.join(d, "cut")
        os.mkdir(cut)
        with open(os.path.join(cut, "gx.trace"), "w") as f:
            f.write(re.sub(r"^c 7 .*\n", "", text, flags=re.M))
        check("a command missing: told", (tool(d=cut)[0], len(gxwork.read_trace(os.path.join(cut, "gx.trace"))[5])), (1, 1))
        decomp.BASELINE = was
    print("cases: %d run, %d failed" % (ran, bad))
    print("gx_trace: %s" % ("FAILED" if bad else "every command where it belongs"))
    return bad != 0


if __name__ == "__main__":
    sys.exit(main())
