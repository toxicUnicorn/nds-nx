"""How many units a DMA copies for each count there is, 0 above all (tests/dma_count.cpp, with ndskit's system.cpp in it):
the ARM9's 0 is 200000h units, which in a cartridge of tests/roms.py would go over the program.

    python tests/dma_count.py          Needs g++ (Linux or WSL). Exit 1 if something is not as expected.
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))

with tempfile.TemporaryDirectory(prefix="nds-nx-dma-") as tmp:
    exe = os.path.join(tmp, "dma_count")
    subprocess.run(["g++", "-std=c++20", "-O2", "-w", "-DNDS_NO_DEBUG", "-I" + os.path.join(HERE, "..", "ndskit", "runtime"),
                    os.path.join(HERE, "dma_count.cpp"), "-o", exe], check=True)
    sys.exit(subprocess.run([exe]).returncode)
