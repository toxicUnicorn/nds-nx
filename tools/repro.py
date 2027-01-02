"""A session on the console played again on this computer, to see its crash here (a debugger, a trace):

    python tools/repro.py DIR GAME.nds [--profile PROFILE.txt] [--frames N] [--work DIR] [--trace]

DIR: the game's folder from the card (sdmc:/switch/nds-nx/<code>/), with log.txt, input.txt (what was pressed, frame
by frame) and session.sav (the save as the session began; none: the game started new). Needs g++, CMake, Ninja and
core/bin/nds-core (Linux or WSL). The cartridge is converted as for the console (the same profile gives the same
functions recompiled, and so the same timing), built with the headless host, and played with that input from that
save up to the frame the log ends at, and a little past it.

What it says: how the console's session ended (its "exit:" line and the notes before it) and how the run here
ended, and one of:

  CONFIRMED      the same kind of end, by the same CPU with the same words (the addresses in them too), within a few
                 frames, with the cartridge and the files known to be that session's (exit code 0)
  POSSIBLE       nothing speaks against it, but something of that is not known: a log of an older version names no
                 session, a crash of the program itself (HOST_EXCEPTION) has other addresses here (exit code 3)
  DIFFERENT      another end: another kind, CPU, reason or address, or at another time (exit code 1)
  NOT ENOUGH     one of the two logs has no end to compare (exit code 3)

It stops before anything is built (exit code 2) when GAME.nds is not the cartridge the log names (its code, revision
and SHA-256), or input.txt or session.sav is another session's; --anyway goes on, and then nothing is CONFIRMED.
The run's own notes are in WORK/run.txt. --trace: NDS_TRACE on (every event: large).

The run is the same as the console's as long as the build is (the same commit of the runtime and of the core: the
log's build line names it) and nothing but the input and the save makes a difference, which is the design: the DS
time, its clock included, comes from the frames, not the host's.
"""
import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import build                                            # noqa: E402
import runenv                                           # noqa: E402

FRAME = re.compile(r"^\[\s*(\d+):\d+ ([-0-9])\] (.*)$")
CARTRIDGE = re.compile(r"\] build: .*?; cartridge (\S+) rev (\d+)(?:, sha256 ([0-9a-f]+))?")
NEAR = 3                                                # frames


class End:
    """How a log ends: the exit kind, the last frame named, its last 6 notes but the speed lines, and what stopped the
    game: (CPU, words), the note its report (the CPUs' registers) follows, or None."""
    def __init__(self):
        self.kind, self.last, self.notes, self.why = "INCOMPLETE_LOG", 0, [], None
        self.lost = 0                                   # lines the card did not take in time: the log is not whole


def ending(lines):
    """A log's end, read line by line (a trace's too: only the last notes are kept)."""
    e, note = End(), None
    for ln in lines:
        ln = ln.rstrip("\r\n")
        m = FRAME.match(ln)
        if not m:
            gone = re.match(r"\[log: (\d+) lines were lost", ln)
            e.lost += int(gone.group(1)) if gone else 0
            if note and re.match(r"  \d+ VBlanks, ", ln):
                e.why = note
            continue
        e.last = max(e.last, int(m.group(1)))
        body = m.group(3)
        if not body.startswith(("speed:", "perf,", "session:")):
            e.notes = (e.notes + [body])[-6:]
            note = (m.group(2), body.strip())
        if body.startswith("exit: "):
            e.kind = body[6:].strip()
    return e


def compare(console, here, known):
    """(verdict, why) of two ends; known: the cartridge and the files are known to be the session's."""
    if "INCOMPLETE_LOG" in (console.kind, here.kind):
        return "NOT ENOUGH", "a log without its end"
    if console.kind != here.kind:
        return "DIFFERENT", "%s, not %s" % (here.kind, console.kind)
    if console.kind == "NORMAL_EXIT":
        return "NOT ENOUGH", "no crash to compare"
    host = console.kind == "HOST_EXCEPTION"             # (its words are the same for every one; its addresses the program's)
    if not host and console.why and here.why and console.why != here.why:
        return "DIFFERENT", "ARM%s: %s, not ARM%s: %s" % (here.why + console.why)
    if abs(here.last - console.last) > NEAR:
        return "DIFFERENT", "at frame %d, not %d" % (here.last, console.last)
    if host or not (console.why and here.why):
        return "POSSIBLE", "the same kind at the same time; what stopped it cannot be compared"
    if not known:
        return "POSSIBLE", "the same end, but the cartridge or the files are not known to be that session's"
    return "CONFIRMED", "ARM%s: %s" % here.why


def cartridge(text, rom):
    """(what is wrong, what is not known) of the cartridge given, by the log's build line."""
    m = CARTRIDGE.search(text)
    if not m:
        return [], ["the log names no cartridge"]
    code, rev, sha = m.groups()
    mine = (rom[0x0C:0x10].decode("latin-1"), str(rom[0x1E]) if len(rom) > 0x1E else "?")
    if mine != (code, rev):
        return ["the log is of %s rev %s, the cartridge given is %s rev %s" % ((code, rev) + mine)], []
    if not sha:
        return [], ["the log has no SHA-256 of its cartridge"]
    if not hashlib.sha256(rom).hexdigest().startswith(sha):
        return ["the cartridge given is another dump of %s rev %s (its SHA-256 is not the log's)" % mine], []
    return [], []


