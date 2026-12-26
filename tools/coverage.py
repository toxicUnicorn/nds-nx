"""What the games tried so far have used, against all there is: python tools/coverage.py [WORK ...] [--all]

WORK is validate.py's folder (~/.cache/nds-nx/validate); the folders of tests/fuzz.py and tests/roms.py count
too, when given. Each game there left the core's count of instruction
forms and IR steps (WORK/*/coverage.txt) and its recompiled run the I/O registers, DMA modes and interrupts it
touched (WORK/*/recompiled/coverage.txt). Against every form the decoder knows (nds-core forms) and every register
ndskit.hw names, this says what no game has met yet: what a synthetic test (tests/roms.py, tests/fuzz.py) is
still needed for. --all lists all of it; otherwise the first of each kind."""
import collections
import glob
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools")]
import build                                            # noqa: E402
from ndskit import hw                                   # noqa: E402


def counts(paths):
    out = collections.Counter()
    for p in paths:
        with open(p, encoding="utf-8") as f:
            for line in f:
                n, _, what = line.rstrip("\n").partition(" ")
                out[what] += int(n)
    return out


def main():
    args = [x for x in sys.argv[1:] if not x.startswith("--")]
    every = "--all" in sys.argv
    works = args or [os.path.expanduser("~/.cache/nds-nx/validate")]
    games = sorted(p for w in works for p in glob.glob(os.path.join(w, "*", "coverage.txt")))
    for w in works:                                     # (each of them: one left out would look like things never met)
        if not glob.glob(os.path.join(w, "*", "coverage.txt")):
            sys.exit("%s: nothing measured there (python tools/validate.py ...)" % w)
    code = counts(games)
    machine = counts([p for w in works for p in glob.glob(os.path.join(w, "*", "recompiled", "coverage.txt"))])
    core = build.core() or sys.exit("the recompiler is not built: bash core/build.sh")
    forms = subprocess.run([core, "forms"], capture_output=True, text=True, check=True).stdout.split("\n")
    forms = [f for f in forms if f]
    seen = {k[5:] for k in code if k.startswith("form ")}
    unseen = [f for f in forms if f not in seen]
    show = (lambda xs: xs) if every else (lambda xs: xs[:12])

    def line(title, have, of, missing):
        print("%-28s %5.1f%%  (%d of %d)" % (title, 100.0 * have / max(of, 1), have, of))
        for m in show(missing):
            print("    never: %s" % m)
        if not every and len(missing) > 12:
            print("    ... %d more (--all)" % (len(missing) - 12))
    print("%d programs (%s)\n" % (len(games), ", ".join(works)))
    def base(f):
        return " ".join(w for w in f.split() if w not in ("cond", "reads-pc", "to-pc"))
    for kind in ("arm", "thumb"):
        mine = sorted({base(f) for f in forms if f.startswith(kind + " ")})
        met = {base(f) for f in seen}
        line("%s forms (no condition, pc)" % ("ARM" if kind == "arm" else "Thumb"), sum(f in met for f in mine), len(mine),
             [f for f in mine if f not in met])
    for kind in ("arm", "thumb"):
        mine = [f for f in forms if f.startswith(kind + " ")]
        line("%s instruction forms" % kind.upper() if kind == "arm" else "Thumb instruction forms",
             sum(f in seen for f in mine), len(mine), [f for f in unseen if f.startswith(kind + " ")])
    ir = sorted((k[3:], n) for k, n in code.items() if k.startswith("ir "))
    print("%-28s %d kinds of step (the rarest: %s)" % ("IR", len(ir), ", ".join("%s %d" % (k, n) for k, n in sorted(ir, key=lambda x: x[1])[:5])))
    left = sorted(((k[12:], n) for k, n in code.items() if k.startswith("interpreted ")), key=lambda x: -x[1])
    if left:
        print("%-28s %s" % ("functions interpreted", "; ".join("%d: %s" % (n, k) for k, n in left)))
    for cpu, regs in ((9, hw.ARM9), (7, hw.ARM7)):
        names = {0x04000000 + o: n for o, n in regs.items()}
        touched = {int(k.split()[3], 16) for k in machine if k.startswith("io ARM%d " % cpu)}
        have = [a for a in names if any(a <= t < a + 4 for t in touched)]
        line("ARM%d I/O registers" % cpu, len(have), len(names), ["%08X %s" % (a, names[a]) for a in sorted(names) if a not in have])
    for cpu, modes in ((9, 8), (7, 4)):
        used = {int(k.split()[3]) for k in machine if k.startswith("dma ARM%d " % cpu)}
        line("ARM%d DMA start modes" % cpu, len(used), modes, ["mode %d" % m for m in range(modes) if m not in used])
        irqs = {int(k.split()[2]) for k in machine if k.startswith("irq ARM%d " % cpu)}
        print("%-28s %s" % ("ARM%d interrupts raised" % cpu, " ".join(str(b) for b in sorted(irqs)) or "none"))


if __name__ == "__main__":
    main()
