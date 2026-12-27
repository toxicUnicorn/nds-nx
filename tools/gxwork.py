"""What a game's 3D picture is made of, for a scene that is slow on the Switch: its work counted on the PC, and which of
the game's functions asked for it. Nothing is timed here: what the GPU needs for it only the console says ("Measure the GPU").

    python3 tools/gxwork.py jobs LABEL=FILE.3d ... [--scale 1,5]
    python3 tools/gxwork.py trace GAME.nds LABEL=DIR ... [--list replumbed|dsd FOLDER] [--scale 5] [--top 12]

jobs: each picture (headless with NDS_SHOTS and NDS_DUMP_3D writes N.3d) drawn as the Switch's renderer draws it
(tools/gxwork.cpp), its fragments counted: in layers, how many times the whole picture. "Shaded" are those the shader runs for,
"near" those it would run for if it did not write the depth itself (it does when the depth is w), "drawn" those that
change the picture, "visible" those nothing opaque covers later. By kind of polygon and by texture format; the texture and
palette reads are worked out from the shader's code (at most so many a fragment), not measured.

trace: DIR has gx.trace (headless built with GXTRACE, NDS_INTERP=1 NDS_GX_TRACE=FROM-TO NDS_SHOTS=TO NDS_DUMP_3D=1) and
TO.3d. Each command goes to the function its instruction is in, by the list of a decompilation project (tools/decomp.py,
DECISIONS.md D09: an address, a size, ARM or Thumb, the overlay's number; no name, no code). The cartridge's SHA-1 and the
list are held to baseline/decomp/baseline.json: another revision stops it. An instruction is an overlay's when the 64 bytes
round it in memory were that overlay's; where two fit, or none, it is "unknown", and counted. Of a DMA, the function that
wrote the words is told when they were seen written there; else the author is "unknown" and the one that started the DMA is given.
The trace and the lists stay on this machine: they are of a game.

Needs g++ (Linux or WSL). Exit code 1: a trace whose words do not add up; 2: another cartridge or list."""
import argparse
import bisect
import collections
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools")]
import decomp                                           # noqa: E402

KINDS = ["opaque", "translucent", "translucent, writes depth", "lines", "shadow mask", "shadow", "shadow, writes depth"]
FORMATS = ["none", "A3I5", "4 colours", "16 colours", "256 colours", "4x4", "A5I3", "direct"]
READS = [(0, 0), (1, 1), (1, 1), (1, 1), (1, 1), (2, 3), (1, 1), (1, 0)]      # render_fsh.glsl's texel(): texture, palette words
P = collections.namedtuple("P", "run kind attr tex pal covered shaded drawn visible near")
Job = collections.namedtuple("Job", "pixels runs disp wbuffer polys")


def counter():
    exe = os.path.join(tempfile.mkdtemp(prefix="nds-nx-gxwork-"), "gxwork")
    subprocess.run(["g++", "-O2", "-std=c++20", os.path.join(ROOT, "tools", "gxwork.cpp"), "-o", exe], check=True)
    return exe


def count(exe, scale, files):
    """[Job] of the files, as tools/gxwork.cpp counts them."""
    out, polys = [], []
    for line in subprocess.run([exe, str(scale), *files], check=True, capture_output=True, text=True).stdout.splitlines():
        f = line.split("\t")
        if f[0] == "poly":
            polys.append(P(int(f[3]), int(f[4]), *(int(x, 16) for x in f[5:8]), *map(int, f[8:13])))
        else:
            out.append(Job(int(f[2]), int(f[3]), int(f[4], 16), f[5] == "1", polys))
            polys = []
    return out


def fmt(p, disp):
    return p.tex >> 26 & 7 if disp & 1 else 0


def table(rows, head):
    wide = [max(len(r[k]) for r in [head] + rows) for k in range(len(head))]
    for r in [head] + rows:
        print("  " + "  ".join(x.ljust(w) if not k else x.rjust(w) for k, (x, w) in enumerate(zip(r, wide))).rstrip())


def jobs(named, scales):
    exe = counter()
    for scale in scales:
        got = count(exe, scale, [f for _, f in named])
        print("== %dx, in layers (1 = the whole picture once)" % scale)
        rows = []
        for (name, _), j in zip(named, got):
            total = [sum(getattr(p, k) for p in j.polys) / j.pixels for k in ("covered", "shaded", "near", "drawn", "visible")]
            reads = [sum(p.shaded * READS[fmt(p, j.disp)][k] for p in j.polys) / 1e6 for k in (0, 1)]
            rows.append([name, str(len(j.polys)), str(j.runs), "w" if j.wbuffer else "z", ("fog " if j.disp & 0x80 else "") + ("edges" if j.disp & 0x20 else "") or "-"]
                        + ["%.3f" % x for x in total] + ["%.2f" % x for x in reads])
        table(rows, ["", "polygons", "draws", "depth", "after it", "covered", "shaded", "near", "drawn", "visible", "texture reads, M", "palette, M"])
        for what, of in (("kind", lambda p, j: KINDS[p.kind]), ("texture", lambda p, j: FORMATS[fmt(p, j.disp)])):
            by = [collections.defaultdict(lambda: [0, 0, 0]) for _ in got]
            for j, b in zip(got, by):
                for p in j.polys:
                    b[of(p, j)][0] += 1
                    b[of(p, j)][1] += p.shaded / j.pixels
                    b[of(p, j)][2] += p.near / j.pixels
            names = sorted({k for b in by for k in b}, key=lambda k: -max(b[k][1] for b in by))
            table([[k] + [x for b in by for x in (str(b[k][0]), "%.3f" % b[k][1], "%.3f" % b[k][2])] for k in names],
                  ["by " + what] + [x for n, _ in named for x in (n + ": polygons", "shaded", "near")])
    return 0


