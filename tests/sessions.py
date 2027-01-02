"""The files a session leaves on the console, and what the PC takes for one session's: python tests/sessions.py

Needs g++. Sessions are run one after another over one folder with the runtime's own code (tests/sessions.cpp): one
played, one left from the start screen, one whose game does not start, one played again. After each, log.txt with
input.txt and session.sav, and the .prev ones, must be of one session, or say that nothing was recorded. Then what
tools/repro.py makes of a session's end, of another cartridge and of files that do not belong together."""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import repro                                            # noqa: E402

BAD, RAN = [], []


def check(what, got, want):
    RAN.append(what)
    if got != want:
        BAD.append("%s: %r, not %r" % (what, got, want))


def read(d, name, how="r"):
    p = os.path.join(d, name)
    if not os.path.exists(p):
        return None
    with open(p, how) as f:
        return f.read()


def recorded(tmp):
    exe, d = os.path.join(tmp, "sessions"), os.path.join(tmp, "game")
    os.makedirs(d)
    rt = os.path.join(ROOT, "ndskit", "runtime")
    crc = os.path.join(tmp, "crc.cpp")                  # (the runtime's nds_crc32 is zlib's)
    with open(crc, "w") as f:
        f.write('#include "rt.h"\nuint32_t nds_crc32(const uint8_t* p, size_t n, uint32_t c) { c = ~c; while (n--) { c ^= *p++; '
                "for (int k = 0; k < 8; ++k) c = c >> 1 ^ (c & 1 ? 0xEDB88320u : 0); } return ~c; }\n")
    subprocess.run(["g++", "-std=c++20", "-O1", "-w", "-I" + rt, os.path.join(ROOT, "tests", "sessions.cpp"),
                    os.path.join(rt, "input.cpp"), crc, "-o", exe], check=True)

    def session(*args):
        subprocess.run([exe, d, *args], check=True, stdout=subprocess.DEVNULL)

    def pair(end=""):
        """What repro.py says of a generation's files: its session, whether they are one session's, what is not known."""
        log, inp, save = read(d, "log.txt" + end), read(d, "input.txt" + end), read(d, "session.sav" + end, "rb")
        wrong, unknown = repro.files(log, inp or "", save)
        return log.split("session id: ")[1].split()[0].lstrip("0"), inp is not None, save, bool(wrong), bool(unknown)

    session("a", "played", "save A")
    check("A", pair(), ("a", True, b"save A", False, False))
    r = subprocess.run([exe, "replay", os.path.join(d, "input.txt")], capture_output=True, text=True)
    check("A's input, played again", (r.returncode, r.stdout), (0, "3FE\n"))
    session("b", "left")
    check("B, left from the start screen: no input, and it says so", pair(), ("b", False, None, True, False))
    check("A beside it", pair(".prev"), ("a", True, b"save A", False, False))
    session("c", "failed")
    check("C, whose game does not start", pair(), ("c", False, None, True, False))
    check("B beside it: not A's input", pair(".prev"), ("b", False, None, True, False))
    session("d", "played")
    check("D, a new game", pair(), ("d", True, None, False, False))
    check("C beside it", pair(".prev"), ("c", False, None, True, False))
    session("e", "played", "save E")
    check("E", pair(), ("e", True, b"save E", False, False))
    check("D beside it: no save of another session", pair(".prev"), ("d", True, None, False, False))
    log, inp = read(d, "log.txt"), read(d, "input.txt")
    # the logs before those two: each kept, in the order played
    kept = lambda: sorted(os.listdir(os.path.join(d, "logs")))
    ids = lambda: [read(d, "logs/" + n).split("session id: ")[1].split()[0].lstrip("0") for n in kept()]
    check("the logs before the last two", (kept(), ids()), (["0001.txt", "0002.txt", "0003.txt"], ["a", "b", "c"]))
    check("E's log with D's input", bool(repro.files(log, read(d, "input.txt.prev"), b"save E")[0]), True)
    check("E's log with another save", bool(repro.files(log, inp, b"save X")[0]), True)
    check("E's log without its save", bool(repro.files(log, inp, None)[0]), True)
    session("f", "played", "save F", "none")
    check("F, whose save could not be copied: not known, not 'no save'", pair(), ("f", True, None, False, True))
    session("10", "played", "save G", "save F")
    check("G, an old session.sav left there: not known", pair(), ("10", True, b"save F", False, True))
    session("11", "played", "", "save F")
    check("H, a new game, an old session.sav left there: removed", pair(), ("11", True, None, False, False))
    with open(os.path.join(d, "logs", "notes.txt"), "w") as f:         # (somebody's own file there)
        f.write("mine")
    for n in range(0x20, 0x20 + 60):
        session("%x" % n, "left")
    names = kept()
    check("60 sessions more: the last 50 logs", (len(names), names[0], names[-2], names[-1]), (51, "0017.txt", "0066.txt", "notes.txt"))
    os.remove(os.path.join(d, "logs", "notes.txt"))
    check("... in the order played", ids(), ["%x" % n for n in range(0x20 + 8, 0x20 + 58)])
    shutil.rmtree(os.path.join(d, "logs"))
    with open(os.path.join(d, "logs"), "w") as f:                       # (no folder to be had: as without one)
        f.write("a file")
    for n in ("70", "71", "72", "73"):
        session(n, "left")
    check("no such folder to be had: the last two still", (pair()[0], pair(".prev")[0]), ("73", "72"))
    beside = sorted(n for n in os.listdir(d) if n.startswith("log-"))
    check("... and the ones before beside them", [read(d, n).split("session id: ")[1].split()[0].lstrip("0") for n in beside], ["%x" % (0x20 + 58), "%x" % (0x20 + 59), "70", "71"])
    check("nothing lost, nothing said", "lost" in "".join(read(d, n) for n in [*beside, "log.txt", "log.txt.prev"]), False)
    session("11", "played")
    log = read(d, "log.txt") + "[ 9:000 -] input: input.txt cannot be written: this session's input is not kept whole\n"
    check("an input not kept whole", [len(x) for x in repro.files(log, read(d, "input.txt"), None)], [0, 1])
    old = repro.files("[ 0:000 -] build: x\n", "nds-input 1\n5 3FE 7F 0 0 0\n", b"s")
    check("1.0.0's files: not known, not wrong", (old[0], bool(old[1])), ([], True))


