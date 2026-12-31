"""How a game's end by a fault is told: the log's last line, whether the save was written, and the player's words.

    python3 tests/endings.py [--jobs N]         Needs g++, CMake, Ninja and core/bin/nds-core (Linux or WSL)

A cartridge writes its backup memory and at once goes where there is no code; another plays on. The same with a card that
does not take the save; with no memory for the cartridge; with the small stacks of a host that has little memory. The words
themselves (platform/switch/end_words.h) are held to each kind of end.

Not checked: that the console shows them, and after a fault of its GPU. That is for the Switch."""
import argparse
import os
import re
import resource
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "tests"), os.path.join(ROOT, "tools"), ROOT]
import gpu_loads                                        # noqa: E402
import runenv                                           # noqa: E402
from romkit import BASE9, NE, Prog                      # noqa: E402

WHAT = ("The game did something", "stopped the graphics", "This program itself failed", "not enough memory", "too deep", "stopped by an error")
KINDS = ("GUEST_FATAL", "GPU_FAULT", "HOST_EXCEPTION", "OUT_OF_MEMORY", "STACK_OVERFLOW")
WORDS = """#include "end_words.h"
int main(int argc, char** argv) {
    static char t[1024];
    for (int i = 1; i < argc; ++i) for (int saved = 0; saved < 3; ++saved)
    {
        std::printf("%s\\x04", end_words(t, sizeof t, argv[i], (EndSave)saved, "switch/nds-nx/ABCD", saved ? "0123456789ab; commit 1" : nullptr));
        // (as an argument of the program that shows them, and back)
        static char arg[1500], small[100];
        if (!words_packed(arg, sizeof arg, t) || words_packed(small, sizeof small, t) || std::strpbrk(arg, " \\n\\t\\r\\\"")) return 1;
        words_unpacked(arg);
        if (std::strcmp(arg, t)) return 1;
    }
}
"""


