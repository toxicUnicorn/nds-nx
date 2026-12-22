"""How fast a game runs converted one way or another, on this computer with no window:

    python tools/benchmark.py GAME.nds [--frames 2400] [--runs 3] [--profiles DIR] [-- CORE OPTIONS ...]

Needs what validate.py needs (Linux or WSL). The game is converted as build.py would (-O1), then again with each
set of the core's options given after --, or with its profile (profile.py's folder) when --profiles says where
they are, and each build is played --runs times, the builds in turn, with validate.py's input. What it prints:
frames a second, the best of the runs, and the checksums of the picture and of main RAM, which say whether a
build plays the game as the first one does (an optimisation must not change them)."""
import argparse
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import build                                            # noqa: E402
import rominfo                                          # noqa: E402
import validate                                         # noqa: E402


def main():
    argv = sys.argv[1:]
    extra = []
    if "--" in argv:
        extra, argv = argv[argv.index("--") + 1:], argv[:argv.index("--")]
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("rom")
    ap.add_argument("--frames", type=int, default=2400)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--profiles")
    ap.add_argument("--work", default=os.path.expanduser("~/.cache/nds-nx/benchmark"))
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    a = ap.parse_args(argv)
    rom = os.path.abspath(a.rom)
    place = validate.place(rominfo.read(rom)["code"], validate.digest(rom))
    work = os.path.join(a.work, place)
    core = build.core() or sys.exit("the recompiler is not built: bash core/build.sh")
    variants = [("as it is", [])]
    if a.profiles:
        prof = os.path.join(a.profiles, place, "profile.txt")
        if not os.path.exists(prof):
            sys.exit("%s: no profile (python tools/profile.py %s)" % (prof, a.rom))
        variants.append(("profile", ["--profile", prof]))
    if extra:
        variants.append((" ".join(extra), extra))
    exes = []
    for k, (name, opts) in enumerate(variants):
        d = os.path.join(work, str(k))
        subprocess.run([core, "recompile", rom, "--out", os.path.join(d, "code"), "--jobs", str(a.jobs), *opts], check=True,
                       stdout=subprocess.DEVNULL)
        subprocess.run(["cmake", "-G", "Ninja", "-S", os.path.join(ROOT, "platform", "headless"), "-B", os.path.join(d, "build"),
                        "-DRECOMP_DIR=" + os.path.join(d, "code"), "-DOPT=-O1", "-DCMAKE_BUILD_TYPE=None"], check=True,
                       stdout=subprocess.DEVNULL)
        subprocess.run(["ninja", "-C", os.path.join(d, "build"), "-j", str(a.jobs)], check=True, stdout=subprocess.DEVNULL)
        exes.append(os.path.join(d, "build", "headless"))
    best = [0.0] * len(variants)
    sums = [None] * len(variants)
    keys = validate.presses(a.frames)
    for _ in range(a.runs):
        for k, exe in enumerate(exes):
            r = subprocess.run([exe, rom, str(a.frames), keys], capture_output=True, text=True,
                               env=dict(os.environ, NDS_OUT=os.path.dirname(exe), NDS_2D_THREADS="0"))
            m = re.search(r"(\d+) frames in ([\d.]+) s.*?2D ([0-9A-F]{8}), RAM ([0-9A-F]{8})", r.stdout)
            if m:
                best[k] = max(best[k], int(m[1]) / float(m[2]))
                sums[k] = (m[3], m[4])
    print("%-28s %8s  %s" % (os.path.basename(rom), "frames/s", "2D, RAM"))
    for (name, _), fps, s in zip(variants, best, sums):
        same = "" if s == sums[0] else "  (plays otherwise)"
        print("  %-26s %8.1f  %s%s  %+.1f%%" % (name, fps, " ".join(s or ("-", "-")), same, 100.0 * (fps / best[0] - 1) if best[0] else 0))


if __name__ == "__main__":
    main()
