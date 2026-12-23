"""A game played on this computer with no window, to see what it spends its time on:

    python tools/profile.py GAME.nds [--out PROFILE.txt] [--frames 3600] [--work DIR] [--input SCRIPT]

Needs g++, CMake, Ninja and core/bin/nds-core (Linux or WSL). The cartridge is converted, built for this computer
with the profile on (platform/headless, PROFILE=1) and played with validate.py's input. What it writes: first
"nds-profile 2", "rom-sha256 HEX" (the cartridge it was made with) and "frames N"; then, line by line, the most
first in each kind:

    sample CPU MODULE KEY N         where the CPU was at its safe points: N of them in that function (MODULE: -1 the
                                    program, else the overlay)
    call CPU MODULE KEY N           how often it was entered
    interp-sample CPU KEY N         ... in code the interpreter ran, from KEY on
    interp-call CPU KEY N           how often the interpreter was started there
    interp-target CPU KEY N         how often code the interpreter ran called there, no module holding it
    indirect CPU SITE KEY N         a call through a register (SITE: its return address; 0 a jump) that went to KEY
    stale CPU KEY N                 a function found written over
    bad-return CPU PC EXPECTED N    a return that went to PC, not where the call expected
    code CPU BASE HEX               the bytes of code the interpreter ran that no module held, as they were the
                                    first time (from its page on, and on to where its branches go)

and last "end" (a profile without it was cut short). The recompiler takes a profile only of this format and made
with this very cartridge; another one it names and leaves out, and converts as without one.

The recompiler takes it back (nds-core recompile --profile, build.py --profile): the places interpreted become
functions of their own, the returns to unknown places landings, the calls through registers that mostly go to one
function direct calls (checked), the hot functions files of their own, compiled harder, the code a game copies or
unpacks modules of their own (found in memory by their bytes, like overlays). A profile only adds knowledge: what the
game did not reach in this run is converted as without one."""
import argparse
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import build                                            # noqa: E402
import runenv                                           # noqa: E402
import rominfo                                          # noqa: E402
import validate                                         # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("rom")
    ap.add_argument("--out")
    ap.add_argument("--frames", type=int, default=3600)
    ap.add_argument("--work", default=os.path.expanduser("~/.cache/nds-nx/profile"))
    ap.add_argument("--input")
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    a = ap.parse_args()
    rom = os.path.abspath(a.rom)
    info = rominfo.read(rom)
    work = os.path.join(a.work, validate.place(info["code"], validate.digest(rom)))
    code, made = os.path.join(work, "code"), os.path.join(work, "build")
    out = os.path.abspath(a.out or os.path.join(work, "profile.txt"))
    core = build.core() or sys.exit("the recompiler is not built: bash core/build.sh")
    os.makedirs(work, exist_ok=True)
    print("== converting", flush=True)
    subprocess.run([core, "recompile", rom, "--out", code, "--jobs", str(a.jobs)], check=True, stdout=subprocess.DEVNULL)
    print("== building with the profile on", flush=True)
    subprocess.run(["cmake", "-G", "Ninja", "-S", os.path.join(ROOT, "platform", "headless"), "-B", made, "-DRECOMP_DIR=" + code,
                    "-DOPT=-O1", "-DCMAKE_BUILD_TYPE=None", "-DPROFILE=1"], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["ninja", "-C", made, "-j", str(a.jobs)], check=True, stdout=subprocess.DEVNULL)
    print("== playing %d frames" % a.frames, flush=True)
    raw = out + ".raw"
    for f in (out, raw):                                # (none of an earlier run is taken for this one's)
        if os.path.exists(f):
            os.remove(f)
    r = subprocess.run([os.path.join(made, "headless"), rom, str(a.frames), a.input or validate.presses(a.frames)],
                       capture_output=True, text=True, env=runenv.clean(NDS_OUT=work, NDS_2D_THREADS="0", NDS_PROFILE=raw))
    print(r.stdout.strip().splitlines()[0] if r.stdout.strip() else r.stderr.strip()[-300:])
    if r.returncode != 0 or not os.path.exists(raw):
        sys.exit("no profile written (exit code %d)" % r.returncode)
    with open(raw, encoding="ascii") as f:
        lines = f.read().splitlines()
    # what it is and what it was made with: the recompiler takes it only for this very cartridge, whole
    head = ["nds-profile 2", "rom-sha256 " + validate.digest(rom), "frames %d" % a.frames]
    with open(out + ".part", "w", encoding="ascii", newline="\n") as f:
        f.write("\n".join(head + lines + ["end"]) + "\n")
    os.replace(out + ".part", out)
    os.remove(raw)
    total = sum(int(x.split()[-1]) for x in lines if x.startswith(("sample ", "interp-sample ")))
    hot = [x.split() for x in lines if x.startswith("sample ")][:5]
    print("== %s: %d lines" % (out, len(lines)))
    for h in hot:
        print("   ARM%s %s%s: %.1f%%" % (h[1], h[3], "" if h[2] == "-1" else " (overlay %s)" % h[2], 100.0 * int(h[4]) / max(total, 1)))


if __name__ == "__main__":
    main()