def files(text, inp, save):
    """(what is wrong, what is not known) of input.txt (its text) and session.sav (its bytes, None: not there), by the
    log: from 1.0.1 on both files are named in it."""
    wrong, unknown = [], []
    none = re.search(r"\] recording: none(.*)", text)
    if none:
        return ["the log's session recorded no input%s: input.txt is another's" % none.group(1)], []
    log_id, mine = re.search(r"\] session id: (\S+)", text), re.match(r"nds-input 1\r?\n# session (\S+)", inp)
    if not log_id or not mine:
        unknown.append("the log or input.txt names no session (made before 1.0.1)")
    elif log_id.group(1) != mine.group(1):
        wrong.append("input.txt is of session %s, the log of %s" % (mine.group(1), log_id.group(1)))
    m = re.search(r"\] recording: input\.txt; (?:session\.sav (\d+) bytes, crc32 ([0-9A-F]{8})|(no session\.sav))", text)
    if "] input: input.txt cannot be written" in text:
        unknown.append("the log says that input.txt was not kept whole")
    if not m:                                           # (an older log, or "session.sav not known")
        unknown.append("the log does not say which save the session began with")
    elif m.group(3):
        if save is not None:
            wrong.append("the session began with no save, and there is a session.sav")
    elif save is None:
        wrong.append("session.sav is missing (the session began with a save)")
    elif (len(save), "%08X" % zlib.crc32(save)) != (int(m.group(1)), m.group(2)):
        wrong.append("session.sav is not the save the session began with")
    return wrong, unknown


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dir")
    ap.add_argument("rom")
    ap.add_argument("--profile")
    ap.add_argument("--frames", type=int, help="how many frames to play (the log's last frame and 120 more)")
    ap.add_argument("--work", default=os.path.expanduser("~/.cache/nds-nx/repro"))
    ap.add_argument("--trace", action="store_true")
    ap.add_argument("--anyway", action="store_true", help="play it though the cartridge or a file is not the session's")
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    a = ap.parse_args(argv)
    log, inp = os.path.join(a.dir, "log.txt"), os.path.join(a.dir, "input.txt")
    there = "%s is not there: copy the game's folder from the card (sdmc:/switch/nds-nx/<code>/)"
    if not os.path.isfile(log):
        sys.exit(there % log)
    with open(log, encoding="utf-8", errors="replace") as f:
        text = f.read()
    if not os.path.isfile(inp):
        none = re.search(r"\] recording: none(.*)", text)
        sys.exit("the session recorded no input%s: nothing to play" % none.group(1) if none else there % inp)
    console = ending(text.splitlines())
    built = re.search(r"build: (\S+?);", text)
    print("the console: %s at frame %d (build %s)" % (console.kind, console.last, built.group(1) if built else "not named"))
    if console.lost:
        print("   (its log is not whole: %d lines lost; its end is as said, its notes may lack some)" % console.lost)
    for n in console.notes:
        print("   " + n[:200])
    frames = a.frames or console.last + 120
    rom = os.path.abspath(a.rom)
    start = os.path.join(a.dir, "session.sav")
    with open(rom, "rb") as f:
        wrong, unknown = cartridge(text, f.read())
    with open(inp, encoding="utf-8", errors="replace", newline="") as f:
        head = f.read(200)
    save = None
    if os.path.isfile(start):
        with open(start, "rb") as f:
            save = f.read()
    more = files(text, head, save)
    wrong, unknown = wrong + more[0], unknown + more[1]
    for x in wrong + unknown:
        print("   (%s)" % x)
    if wrong and not a.anyway:
        print("not played: these are not one session's (--anyway plays them all the same)")
        return 2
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
    if save is not None:
        shutil.copyfile(start, sav)
    print("== playing %d frames from %s" % (frames, "its save" if save is not None else "a new game"), flush=True)
    env = runenv.clean(NDS_OUT=out, NDS_2D_THREADS="0", NDS_INPUT_FILE=os.path.abspath(inp), **({"NDS_TRACE": "1"} if a.trace else {}))
    notes = os.path.join(a.work, "run.txt")
    with open(notes, "w", encoding="utf-8", errors="replace") as f:     # (straight to the file: a trace is large)
        r = subprocess.run([os.path.join(made, "headless"), rom, str(frames)], stdout=f, stderr=subprocess.STDOUT,
                           env=env)
    with open(notes, encoding="utf-8", errors="replace") as f:
        here = ending(f)
    if here.kind == "INCOMPLETE_LOG" and r.returncode == 0:
        here.kind = "NORMAL_EXIT"
    print("here: %s at frame %d (exit code %d)" % (here.kind, here.last, r.returncode))
    for n in here.notes:
        print("   " + n[:200])
    verdict, why = compare(console, here, not wrong and not unknown)
    print("%s: %s" % (verdict, why))
    print("(this run's notes: %s)" % notes)
    return {"CONFIRMED": 0, "DIFFERENT": 1}.get(verdict, 3)


if __name__ == "__main__":
    sys.exit(main())