# ---- the trace -------------------------------------------------------------------------------------------------
Command = collections.namedtuple("Command", "frame how ch pc cmd words mixed src author")


def read_trace(path):
    """(commands by number, {number: (vertices, polygons, kept)}, the last picture's owners, {a code's number: its bytes}, frames, what is
    wrong); pc and author are (address, the code's number)"""
    cmds, made, owners, code, frames, wrong, frame, words = {}, {}, [], {}, 0, [], None, 0
    ended = True

    def place(x):
        pc, n = x.split("@")
        return int(pc, 16), int(n)
    with open(path) as f:
        for line in f:
            w = line.split()
            if w[0] == "c":
                dma = w[2] == "dma"
                k = 1 if dma else 0
                cmds[int(w[1])] = Command(frame, w[2], int(w[3]) if dma else None, place(w[3 + k]), int(w[4 + k], 16), int(w[5 + k]), w[6 + k] == "1",
                                          int(w[8], 16) if dma else 0, place(w[9]) if dma else (0, 0))
                words += int(w[5 + k])
            elif w[0] == "x":
                made[int(w[1])] = tuple(map(int, w[2:5]))
            elif w[0] == "j":
                owners = [int(x) for x in w[1:]]
            elif w[0] == "k":
                code[int(w[1])] = bytes.fromhex(w[2])
            elif w[0] == "frame":
                if not ended:
                    wrong.append("frame %d does not end" % frame)
                frame, frames, ended = int(w[1]), frames + 1, False
            elif w[0] == "end":
                ended = True
                left = int(w[2])
                if words + left != int(w[1]):
                    wrong.append("frame %d: %d words in the trace, %d in the geometry engine" % (frame, words + left, int(w[1])))
                words = -left                           # (they are counted with the command they end up in)
    if not ended:
        wrong.append("frame %s does not end" % frame)
    return cmds, made, owners, code, frames, wrong


class Functions:
    """Which function an instruction is in: by a list's addresses and sizes, and the bytes that were there."""

    def __init__(self, segments, theirs):
        self.segments, self.of = segments, {}
        for s in segments:
            mine = theirs.get(s.overlay, {}) if s.overlay is not None else {a: f for m, fs in theirs.items() if not isinstance(m, int) for a, f in fs.items()}
            self.of[s.name] = sorted((a, a + size, thumb) for a, (thumb, size) in mine.items() if s.holds(a))

    def find(self, pc, code):
        """(name, "function"), or ("unknown" or "outside the list", None)"""
        a, thumb = pc & ~1, bool(pc & 1)
        base = a & ~63
        fits = []
        for s in self.segments:
            if not s.holds(a) or code is None:
                continue
            lo, hi = max(base, s.base), min(base + 64, s.base + len(s.data))
            if s.data[lo - s.base:hi - s.base] == code[lo - base:hi - base]:
                fits.append(s)
        if len(fits) != 1:
            return "unknown"
        s = fits[0]
        k = bisect.bisect_right(self.of[s.name], (a, 1 << 40, True)) - 1
        if k < 0 or a >= self.of[s.name][k][1]:
            return "outside the list"
        lo, hi, t = self.of[s.name][k]
        return "%s %08X %s %d" % ("-" if s.overlay is None else "ov%d" % s.overlay, lo, "T" if t else "A", hi - lo) if t == thumb else "unknown"


def facts(theirs):
    return hashlib.sha256("".join(sorted("%s %08X %s %d\n" % (m, at, "T" if f[0] else "A", f[1])
                                         for m, funcs in theirs.items() for at, f in funcs.items())).encode()).hexdigest()


def held(data, theirs, kept):
    """What is not as the baseline has it, or None."""
    code = data[0x0C:0x10].decode("latin-1")
    was = kept.get(code)
    if was is None:
        return "no baseline for %s" % code
    if hashlib.sha1(data).hexdigest() != was["rom_sha1"]:
        return "the cartridge is not the baseline's (another revision or dump of %s)" % code
    if facts(theirs) != was["list_sha256"]:
        return "the list is not the baseline's (revision %s)" % was["revision"][:10]
    return None


