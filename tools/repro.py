"""A session on the console played again on this computer, to see its crash here (a debugger, a trace):

    python tools/repro.py DIR GAME.nds [--profile PROFILE.txt] [--frames N] [--work DIR] [--trace]

DIR: the game's folder from the card (sdmc:/switch/nds-nx/<code>/), with log.txt, input.txt (what was pressed, frame
by frame) and session.sav (the save as the session began; none: the game started new). Needs g++, CMake, Ninja and
core/bin/nds-core (Linux or WSL). The cartridge is converted as for the console (the same profile gives the same
functions recompiled, and so the same timing), built with the headless host, and played with that input from that
save up to the frame the log ends at, and a little past it.

What it says: how the console's session ended (its "exit:" line and the notes before it) and how the run here
ended, and whether the end is the same (the same kind, within a few frames). The run's own notes are in
WORK/run.txt. --trace: NDS_TRACE on (every event: large).

The run is the same as the console's as long as the build is (the same commit of the runtime and of the core: the
log's build line names it) and nothing but the input and the save makes a difference, which is the design: the DS
time, its clock included, comes from the frames, not the host's.
"""
import argparse
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import build                                            # noqa: E402
import runenv                                           # noqa: E402

FRAME = re.compile(r"^\[\s*(\d+):\d+ [-0-9]\] (.*)$")


def ending(lines):
    """(the exit kind, the last frame named, its last 6 notes but the speed lines) of a log, line by line (a trace's
    too: only the last notes are kept)."""
    kind, last, notes = "INCOMPLETE_LOG", 0, []
    for ln in lines:
        ln = ln.rstrip("\n")
        m = FRAME.match(ln)
        if not m:
            continue
        last = max(last, int(m.group(1)))
        body = m.group(2)
        if not body.startswith(("speed:", "perf,", "session:")):
            notes = (notes + [body])[-6:]
        if body.startswith("exit: "):
            kind = body[6:].strip()
    return kind, last, notes


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dir")
    ap.add_argument("rom")
    ap.add_argument("--profile")
    ap.add_argument("--frames", type=int, help="how many frames to play (the log's last frame and 120 more)")
    ap.add_argument("--work", default=os.path.expanduser("~/.cache/nds-nx/repro"))
    ap.add_argument("--trace", action="store_true")
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    a = ap.parse_args(argv)
    log, inp = os.path.join(a.dir, "log.txt"), os.path.join(a.dir, "input.txt")
    for f in (log, inp):
        if not os.path.isfile(f):
            sys.exit("%s is not there: copy the game's folder from the card (sdmc:/switch/nds-nx/<code>/)" % f)
    with open(log, encoding="utf-8", errors="replace") as f:
        text = f.read()
    kind, last, notes = ending(text.splitlines())
    built = re.search(r"build: (\S+?);", text)
    print("the console: %s at frame %d (build %s)" % (kind, last, built.group(1) if built else "not named"))
    for n in notes:
        print("   " + n[:200])
    frames = a.frames or last + 120
    rom = os.path.abspath(a.rom)
    code, made, out = (os.path.join(a.work, x) for x in ("code", "build", "out"))
    core = build.core() or sys.exit("the recompiler is not built: bash core/build.sh")
    os.makedirs(out, exist_ok=True)
    print("== converting", flush=True)
    cmd = [core, "recompile", rom, "--out", code, "--jobs", str(a.jobs)] + (["--profile", a.profile] if a.profile else [])
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
    print("== building", flush=True)
    subprocess.run(["cmake", "-G", "Ninja", "-S", os.path.join(ROOT, "platform", "headless"), "-B", made,
                    "-DRECOMP_DIR=" + code, "-DOPT=-O1", "-DCMAKE_BUILD_TYPE=None"], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["ninja", "-C", made, "-j", str(a.jobs)], check=True, stdout=subprocess.DEVNULL)
    # the save as the session began, where the headless host looks for it (NDS_OUT/<the cartridge's name>.sav)
    sav = os.path.join(out, os.path.splitext(os.path.basename(rom))[0] + ".sav")
    for f in (sav, sav + ".new"):
        if os.path.exists(f):
            os.remove(f)
    start = os.path.join(a.dir, "session.sav")
    if os.path.isfile(start):
        shutil.copyfile(start, sav)
    print("== playing %d frames from %s" % (frames, "its save" if os.path.isfile(start) else "a new game"), flush=True)
    env = runenv.clean(NDS_OUT=out, NDS_2D_THREADS="0", NDS_INPUT_FILE=os.path.abspath(inp), **({"NDS_TRACE": "1"} if a.trace else {}))
    notes = os.path.join(a.work, "run.txt")
    with open(notes, "w", encoding="utf-8", errors="replace") as f:     # (straight to the file: a trace is large)
        r = subprocess.run([os.path.join(made, "headless"), rom, str(frames)], stdout=f, stderr=subprocess.STDOUT,
                           env=env)
    with open(notes, encoding="utf-8", errors="replace") as f:
        here, at, end = ending(f)
    if here == "INCOMPLETE_LOG" and r.returncode == 0:
        here = "NORMAL_EXIT"
    print("here: %s at frame %d (exit code %d)" % (here, at, r.returncode))
    for n in end:
        print("   " + n[:200])
    # (a log cut short is no end to match: the console's and this run's must both say how they ended)
    same = here == kind and kind not in ("NORMAL_EXIT", "INCOMPLETE_LOG") and abs(at - last) <= 3
    print("the same end: %s" % ("yes" if same else "no"))
    print("(this run's notes: %s)" % notes)
    return 0 if same else 1


if __name__ == "__main__":
    sys.exit(main())