def program(ends, wait=0, each=None):
    """The ARM9: ten bytes into the backup memory, `wait` VBlanks (each: what is done in one), then (ends) a jump to where no
    code is, or on for ever."""
    a = Prog(BASE9)

    def send(*data):
        for k, v in enumerate(data):
            a.put(0x040001A0, 0xA040 if k + 1 < len(data) else 0xA000, half=True)    # (held but for the last byte)
            a.put(0x040001A2, v, half=True)
    send(6)
    send(2, 0, 0, *range(1, 11))
    a.li(4, wait + 1)
    a.label("frame")
    if each:
        each(a)
    a.wait(0x04000004, 0x01FF0000, 191 << 16)
    a.wait(0x04000004, 0x01FF0000, 192 << 16)
    a.dp("sub", 4, 4, imm=1, s=True)
    a.b("frame", cond=NE)
    if ends:
        if each:                                        # (in the middle of a picture)
            a.wait(0x04000004, 0x01FF0000, 100 << 16)
        a.li(0, 0x0E000000)
        a.word(0xE12FFF10)                              # bx r0
    a.label("on")
    a.b("on")
    a.pool()
    return a


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 4))
    ap.add_argument("--rom", help="only write the cartridge that ends by a fault after 5 s")
    a = ap.parse_args()
    if a.rom:
        with open(a.rom, "wb") as f:
            f.write(gpu_loads.cartridge(None, 0, program(True, 300)))
        return 0
    check = gpu_loads.Checks()
    with tempfile.TemporaryDirectory(prefix="nds-nx-endings-") as out:
        for ends in (True, False):
            exe, rom = gpu_loads.played(out, "ends" if ends else "goes-on", a.jobs, 0, None, program(ends))
            for writable in (True, False):
                d = os.path.join(out, "%d%d" % (ends, writable))
                save = os.path.join(d, os.path.basename(rom)[:-4] + ".sav")
                os.makedirs(d if writable else save + ".part")          # (a folder where the save would be written)
                p = subprocess.run([exe, rom, "20"], capture_output=True, text=True, timeout=60, env=runenv.clean(NDS_OUT=d))
                name = "%s, the card %s" % ("a fault" if ends else "no fault", "takes the save" if writable else "does not take it")
                check(name + ": the player is told", re.findall(r"^told: (.*)$", p.stderr, re.M), ["GUEST_FATAL, " + ("saved" if writable else "not saved")] if ends else [])
                check(name + ": the log's end", re.findall(r"exit: (\w+)", p.stderr), ["GUEST_FATAL"] if ends else [])
                check(name + ": the exit code", p.returncode, int(ends))
                if ends:
                    check(name + ": told after the log's end", p.stderr.find("told:") > p.stderr.find("exit:"), True)
                    got = b""
                    if os.path.isfile(save):
                        with open(save, "rb") as f:
                            got = f.read(10)
                    check(name + ": the save", got, bytes(range(1, 11)) if writable else b"")
        # (exe, rom: the one that plays on) no memory for the cartridge itself: an exception nobody takes; and small stacks
        big = os.path.join(out, "big.nds")
        with open(rom, "rb") as f, open(big, "wb") as t:
            t.write(f.read())
            t.truncate(512 << 20)
        for name, game, limit, env in (("no memory for the cartridge", big, 400 << 20, {}), ("stacks of 64 KiB", rom, 0, {"NDS_STACK_KB": "64"})):
            d = os.path.join(out, name.replace(" ", "-"))
            os.makedirs(d)
            p = subprocess.run([exe, game, "20"], capture_output=True, text=True, timeout=60, env=runenv.clean(NDS_OUT=d, **env),
                               preexec_fn=(lambda: resource.setrlimit(resource.RLIMIT_AS, (limit, limit))) if limit else None)
            check(name + ": the player is told", re.findall(r"^told: (\w+)", p.stderr, re.M), ["OUT_OF_MEMORY"] if limit else [])
            check(name + ": the log's end", re.findall(r"exit: (\w+)", p.stderr), ["OUT_OF_MEMORY"] if limit else [])
            check(name + ": the exit code", p.returncode, int(limit > 0))
            check(name + ": the log says so of the stacks", len(re.findall("each new one has a stack of 64 KiB", p.stderr)), int(not limit))
        src, exe = os.path.join(out, "words.cpp"), os.path.join(out, "words")
        with open(src, "w", encoding="utf-8") as f:
            f.write(WORDS)
        subprocess.run(["g++", "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror", "-I" + os.path.join(ROOT, "platform", "switch"), src, "-o", exe], check=True)
        said = subprocess.run([exe, *KINDS, "ANOTHER"], capture_output=True, text=True, check=True).stdout.split("\x04")[:-1]
    check("the words: one for each kind and way of the save", (len(said), len(set(said))), (18, 18))
    check("... and another reason for each", len({t.split("\n")[2] for t in said}), 6)
    for k, t in enumerate(said):
        name = (*KINDS, "ANOTHER")[k // 3]
        check(name + ": what happened", WHAT[k // 3] in t, True)
        check(name + ": of the save what is so", ("Your save is safe" in t, "COULD NOT BE WRITTEN" in t, "save is" in t or "SAVE" in t), (k % 3 == 1, k % 3 == 0, k % 3 < 2))
        check(name + ": the kind and the build", t.split("\n")[-2], "%s, build %s" % (name, "0123456789ab" if k % 3 else "?"))
        check(name + ": where the files are", "\nswitch/nds-nx/ABCD\n" in t, True)
        check(name + ": it fits the console's 80 letters and 45 lines", max(map(len, t.split("\n"))) < 80 and t.count("\n") < 40, True)
    print("cases: %d run, %d failed" % (check.run, check.failed))
    print("endings: %s" % ("FAILED" if check.failed else "each is told as it was"))
    return check.failed != 0


if __name__ == "__main__":
    sys.exit(main())
