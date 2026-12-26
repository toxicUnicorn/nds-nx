"""The functions the recompiler finds in a cartridge, against those a decompilation project of the game lists.

    python3 tools/decomp.py GAME.nds replumbed FOLDER [--out DIR]     FOLDER has functions.tsv (gminustwo/replumbed, decomp/config)
    python3 tools/decomp.py GAME.nds dsd FOLDER [--out DIR]           FOLDER is a version's arm9/ (zeldaret/ph, config/usa/arm9)

Needs core/bin/nds-core. The lists are made by people and tools of their own: a second opinion, not the truth, so a
difference is a question and not a fault. They are not in this repository and no check needs them: without FOLDER, or
with no function in it, it says "skipped" and its exit code is 4, never 0. Of them three facts are read, an address, a size, ARM or Thumb, and no
name, no code (DIR gets no more either).

Both lists are brought to one form, a line for a function: the CPU, the segment (`-` and the segment's base for the program's
own, an overlay's number and its base), the address, A or T, the size, who says it. Each line then has one state:

  same          both have a function there, in the same state, and the same bytes are in it
  other state   ARM for one, Thumb for the other
  other size    something is in one and not in the other. A literal that ours loads, a switch's table and padding
                belong to the function for whoever counts them, and are no difference
  theirs only   and where it lies for us: in the middle of a function, in none, or left to the interpreter
  ours only     and where it lies for them: in the middle of a function, or outside all
  unknown       their module has no segment of ours

Then where our branches and calls go, when it is not to a function's start or about the function they are in: into the
middle of another of theirs, to none of theirs, a call to none of ours. Each is told by the difference it belongs to:
that of the place it goes to or of the function it is in. What it goes to in another overlay is counted, not judged: nobody
knows here which overlay is loaded.

baseline/decomp/baseline.json has what was found last in two games: the list's project and its revision, the cartridge's
SHA-1, the SHA-256 of the facts read and the count of each state. The same cartridge and the same facts are held to it:
fewer that are the same, or more of any other state, is a regression (exit code 1). Another revision of the list, or
another cartridge, is said and not judged. --keep writes the counts there (the revision is written by hand).

DIR/ours.tsv, DIR/theirs.tsv, DIR/differences.tsv, DIR/targets.tsv, DIR/report.json: the same input gives the same
bytes. The exit code is 0 when the numbers add up (each line of both lists is in one state, once) and nothing is worse
than the baseline."""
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
import build                                            # noqa: E402
from ndskit.recomp import discover                      # noqa: E402
from ndskit.rom import Rom                              # noqa: E402

BASELINE = os.path.join(ROOT, "baseline", "decomp", "baseline.json")
STATES = ("same", "other state", "other size", "theirs only", "ours only", "unknown")


# ---- their lists: {module: {address: (thumb, size)}}, a module an overlay's number or a name of theirs ------------------
def replumbed(folder):
    out = collections.defaultdict(dict)
    with open(os.path.join(folder, "functions.tsv"), encoding="utf-8") as f:
        for line in f:
            module, address, size, state = line.rstrip("\n").split("\t")
            m = re.fullmatch(r"ov(\d+)", module)
            put(out, int(m[1]) if m else module, int(address, 16), state == "T", int(size))
    return dict(out)


def dsd(folder):
    out = collections.defaultdict(dict)
    for top, _, files in sorted(os.walk(folder)):
        if "symbols.txt" not in files:
            continue
        name = os.path.basename(top) if os.path.abspath(top) != os.path.abspath(folder) else "main"
        m = re.fullmatch(r"ov(\d+)", name)
        with open(os.path.join(top, "symbols.txt"), encoding="utf-8") as f:
            for k in re.finditer(r" kind:function\((arm|thumb),size=0x([0-9a-f]+)[^)]*\) addr:0x([0-9a-f]+)", f.read()):
                put(out, int(m[1]) if m else name, int(k[3], 16), k[1] == "thumb", int(k[2], 16))
    return dict(out)


def put(out, module, address, thumb, size):
    if address in out[module]:
        sys.exit("their list has %s %08X twice" % (module, address))
    out[module][address] = thumb, size


ADAPTERS = {"replumbed": replumbed, "dsd": dsd}


# ---- ours ----------------------------------------------------------------------------------------------------------------
def table(path):
    """{key: [(lo, hi), ...]} of a module's table; built with --read-literals, the ranges are of the code alone."""
    with open(path, encoding="utf-8") as f:
        text = f.read()

    def numbers(what):
        return [int(x, 0) for x in re.findall(r"(?<!\w)(0x[0-9A-F]+|\d+)u?\b", re.search(r"%s\[\] = \{(.*?)\};" % what, text, re.S)[1])]
    keys = [int(x, 16) for x in re.findall(r"\{0x([0-9A-F]+)u, [ft]_", text)]
    first, r = numbers("first"), numbers("ranges")
    return {k: [(r[2 * j], r[2 * j] + r[2 * j + 1]) for j in range(first[n], first[n + 1])] for n, k in enumerate(keys)}