def group(name, cmds, made, owners, code, functions, job):
    """{function: [commands, words, vertices, polygons, kept, draws, shaded, near]}; and how each was given."""
    of, how, cache = collections.defaultdict(lambda: [0] * 8), collections.Counter(), {}

    def at(pc):
        if pc not in cache:
            cache[pc] = functions.find(pc[0], code.get(pc[1])) if functions else "%08X" % pc[0]
        return cache[pc]

    def owner(c):
        if c.how != "dma":
            return at(c.pc)
        return at(c.author) if c.author[0] else "unknown (a DMA begun by %s)" % at(c.pc)
    whose = {i: owner(c) for i, c in cmds.items()}
    for i, c in cmds.items():
        g = of[whose[i]]
        g[0] += 1
        g[1] += c.words
        for k, n in enumerate(made.get(i, (0, 0, 0))):
            g[2 + k] += n
        how["DMA" if c.how == "dma" else "the CPU, GXFIFO" if c.how == "fifo" else "the CPU, the ports"] += c.words
        how["words of more than one instruction"] += c.words if c.mixed else 0
        how["words of a DMA, author not known"] += c.words if c.how == "dma" and not c.author[0] else 0
    draws = collections.defaultdict(set)
    if job:
        if len(owners) != len(job.polys):
            sys.exit("%s: the picture has %d polygons, the trace %d: not of one frame" % (name, len(job.polys), len(owners)))
        for i, p in zip(owners, job.polys):
            w = whose.get(i, "before the trace")
            draws[w].add(p.run)
            of[w][6] += p.shaded
            of[w][7] += p.near
    for w, r in draws.items():
        of[w][5] = len(r)
    return of, how


def trace(rom, named, form, folder, scale, top):
    with open(rom, "rb") as f:
        data = f.read()
    functions = None
    if form:
        theirs = decomp.ADAPTERS[form](folder)
        with open(decomp.BASELINE, encoding="utf-8") as f:
            why = held(data, theirs, json.load(f))
        if why:
            print("stopped: %s" % why)
            return 2
        functions = Functions(decomp.segments(decomp.Rom(data)), theirs)
    exe, all_of, bad = counter(), [], False
    for name, d in named:
        cmds, made, owners, code, frames, wrong = read_trace(os.path.join(d, "gx.trace"))
        for w in wrong:
            print("%s: %s" % (name, w))
        bad = bad or bool(wrong) or not cmds
        last = max((c.frame for c in cmds.values()), default=0)
        pic = os.path.join(d, "%d.3d" % last)
        job = count(exe, scale, [pic])[0] if os.path.exists(pic) else None
        of, how = group(name, cmds, made, owners, code, functions, job)
        all_of.append((name, of, frames, job))
        words = sum(c.words for c in cmds.values())
        print("== %s: %d frames, a frame: %.0f commands, %.0f words (%s)" % (name, frames, len(cmds) / frames, words / frames,
              ", ".join("%s %.1f%%" % (k, 100 * v / max(1, words)) for k, v in sorted(how.items()))))
        lost = sum(g[1] for w, g in of.items() if w.startswith("unknown"))
        out = sum(g[1] for w, g in of.items() if w == "outside the list")
        print("   unknown %.1f%% of the words, outside the list %.1f%%" % (100 * lost / max(1, words), 100 * out / max(1, words)))
        assert sum(g[1] for g in of.values()) == words
    names = sorted({w for _, of, _, _ in all_of for w in of}, key=lambda w: -max(of[w][6] / job.pixels if job else of[w][1] / fr for _, of, fr, job in all_of if w in of))
    print("== by function, a frame; the picture's part at %dx, in layers" % scale)
    rows = []
    for w in names[:top]:
        r = [w]
        for _, of, fr, job in all_of:
            g = of.get(w, [0] * 8)
            r += ["%.0f" % (g[0] / fr), "%.0f" % (g[1] / fr), "%.0f" % (g[2] / fr), "%.0f" % (g[4] / fr), str(g[5]), "%.3f" % (g[6] / job.pixels) if job else "-"]
        rows.append(r)
    table(rows, ["overlay, function, state, size"] + [x for n, _, _, _ in all_of for x in (n + ": commands", "words", "vertices", "kept", "draws", "shaded")])
    if len(names) > top:
        print("  (and %d more)" % (len(names) - top))
    return 1 if bad else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="what", required=True)
    j = sub.add_parser("jobs")
    j.add_argument("named", nargs="+")
    j.add_argument("--scale", default="1,5")
    t = sub.add_parser("trace")
    t.add_argument("rom")
    t.add_argument("named", nargs="+")
    t.add_argument("--list", nargs=2, metavar=("FORM", "FOLDER"))
    t.add_argument("--scale", type=int, default=5)
    t.add_argument("--top", type=int, default=12)
    a = ap.parse_args(argv)
    named = [x.split("=", 1) for x in a.named]
    if any(len(x) != 2 for x in named):
        ap.error("each scene is LABEL=PATH")
    if a.what == "jobs":
        if not re.fullmatch(r"[1-6](,[1-6])*", a.scale):
            ap.error("--scale: 1 to 6, commas between")
        return jobs(named, [int(x) for x in a.scale.split(",")])
    if a.list and a.list[0] not in decomp.ADAPTERS:
        ap.error("--list: replumbed or dsd")
    return trace(a.rom, named, *(a.list or (None, None)), a.scale, a.top)


if __name__ == "__main__":
    sys.exit(main())
