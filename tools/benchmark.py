"""How fast a game runs converted one way or another, on this computer with no window:

    python tools/benchmark.py GAME.nds [--frames 2400] [--runs 3] [--profiles DIR] [-- CORE OPTIONS ...]

Needs what validate.py needs (Linux or WSL). The game is converted as build.py would (-O1), then again with each
set of the core's options given after --, or with its profile (profile.py's folder) when --profiles says where
they are, and each build is played --runs times, the builds in turn, with validate.py's input. What it prints:
for each build the median frames a second of its good runs (exit code 0, all the frames) and their spread, and
the checksums of the picture and of main RAM of those very runs, which say whether a build plays the game as
the first one does (an optimisation must not change them). A change inside the spread is said to be so."""
import argparse
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import build                                            # noqa: E402
import runenv                                           # noqa: E402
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
    # each run whole: its speed and its checksums together, its exit code and its frames; a run that crashed or
    # stopped short counts for nothing. Each build's speed: the median of its good runs, with their spread
    runs = [[] for _ in variants]
    keys = validate.presses(a.frames)
    for _ in range(a.runs):
        for k, exe in enumerate(exes):
            out = os.path.dirname(exe)
            for f in os.listdir(out):                    # (no save of the run before: each starts as the first)
                if f.endswith(".sav"):
                    os.remove(os.path.join(out, f))
            r = subprocess.run([exe, rom, str(a.frames), keys], capture_output=True, text=True,
                               env=runenv.clean(NDS_OUT=out, NDS_2D_THREADS="0"))
            m = re.search(r"(\d+) frames in ([\d.]+) s.*?2D ([0-9A-F]{8}), RAM ([0-9A-F]{8})", r.stdout)
            ok = r.returncode == 0 and m is not None and int(m[1]) == a.frames and float(m[2]) > 0
            runs[k].append({"ok": ok, "code": r.returncode, "frames": int(m[1]) if m else 0,
                            "fps": int(m[1]) / float(m[2]) if ok else 0.0, "sums": (m[3], m[4]) if m else None})
    print("%-28s %8s  %-15s  %s" % (os.path.basename(rom), "frames/s", "spread", "2D, RAM"))
    base = None
    for (name, _), rs in zip(variants, runs):
        good = [x for x in rs if x["ok"]]
        bad = len(rs) - len(good)
        if not good:
            print("  %-26s %8s  %-15s  no good run (%s)" % (name, "-", "-", ", ".join("exit %d, %d frames" % (x["code"], x["frames"]) for x in rs)))
            if base is None:
                print("  (no reference: the first build had no good run)")
                break
            continue
        fps = sorted(x["fps"] for x in good)
        med = fps[len(fps) // 2] if len(fps) % 2 else (fps[len(fps) // 2 - 1] + fps[len(fps) // 2]) / 2
        sums = {x["sums"] for x in good}
        note = []
        if len(sums) > 1:
            note.append("its runs differ: %s" % "; ".join(" ".join(x) for x in sorted(sums)))
        if bad:
            note.append("%d run(s) failed" % bad)
        s0 = sorted(sums)[0]
        if base is None:
            # the first build is the reference: one whose runs disagree, or that has none good, is none
            if name != variants[0][0] or len(sums) > 1:
                print("  %-26s %8.1f  %6.1f-%-8.1f  %s  (no reference: the first build %s)" % (
                    name, med, fps[0], fps[-1], " ".join(s0), "plays differently run to run" if len(sums) > 1 else "had no good run"))
                break
            base = (med, fps[0], fps[-1], s0)
        else:
            if s0 != base[3] or len(sums) > 1:
                note.append("plays otherwise")
            change = 100.0 * (med / base[0] - 1)
            # (a change inside either build's spread says nothing yet)
            within = fps[0] <= base[2] and base[1] <= fps[-1]
            note.append("%+.1f%%%s" % (change, ", within the spread" if within else ""))
        print("  %-26s %8.1f  %6.1f-%-8.1f  %s%s" % (name, med, fps[0], fps[-1], " ".join(s0),
                                                    ("  (" + "; ".join(note) + ")") if note else ""))

if __name__ == "__main__":
    main()