def ours(core, rom, out):
    """({overlay or None: {key: ranges}}, {overlay or None: the keys left to the interpreter}) of the ARM9."""
    subprocess.run([core, "recompile", rom, "--read-literals", "--out", out], check=True, stdout=subprocess.DEVNULL)
    found = {None: {}}
    for name in sorted(os.listdir(out)):
        m = re.fullmatch(r"p_arm9(?:_ov(\d+))?_table\.cpp", name)
        if m:
            found[int(m[1]) if m[1] else None] = table(os.path.join(out, name))
    with open(os.path.join(out, "report.txt"), encoding="utf-8") as f:
        left = collections.defaultdict(set)
        for overlay, x in re.findall(r"^ARM9(?:_OV(\d+))?: ([0-9A-F]{8}) left to the interpreter", f.read(), re.M):
            left[int(overlay) if overlay else None].add(int(x, 16))
    return found, left


class Segment:
    def __init__(self, overlay, base, data):
        self.overlay, self.base, self.data = overlay, base, bytes(data)
        self.name = "%s %08X" % ("-" if overlay is None else overlay, base)

    def holds(self, a):
        return self.base <= a < self.base + len(self.data)


def segments(rom):
    own = [Segment(None, s.base, s.data) for s in discover.segments_from_rom(rom, 9)[0]]
    return own + [Segment(o.id, o.ram, discover.overlay_data(rom, o)) for o in rom.overlays9]


# ---- the comparison --------------------------------------------------------------------------------------------------------
def literals(memory, ranges, thumb, goes=None, entry=None):
    """The bytes the code of these ranges loads from beside itself; goes gets its direct branches and calls:
    (from, a call, to, the function's entry)."""
    out = set()
    for lo, hi in ranges:
        at = lo
        while at < hi:
            i = memory.insn(at, thumb)
            if i is None:
                break
            n = i.literal_size() if callable(i.literal_size) else i.literal_size
            if n and i.target is not None:
                out.update(range(i.target, i.target + n))
            elif goes is not None and i.op in ("b", "bl", "blx") and i.target is not None:
                goes.append((at, i.op != "b", i.target & ~1, entry))
            at += i.size
    return out


def nothing(seg, memory, code, lo, hi, thumb):
    """Whether what is between is no code, and so no difference: zeros or a nop, or the table of a switch in Thumb code,
    whose jump is ours and right before it."""
    b = seg.data[lo - seg.base:hi - seg.base]
    if not b.strip(b"\0") or thumb and b == b"\xC0\x46" or b == b"\0\0\xA0\xE1":
        return True
    jump = memory.insn(lo - 2, True) if thumb and lo - 2 in code else None
    return jump is not None and jump.op == "add" and jump.rd == 15


def spans(bytes_):
    out = []
    for b in sorted(bytes_):
        if out and out[-1][1] == b:
            out[-1][1] = b + 1
        else:
            out.append([b, b + 1])
    return out


def compare(seg, memory, mine, left, their, goes=None):
    """One segment: [(state, why, address, theirs or None, ours or None)], an entry for each function of either."""
    code, lits, owner = {}, {}, {}
    for key, ranges in mine.items():
        a, thumb = key & ~1, bool(key & 1)
        code[a] = {b for lo, hi in ranges for b in range(lo, hi)}
        lits[a] = literals(memory, ranges, thumb, goes, a)
        for b in code[a]:
            owner.setdefault(b, a)
    loaded = set().union(*lits.values()) if lits else set()
    ends = sorted((a, a + size) for a, (_, size) in their.items())
    starts = [a for a, _ in ends]
    state = {k & ~1: bool(k & 1) for k in mine}
    out = []
    for a in sorted(set(their) | set(code)):
        t = their.get(a)
        o = (state[a], len(code[a])) if a in code else None
        if t and o:
            if t[0] != o[0]:
                out.append(("other state", "", a, t, o))
                continue
            extent = set(range(a, a + t[1]))
            more, less = spans(code[a] - extent), spans(extent - code[a] - loaded)
            less = [x for x in less if not nothing(seg, memory, code[a], *x, t[0])]
            why = []
            if more:
                why.append("ours goes on: %s" % " ".join("%X-%X" % tuple(x) for x in more[:4]))
            if less:
                last = max(b for b in code[a] if b in extent)
                inside = [x for x in less if x[0] < last]
                why.append("%s: %s" % ("not ours, in the middle" if inside else "not ours, at the end", " ".join("%X-%X" % tuple(x) for x in less[:4])))
            out.append(("other size" if why else "same", "; ".join(why), a, t, o))
        elif t:
            why = "left to the interpreter" if a | t[0] in left else "in the middle of ours %X" % owner[a] if a in owner else "data ours loads" if a in loaded else "in none of ours"
            out.append(("theirs only", why, a, t, None))
        else:
            k = bisect.bisect_right(starts, a) - 1
            out.append(("ours only", "in the middle of theirs %X" % ends[k][0] if k >= 0 and a < ends[k][1] else "outside theirs", a, None, o))
    return out