def rom(code=b"ABCE", rev=0, tail=b""):
    h = bytearray(0x200)
    h[0x0C:0x10] = code
    h[0x1E] = rev
    return bytes(h) + tail


def log(cpu="9", why="ARM9 returned to 020381A8, expected 020F2A73", at=80, kind="GUEST_FATAL", report=True):
    return ("[    0:000 -] start\n[ %4d:196 %s] %s\n%s[ %4d:196 -] session: 80 frames\n[ %4d:196 %s] exit: %s\n"
            % (at, cpu, why, "  %d VBlanks, 1.3 s of DS time\n    r0-r12: 0\n" % at if report else "", at, at, cpu, kind)).splitlines()


def verdicts():
    def say(a, b, known=True):
        return repro.compare(repro.ending(a), repro.ending(b), known)[0]
    check("the same end", say(log(), log(at=81)), "CONFIRMED")
    check("the same end, the files not known", say(log(), log(), False), "POSSIBLE")
    check("another CPU's, a frame on", say(log(), log("7", "ARM7 returned to 03800000, expected 03800100", 81)), "DIFFERENT")
    check("another address", say(log(), log(why="ARM9 returned to 020381A8, expected 020F2A77")), "DIFFERENT")
    check("another reason", say(log(), log(why="undefined instruction at 02000000 (ARM9)")), "DIFFERENT")
    check("too late", say(log(), log(at=90)), "DIFFERENT")
    check("another kind", say(log(), log(kind="STACK_OVERFLOW")), "DIFFERENT")
    host = log(why="host: the program itself went wrong (the lines above say where)", kind="HOST_EXCEPTION")
    check("the program's own crash", say(host, host), "POSSIBLE")
    check("no report to read", say(log(report=False), log()), "POSSIBLE")
    check("a log cut short", say(log()[:-1], log()), "NOT ENOUGH")
    check("this run cut short", say(log(), log()[:-1]), "NOT ENOUGH")
    gone = log()
    gone.insert(2, "[log: 7 lines were lost: the card did not take them in time]")
    a, b = repro.ending(gone), repro.ending(log())
    check("a log with lines lost: counted, its end and what stopped the game as they were", (a.lost, b.lost, a.kind, a.last, a.why), (7, 0, b.kind, b.last, b.why))
    check("no crash", say(log(kind="NORMAL_EXIT"), log(kind="NORMAL_EXIT")), "NOT ENOUGH")

    r = rom()
    line = "[ 0:000 -] build: 0123456789ab; commit none; cartridge %s rev %d, sha256 %s; runtime contract 1; -O1; gcc"
    sha = hashlib.sha256(r).hexdigest()[:16]
    check("its cartridge", repro.cartridge(line % ("ABCE", 0, sha), r), ([], []))
    check("another game", len(repro.cartridge(line % ("ABCE", 0, sha), rom(b"XYZE"))[0]), 1)
    check("another revision", len(repro.cartridge(line % ("ABCE", 0, sha), rom(rev=1))[0]), 1)
    check("another dump", len(repro.cartridge(line % ("ABCE", 0, sha), rom(tail=b"x"))[0]), 1)
    check("a log of an old version", [len(x) for x in repro.cartridge("[ 0:000 -] x", r)], [0, 1])


def stops(tmp):
    """The tool itself, given another cartridge: it stops before it builds anything."""
    d, work = os.path.join(tmp, "card"), os.path.join(tmp, "work")
    os.makedirs(d)
    for name, text in (("log.txt", "[ 0:000 -] build: 0123456789ab; commit none; cartridge ABCE rev 0, sha256 00; x\n" + "\n".join(log())),
                       ("input.txt", "nds-input 1\n")):
        with open(os.path.join(d, name), "w") as f:
            f.write(text)
    with open(os.path.join(tmp, "x.nds"), "wb") as f:
        f.write(rom(b"XYZE"))
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "repro.py"), d, f.name, "--work", work], capture_output=True, text=True)
    check("another cartridge: exit code, nothing built", (r.returncode, os.path.exists(work)), (2, False))


def main():
    tmp = tempfile.mkdtemp(prefix="nds-nx-sessions-")
    try:
        recorded(tmp)
        stops(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    verdicts()
    print("cases: %d run, %d failed" % (len(RAN), len(BAD)))
    print("\n".join(BAD) if BAD else "sessions and their ends: as they should be")
    return bool(BAD)


if __name__ == "__main__":
    sys.exit(main())
