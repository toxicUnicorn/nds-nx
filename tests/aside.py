"""The thread that makes a frame's picture while the game goes on (platform/switch/aside.h): tests/aside.cpp, as it is and
under ThreadSanitizer, and that faults put in on purpose are seen. Linux or WSL, g++."""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FAULTS = [("the job not waited for", "aside.wait(Aside::JOB);\n        for", "for"),
          ("the pixels not waited for", "aside.wait(Aside::PIXELS);\n        for", "for"),
          ("the last picture not waited for", "aside.wait(Aside::DONE);\n        check(made", "check(made")]


def run(d, name, text, tsan):
    src, exe = os.path.join(d, name + ".cpp"), os.path.join(d, name)
    with open(src, "w", encoding="utf-8") as f:
        f.write(text.replace("../platform", os.path.join(ROOT, "platform").replace("\\", "/")))
    subprocess.run(["g++", "-std=gnu++20", "-O1", "-g", "-Wall", "-Wextra", "-pthread"] + (["-fsanitize=thread"] if tsan else []) + [src, "-o", exe], check=True)
    # (its shadow memory needs the addresses where they always are)
    p = subprocess.run((["setarch", "-R"] if tsan else []) + [exe], capture_output=True, text=True, timeout=100)
    return p.returncode, p.stdout + p.stderr


def main():
    with open(os.path.join(HERE, "aside.cpp"), encoding="utf-8") as f:
        text = f.read()
    bad = 0
    with tempfile.TemporaryDirectory() as d:
        for tsan in (False, True):
            code, said = run(d, "plain%d" % tsan, text, tsan)
            print(said.strip()[-1500:])
            bad += code != 0
        for k, (what, right, wrong) in enumerate(FAULTS):
            assert text.count(right) == 1, what
            code, said = run(d, "fault%d" % k, text.replace(right, wrong), True)
            if not code or "FATAL" in said:
                bad += 1
                print("FAILED: not seen: " + what)
    print("cases: %d run, %d failed" % (2 + len(FAULTS), bad))
    sys.exit(bad != 0)


if __name__ == "__main__":
    main()
