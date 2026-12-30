"""What a recorded run played again says of itself (platform/switch/replay.h): python tests/replay.py

Needs g++. A made-up game is played over test folders: the same, another one from some frame on, stopped, cut short, and
folders that cannot be played. Not here: the Switch, and whether a real game goes the same way there."""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BAD, RAN = [], []


def main():
    with tempfile.TemporaryDirectory() as tmp:
        exe = os.path.join(tmp, "replay")
        subprocess.run(["g++", "-std=gnu++20", "-O1", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                        os.path.join(ROOT, "tests", "replay.cpp"), "-o", exe], check=True)

        def play(what, want, files, *args, run=True):
            d = os.path.join(tmp, str(len(RAN)))
            os.makedirs(os.path.join(d, "run"))
            for name, text in files.items():
                with open(os.path.join(d, name), "w", newline="") as f:
                    f.write(text)
            r = subprocess.run([exe, d, os.path.join(d, "run" if run else "none"), *map(str, args)], capture_output=True, text=True)
            RAN.append(what)
            if not r.stdout.startswith(want) or r.stderr:
                BAD.append("%s: %r %s, not %r" % (what, r.stdout, r.stderr[-300:], want))
            p = os.path.join(d, "run", "sums.txt")
            return open(p).read() if os.path.exists(p) else None

        pressed = "nds-input 1\n# session 1\n5 3FE 7F 0 0 0\n2990 3FF 7F 0 0 0\n"
        sums = play("the first time", "PLAYED to VBlank 3050; nothing to compare", {"input.txt": pressed})
        RAN.append("its sums")
        if sums != "".join("%d %08X %08X\n" % (v, v * 3, v * 5) for v in range(600, 3001, 600)):
            BAD.append("its sums: %r" % sums)
        both = {"input.txt": pressed, "sums.txt": sums}
        play("the same again", "SAME: 5 of 5 sums, to VBlank 3050", both)
        play("another RAM", "DIVERGED at VBlank 1800: RAM; 2 sums before it the same", both, 0, 1300, 1)
        play("another 2D", "DIVERGED at VBlank 600: 2D; 0 sums", both, 0, 1, 2)
        play("both, at the last sum", "DIVERGED at VBlank 3000: RAM and 2D; 4 sums", both, 0, 3000, 3)
        play("another past the last sum is not seen", "SAME", both, 0, 3001, 3)
        play("stopped by the player", "STOPPED by the player at VBlank 1000 of 3050; 1 of 5", both, 0, 0, 0, 1000)
        play("diverged, then stopped", "DIVERGED at VBlank 600", both, 0, 1, 1, 1000)
        play("the game ended before", "ENDED EARLY at VBlank 700 of 3050; 1 of 5", both, 700)
        play("a time of its own", "SAME: 5 of 5 sums, to VBlank 4000", {**both, "end.txt": "4000\n"})
        play("too short for the sums", "INCOMPLETE: only 1 of 5", {**both, "end.txt": "700"})
        play("other frames' sums", "DIVERGED at VBlank 600: the VBlank", {**both, "sums.txt": "601 1 2\n"})
        play("no input", "no: no input.txt", {})
        play("an empty input", "no: input.txt has no change", {"input.txt": "nds-input 1\n"})
        play("an end that is none", "no: end.txt", {**both, "end.txt": "soon"})
        play("a negative end", "no: end.txt", {**both, "end.txt": "-1"})
        play("an end with more to it", "no: end.txt", {**both, "end.txt": "600garbage"})
        play("a sum with more to it", "no: sums.txt", {**both, "sums.txt": sums + "3600 1 2 3\n"})
        play("files made on Windows", "SAME: 5 of 5", {k: v.replace("\n", "\r\n") for k, v in {**both, "end.txt": "3050\n"}.items()})
        play("empty sums do not agree with all", "no: sums.txt", {**both, "sums.txt": ""})
        play("sums out of order", "no: sums.txt", {**both, "sums.txt": "600 1 2\n600 1 2\n"})
        d = os.path.join(tmp, "one")
        os.makedirs(d)
        for name, text in both.items():
            with open(os.path.join(d, name), "w") as f:
                f.write(text)
        os.makedirs(os.path.join(d, "bad", "sums.txt"))         # (there, and not to be read)
        with open(os.path.join(d, "bad", "input.txt"), "w") as f:
            f.write(pressed)
        for what, a, want in (("the same folder for both: what is compared with is kept", (d, d), "no: the run's folder has"),
                              ("sums that cannot be read are not 'none'", (os.path.join(d, "bad"), tmp), "no: ")):
            r = subprocess.run([exe, *a], capture_output=True, text=True)
            RAN.append(what)
            if not r.stdout.startswith(want) or open(os.path.join(d, "sums.txt")).read() != sums:
                BAD.append("%s: %r" % (what, r.stdout))
        play("no folder for the run", "no: the run's", both, run=False)
    print("\n".join(BAD) or "all as they should be")
    print("cases: %d run, %d failed" % (len(RAN), len(BAD)))
    return 1 if BAD else 0


if __name__ == "__main__":
    sys.exit(main())
