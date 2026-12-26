"""What the Switch's renderer does that needs no GPU (tests/display.cpp): which pixels edge marking may touch, the
room the depth test "equal" has, when the 3D's resolution is lowered, how a run's frame times are told, and a display capture's words. Nothing here
draws with the GPU or reads a clock: what the console shows is not checked by it.

    python tests/display.py            Needs g++ (Linux or WSL). Exit 1 if something is not as expected.
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))

with tempfile.TemporaryDirectory(prefix="nds-nx-display-") as tmp:
    exe = os.path.join(tmp, "display")
    subprocess.run(["g++", "-std=c++20", "-O2", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    os.path.join(HERE, "display.cpp"), "-o", exe], check=True)
    sys.exit(subprocess.run([exe]).returncode)
