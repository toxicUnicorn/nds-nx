"""End to end on a synthetic ROM: extract, recompile, compile with the host C compiler, run, check the exit code.
Run from the repository root: python -m unittest discover tests"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.dirname(__file__))
import blz  # noqa: E402
import extract_rom  # noqa: E402
import make_test_rom  # noqa: E402


class TestBLZ(unittest.TestCase):
    def test_literals_and_backref(self):
        # BLZ is read and written backwards. In read order: flags, literal 'B', 'A', 'C', then a back-reference of
        # 18 bytes at distance 3, which repeats the 3 bytes already written: 21 bytes of "CAB".
        flags = 0b00010000
        ref = ((18 - 3) << 12) | (3 - 3)
        stream = bytes(reversed([flags, ord("B"), ord("A"), ord("C"), ref >> 8, ref & 0xFF]))
        hdr_len = 8
        enc_len = len(stream) + hdr_len
        inc = 21 - enc_len
        data = b"P" + stream + (enc_len | (hdr_len << 24)).to_bytes(4, "little") + inc.to_bytes(4, "little")
        self.assertEqual(blz.decompress(data), b"P" + b"CAB" * 7)

    def test_uncompressed_passthrough(self):
        data = b"abcdefgh" + bytes(8)
        self.assertEqual(blz.decompress(data), data)


class TestPipeline(unittest.TestCase):
    def test_extract_recompile_run(self):
        tmp = tempfile.mkdtemp()
        try:
            rom = os.path.join(tmp, "test.nds")
            with open(rom, "wb") as f:
                f.write(make_test_rom.build())
            game = os.path.join(tmp, "game")
            info = extract_rom.extract(rom, game)
            self.assertTrue(info["header_crc_ok"])
            self.assertEqual(info["gamecode"], "TEST")
            with open(os.path.join(game, "nitrofs", "data", "hello.txt"), "rb") as f:
                self.assertEqual(f.read(), b"hello from nitrofs\n")

            subprocess.check_call([sys.executable, "-m", "tools.recomp", game], cwd=ROOT)
            cc = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
            if not cc:
                self.skipTest("no C compiler")
            gen = os.path.join(game, "gen", "arm9")
            srcs = [os.path.join(gen, f) for f in os.listdir(gen) if f.endswith(".c")]
            srcs += [os.path.join(ROOT, "runtime", "src", f) for f in os.listdir(os.path.join(ROOT, "runtime", "src"))]
            srcs.append(os.path.join(ROOT, "port", "pc", "main_pc.c"))
            exe = os.path.join(tmp, "nds_pc")
            subprocess.check_call([cc, "-O1", "-std=c11", "-Wall", "-Wno-unused-label", "-Wno-unused-variable",
                                   "-I", os.path.join(ROOT, "runtime", "include"), "-o", exe] + srcs)
            r = subprocess.run([exe, game], cwd=tmp)
            self.assertEqual(r.returncode, make_test_rom.EXPECTED_EXIT)
        finally:
            shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
