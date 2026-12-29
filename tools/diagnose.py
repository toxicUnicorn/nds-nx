"""Which of the recompiler's optimisations a game's differing calls come of:

    python tools/diagnose.py WORK/GAME [--apply]

WORK/GAME is a game's folder of validate.py: the calls that differed from the interpreter are kept there
(checked/case-*.bin). The game is built again with each optimisation off in turn, and all of them off, and every
case run again on each build:

    case                         all on   no fold   no flags   no calls   no blocks   none
    case-arm9-02012340-1.bin     differs  alike     differs    differs    differs     alike     -> fold

A case alike with one optimisation off comes of that one. --apply writes the functions of the cases that some
build made alike to WORK/GAME/plain.txt: built with no optimisation (nds-core --plain, build.py --plain), they
run as the interpreter does while the rest stays fast. Needs what validate.py needs (Linux or WSL)."""
import argparse
import concurrent.futures
import glob
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import build                                            # noqa: E402
import runenv                                           # noqa: E402

VARIANTS = [("all on", ""), ("no fold", "fold"), ("no flags", "flags"), ("no calls", "calls"), ("no blocks", "blocks"),
            ("no regs", "regs"), ("none", "all")]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("work")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // len(VARIANTS)))
    a = ap.parse_args()
    cases = sorted(glob.glob(os.path.join(a.work, "checked", "case-*.bin")))
    if not cases:
        sys.exit("%s: no differing call kept there" % a.work)
    try:
        with open(os.path.join(a.work, "rom.txt"), encoding="utf-8") as f:
            rom = f.read().strip()
    except OSError:
        rom = os.environ.get("NDS_ROM") or sys.exit("which cartridge? NDS_ROM=GAME.nds")
    core = build.core() or sys.exit("the recompiler is not built: bash core/build.sh")

    def variant(name, off):
        d = os.path.join(a.work, "diagnose", off or "on")
        code, made = os.path.join(d, "code"), os.path.join(d, "build")
        subprocess.run([core, "recompile", rom, "--out", code, "--jobs", str(a.jobs), *(["--off", off] if off else [])],
                       check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["cmake", "-G", "Ninja", "-S", os.path.join(ROOT, "platform", "headless"), "-B", made,
                        "-DRECOMP_DIR=" + code, "-DOPT=-O0", "-DCMAKE_BUILD_TYPE=None", "-DCHECKED=1"], check=True,
                       stdout=subprocess.DEVNULL)
        subprocess.run(["ninja", "-C", made, "-j", str(a.jobs)], check=True, stdout=subprocess.DEVNULL)
        out = {}
        for c in cases:
            r = subprocess.run([os.path.join(made, "headless"), rom, "0"], capture_output=True, text=True,
                               env=runenv.clean(NDS_REPLAY=c, NDS_OUT=d))
            m = re.search(r"(\d+) alike, (\d+) different, (\d+) not", r.stdout)
            out[c] = "error" if not m else "alike" if m[1] != "0" else "differs" if m[2] != "0" else "n/c"
        return name, out
    with concurrent.futures.ThreadPoolExecutor(len(VARIANTS)) as ex:
        got = dict(ex.map(lambda v: variant(*v), VARIANTS))
    print("%-34s" % "case" + "".join("%-10s" % n for n, _ in VARIANTS))
    plain = []
    for c in cases:
        row = [got[n][c] for n, _ in VARIANTS]
        single = [n for (n, _), r in zip(VARIANTS[1:4], row[1:4]) if r == "alike"]
        cause = single[0][3:] if len(single) == 1 else ("several" if single else "the optimisations" if row[4] == "alike"
                                                         else "not the optimisations: the recompiler's own translation, or the runtime")
        print("%-34s" % os.path.basename(c)[:33] + "".join("%-10s" % r for r in row) + " -> " + cause)
        if row[0] == "differs" and "alike" in row[1:]:
            plain.append(os.path.basename(c).split("-")[2])
    if a.apply and plain:
        path = os.path.join(a.work, "plain.txt")
        with open(path, "w", encoding="ascii") as f:
            f.write("\n".join(sorted(set(plain))) + "\n")
        print("%d functions with no optimisation: %s (build.py --plain, nds-core --plain)" % (len(set(plain)), path))


if __name__ == "__main__":
    main()
