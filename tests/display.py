"""What the Switch's renderer does that needs no GPU (tests/display.cpp): which pixels edge marking may touch, the
room the depth test "equal" has, when the 3D's resolution is lowered, how a run's frame times are told, a display capture's
words, and where on the screen a puff of smoke has anything to show (tests/cut.cpp). Nothing here
draws with the GPU or reads a clock: what the console shows is not checked by it.

    python tests/display.py            Needs g++ (Linux or WSL). Exit 1 if something is not as expected.
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))

with tempfile.TemporaryDirectory(prefix="nds-nx-display-") as tmp:
    codes = []
    for name in ("display", "cut"):
        exe = os.path.join(tmp, name)
        subprocess.run(["g++", "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                        "-I" + os.path.join(HERE, "..", "ndskit", "runtime"), "-I" + os.path.join(HERE, "..", "platform", "switch"),
                        os.path.join(HERE, name + ".cpp"), "-o", exe], check=True)
        codes.append(subprocess.run([exe]).returncode)
    sys.exit(any(codes))