class Where:
    """A segment's rows of compare(), asked by address."""

    def __init__(self, seg, rows):
        self.seg = seg
        self.their = sorted((at, at + t[1]) for _, _, at, t, _ in rows if t)
        self.starts = [a for a, _ in self.their]
        self.entries = {r[2] for r in rows if r[4]}
        self.state = {r[2]: r[0] for r in rows}

    def around(self, at):
        """Their function that has this address."""
        k = bisect.bisect_right(self.starts, at) - 1
        return self.their[k][0] if k >= 0 and at < self.their[k][1] else None

    def differs(self, *places):
        return next((self.state[a] for a in places if self.state.get(a, "same") != "same"), None)


def targets(here, own, goes):
    """What our branches and calls (goes) from the segment `here` reach, there or in the program's `own`, that is no
    start in both lists: [(from, a call, to, what, the difference it belongs to or "unexplained")]; and how many go to neither."""
    out, away = [], 0
    for at, call, to, f in goes:
        there = next((w for w in (here, *own) if w.seg.holds(to)), None)
        if there is None:
            away += 1
            continue
        a, b = here.around(at), there.around(to)
        if b == to and (to in there.entries or not call) or a is not None and a == b and there is here:
            continue
        what = "into the middle of theirs" if b not in (None, to) else "to none of theirs" if b is None else "to none of ours"
        out.append((at, call, to, what, there.differs(to, b) or here.differs(a, f) or "unexplained"))
    return out, away


def kind(why):
    return re.sub(r"\b[0-9A-F]+(-[0-9A-F]+)?\b", "", why).replace(":", "").strip()


