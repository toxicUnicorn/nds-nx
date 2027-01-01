"""The cartridge's backup memory (ndskit/runtime/cart.cpp), each kind of chip as the SDK talks to it, with no game:

    python tests/backup.py [--source cart.cpp]

Needs g++ (Linux or WSL). The kind is never told to the runtime: it is known by what a game sends. For each kind, with and
without the SDK's first read of one byte: pages written, read again, saved, and read again in a second run; the file is as
large as the chip. A chip of 512 bytes read before anything is written (as games do that check their data first), its second
half; a file of 8 KiB from elsewhere or from an earlier version for such a chip; and that a file is the same byte for byte
when a game only reads it. --source: another cart.cpp (an older one must fail)."""
import argparse
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SIZE = {"512": 512, "8k": 8192, "32k": 32768, "64k": 65536, "flash": 262144}
PAGE = {"512": 16, "8k": 32, "32k": 32768, "64k": 128, "flash": 256}


def made(n):
    return bytes((at * 37 + (at >> 8) * 11 + 5) & 0xFF for at in range(n))


class Checks:
    run = failed = 0

    def __call__(self, name, got, want):
        self.run += 1
        if got != want:
            self.failed += 1
            print("FAILED %s: %r, not %r" % (name, got if len(repr(got)) < 200 else "other bytes", want if len(repr(want)) < 200 else "these"))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", default=os.path.join(ROOT, "ndskit", "runtime", "cart.cpp"))
    a = ap.parse_args()
    check = Checks()
    with tempfile.TemporaryDirectory(prefix="nds-nx-backup-") as tmp:
        exe = os.path.join(tmp, "backup")
        subprocess.run(["g++", "-std=c++20", "-O1", "-g", "-fsanitize=address,undefined", "-w", "-I" + os.path.join(ROOT, "ndskit", "runtime"),
                        '-DCART_SOURCE="%s"' % os.path.abspath(a.source), os.path.join(ROOT, "tests", "backup.cpp"), "-o", exe, "-lpthread"], check=True)
        n = 0

        def folder(save=None):
            nonlocal n
            n += 1
            d = os.path.join(tmp, str(n))
            os.makedirs(d)
            if save is not None:
                with open(os.path.join(d, "game.sav"), "wb") as f:
                    f.write(save)
            return d

        def run(d, chip, *what):
            p = subprocess.run([exe, d, chip, *what], capture_output=True, text=True, timeout=60)
            return p.stdout + p.stderr if p.returncode == 0 else "exit %d: %s" % (p.returncode, (p.stdout + p.stderr)[-600:])

        def file(d, name="game.sav"):
            try:
                with open(os.path.join(d, name), "rb") as f:
                    return f.read()
            except FileNotFoundError:
                return None
        for chip, size in SIZE.items():
            pages = min(size, 65536) // PAGE[chip]
            for first in ((), ("probe", "read")):
                name = "%s, %s" % (chip, "read first" if first else "written first")
                d = folder()
                said = run(d, chip, *first, "write:%d" % pages, "check:%d" % pages, "end")
                check(name + ": what was written is read", said.count("ok: 0 of"), 1)
                check(name + ": the file's size", len(file(d) or b""), size)
                check(name + ": the file", (file(d) or b"")[:pages * PAGE[chip]], made(pages * PAGE[chip]))
                check(name + ": read in the next run", run(d, chip, "probe", "check:%d" % pages).count("ok: 0 of"), 1)
            # only read: the file stays, byte for byte, and nothing is put beside it
            whole = made(size)
            d = folder(whole)
            run(d, chip, "probe", "read", "upper", "end")
            check(chip + ", only read: the file is the same", file(d) == whole, True)
            check(chip + ", only read: nothing beside it", sorted(os.listdir(d)), ["game.nds", "game.sav"])
        # AUXSPICNT: the speed, the hold, the slot's mode, interrupt and enable are kept; "busy" (bit 7) is the chip's to say (GBATEK),
        # and a game that writes FFFF there and waits for it to go waits no more
        check("AUXSPICNT written with FFFF", run(folder(), "8k", "bits").splitlines()[:1], ["bits E043"])
        # 512 bytes, read before anything is written, and written by less than a page: what it gave is not taken for its address
        d = folder()
        said = run(d, "512", "probe", "read", "upper")
        check("512, a new one: blank in both halves", len({x.split()[1] for x in said.splitlines() if x.startswith("read")}), 1)
        check("512, a new one: known by the first read", said.count("a chip of 512 bytes, by the game's first read"), 1)
        check("512, a new one: no command is refused", "not done" in said, False)
        d = folder()
        said = run(d, "512", "probe", "read", "short", "end")
        check("512, a short write first: read again", said.count("ok: 0 of 12"), 1)
        check("512, a short write first: the file", file(d), b"\xff" * 0x14 + made(0x20)[0x14:] + b"\xff" * 480)
        # a file of 8 KiB for it
        good, old = made(512), bytearray(b"\xff" * 8192)
        old[0x14CC:0x14D8] = b"earlier mess"
        for name, save, want in (("padded", good + b"\xff" * 7680, good), ("padded with 0", good + bytes(7680), good), ("again and again", good * 16, good),
                                 ("an earlier version's", bytes(old), b"\xff" * 512)):
            d = folder(save)
            run(d, "512", "probe", "read", "end")
            check("8 KiB, %s: the first read of all" % name, [x for x in run(d, "512", "probe").splitlines() if x.startswith("first")][0], "first %02X" % want[0])
            check("8 KiB, %s: as it was until the game writes" % name, file(d) == save, True)
            check("8 KiB, %s: kept beside" % name, file(d, "game.sav.8k") == save, True)
            run(d, "512", "probe", "write:1", "end")
            check("8 KiB, %s: what the game has" % name, file(d), made(16) + want[16:])
            check("8 KiB, %s: still kept" % name, file(d, "game.sav.8k") == save, True)
        # one kept before, another save or a part of this one: it stays, and this one goes beside it; the same one is not kept twice
        for name, before in (("another", b"\x07" * 8192), ("cut short", (good * 16)[:100]), ("empty", b""), ("the same", good * 16)):
            d = folder(good * 16)
            with open(os.path.join(d, "game.sav.8k"), "wb") as f:
                f.write(before)
            run(d, "512", "probe", "write:1", "end")
            check("8 KiB, one kept before, %s: still there" % name, file(d, "game.sav.8k") == before, True)
            check("8 KiB, one kept before, %s: this one kept too" % name, file(d, "game.sav.8k.2"), None if before == good * 16 else good * 16)
            check("8 KiB, one kept before, %s: what the game has" % name, file(d), made(16) + good[16:])
        d = folder(bytes(old))
        for k in ("", *(".%d" % k for k in range(2, 10))):
            os.makedirs(os.path.join(d, "game.sav.8k" + k))     # (it cannot be written there)
        said = run(d, "512", "probe", "read", "write:2", "check:2", "end")
        check("8 KiB that cannot be kept: left as it is, and said", (file(d) == bytes(old), "not saved, so that" in said), (True, True))
        check("8 KiB that cannot be kept: the game goes on", said.count("ok: 0 of"), 1)
        os.rmdir(os.path.join(d, "game.sav.8k.3"))              # (and where it can again)
        run(d, "512", "probe", "write:2", "end")
        check("8 KiB that can be kept again", (file(d, "game.sav.8k.3") == bytes(old), file(d)), (True, made(32) + b"\xff" * 480))
        # the same one under a later name, the first one free
        d = folder(good * 16)
        with open(os.path.join(d, "game.sav.8k.2"), "wb") as f:
            f.write(good * 16)
        run(d, "512", "probe", "write:1", "end")
        check("8 KiB, kept under a later name: not twice", sorted(os.listdir(d)), ["game.nds", "game.sav", "game.sav.8k.2"])
        # a real 8 KiB chip's file is no such one
        d = folder(made(8192))
        run(d, "8k", "probe", "write:4", "end")
        check("8 KiB, its own chip", (file(d) == made(8192), file(d, "game.sav.8k")), (True, None))
    print("cases: %d run, %d failed" % (check.run, check.failed))
    return 1 if check.failed else 0


if __name__ == "__main__":
    sys.exit(main())