def worse(report, facts, kept):
    """(what the baseline says of this report, whether anything is worse); facts: the SHA-256 of their list."""
    was = kept.get(report["code"])
    if was is None:
        return "no baseline for %s" % report["code"], False
    if was["rom_sha1"] != report["rom_sha1"] or was["list_sha256"] != facts:
        return "the baseline is of another %s: not compared" % ("cartridge" if was["rom_sha1"] != report["rom_sha1"] else "list (revision %s)" % was["revision"][:10]), False
    now = report["states"]
    bad = ["%s %d, was %d" % (s, now[s], was["states"][s]) for s in STATES if (now[s] < was["states"][s] if s == "same" else now[s] > was["states"][s])]
    if bad:
        return "WORSE than the baseline: " + ", ".join(bad), True
    return "as the baseline" if now == was["states"] else "better than the baseline (--keep writes it)", False


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("rom")
    ap.add_argument("form", choices=sorted(ADAPTERS))
    ap.add_argument("folder", nargs="?", default="")
    ap.add_argument("--out")
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    if not os.path.isdir(a.folder) or not os.path.exists(a.rom):
        print("skipped: %s is not there. Nothing was compared" % (a.folder or "the decompilation's folder" if os.path.exists(a.rom) else a.rom))
        return 4
    try:
        theirs = ADAPTERS[a.form](a.folder)
    except FileNotFoundError:
        theirs = {}
    if not theirs:
        print("skipped: no function is listed in %s in the form %s. Nothing was compared" % (a.folder, a.form))
        return 4
    core = build.core() or sys.exit("the recompiler is not built: bash core/build.sh")
    out = os.path.abspath(a.out or tempfile.mkdtemp(prefix="nds-nx-decomp-"))
    os.makedirs(out, exist_ok=True)
    with open(a.rom, "rb") as f:
        data = f.read()
    rom = Rom(data)
    mine, left = ours(core, a.rom, os.path.join(out, "code"))
    segs = segments(rom)
    own = [s for s in segs if s.overlay is None]
    result, unknown, modules, goes = {}, [], {}, collections.defaultdict(list)
    wanted = collections.defaultdict(dict)
    for module, funcs in theirs.items():
        there = [s for s in segs if s.overlay == module] if isinstance(module, int) else own
        for at, f in funcs.items():
            s = next((s for s in there if s.holds(at)), None)
            if s is None:
                unknown.append((module, at, f))
            else:
                modules.setdefault(module, set()).add(s.name)
                wanted[s.name][at] = f
    for s in segs:
        funcs = {k: r for k, r in mine.get(s.overlay, {}).items() if s.holds(k & ~1)}
        if funcs or wanted[s.name]:
            memory = discover.Memory([discover.Segment(x.base, x.data) for x in (own if s.overlay is None else [s])], 5)
            result[s.name] = compare(s, memory, funcs, left[s.overlay], wanted[s.name], goes[s.name])
    # the lists and the report
    line = lambda name, at, f, who: "9\t%s\t%08X\t%s\t%d\t%s\n" % (name.replace(" ", "\t"), at, "T" if f[0] else "A", f[1], who)     # noqa: E731
    files = {"theirs.tsv": "", "ours.tsv": "", "differences.tsv": "", "targets.tsv": ""}
    totals, why, by = collections.Counter(), collections.Counter(), {}
    for name, rows in result.items():
        by[name] = collections.Counter(r[0] for r in rows)
        totals += by[name]
        for state, reason, at, t, o in rows:
            files["theirs.tsv"] += line(name, at, t, a.form) if t else ""
            files["ours.tsv"] += line(name, at, o, "nds-core") if o else ""
            if state != "same":
                why[state, kind(reason)] += 1
                files["differences.tsv"] += "%s\t%08X\t%s\t%s\t%s\t%s\n" % (name.replace(" ", "\t"), at, state, *("-" if x is None else "%s%d" % ("T" if x[0] else "A", x[1]) for x in (t, o)), reason)
    totals["unknown"] += len(unknown)
    places, reached, away = {s.name: Where(s, result[s.name]) for s in segs if s.name in result}, collections.Counter(), 0
    for name, here in places.items():
        rows, n = targets(here, [places[s.name] for s in own if s.name in places and s.name != name], sorted(set(goes[name])))
        away += n
        for at, call, to, what, belongs in rows:
            reached["a call" if call else "a branch", what, belongs] += 1
            files["targets.tsv"] += "%s\t%08X\t%s\t%08X\t%s\t%s\n" % (name.replace(" ", "\t"), at, "call" if call else "branch", to, what, belongs)
    for name, text in files.items():
        with open(os.path.join(out, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    both = totals["same"] + totals["other state"] + totals["other size"]
    n_theirs, n_ours = sum(map(len, theirs.values())), sum(map(len, mine.values()))
    adds = both + totals["theirs only"] + totals["unknown"] == n_theirs and both + totals["ours only"] == n_ours
    report = {"rom_sha1": hashlib.sha1(data).hexdigest(), "code": rom.code if isinstance(rom.code, str) else bytes(rom.code).decode("ascii", "replace"),
              "theirs": n_theirs, "ours": n_ours, "states": {s: totals[s] for s in STATES}, "why": ["%s; %s: %d" % (*k, n) for k, n in sorted(why.items())],
              "segments": {k: dict(sorted(v.items())) for k, v in by.items()}, "their modules": {str(k): sorted(v) for k, v in sorted(modules.items(), key=str)},
              "targets": ["%s %s; %s: %d" % (*k, n) for k, n in sorted(reached.items())], "targets in another overlay": away,
              "unknown": ["%s %08X" % (m, at) for m, at, _ in unknown], "adds up": adds}
    with open(os.path.join(out, "report.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(report, f, indent=1)
        f.write("\n")
    print("%s: %d functions of theirs, %d of ours: %s" % (report["code"], n_theirs, n_ours, ", ".join("%d %s" % (totals[s], s) for s in STATES)))
    for (state, reason), n in why.most_common():
        print("  %6d %s%s" % (n, state, reason and ": " + reason))
    print("  %6d of our branches and calls go to another overlay" % away)
    for (how, what, belongs), n in reached.most_common():
        print("  %6d %s %s: %s" % (n, how, what, belongs))
    split = [str(m) for m, v in modules.items() if len(v) != 1]
    print("modules of theirs in more than one segment: %s" % (", ".join(split) or "none"))
    print("the numbers %s" % ("add up" if adds else "DO NOT add up"))
    with open(BASELINE, encoding="utf-8") as f:
        kept = json.load(f)
    facts = hashlib.sha256("".join(sorted("%s %08X %s %d\n" % (m, at, "T" if f[0] else "A", f[1])
                                          for m, funcs in theirs.items() for at, f in funcs.items())).encode()).hexdigest()
    said, bad = worse(report, facts, kept)
    print(said)
    if a.keep and adds and report["code"] in kept:
        if kept[report["code"]]["list_sha256"] != facts:
            print("another list: write its revision into %s" % BASELINE)
        kept[report["code"]].update(rom_sha1=report["rom_sha1"], list_sha256=facts, theirs=n_theirs, states=report["states"])
        with open(BASELINE, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(kept, indent=1) + "\n")
        bad = False
    print(out)
    return 0 if adds and not bad else 1


if __name__ == "__main__":
    sys.exit(main())
