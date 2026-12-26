"""Every form of every instruction, recompiled by the core and run: python tests/instructions.py [DIR]

Needs g++ and core/bin/nds-core (Linux or WSL). ndskit writes the programs and what each must leave (its own
model of the CPUs says so); the core recompiles them; ndskit/runtime/selftest.cpp runs them, recompiled and
interpreted, and compares registers, flags and memory."""
import concurrent.futures
import glob
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import build                                            # noqa: E402


def main():
    out = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="nds-nx-instructions-")
    core = build.core() or sys.exit("the recompiler is not built: bash core/build.sh")
    made, code, objs = (os.path.join(out, x) for x in ("ndskit", "core", "obj"))
    os.makedirs(objs, exist_ok=True)
    jobs = max(1, (os.cpu_count() or 2) // 2)
    subprocess.run([sys.executable, "-m", "ndskit.recomp", "--optest", "--out", made, "--jobs", str(jobs)], cwd=ROOT, check=True,
                   stdout=subprocess.DEVNULL)
    what = []
    for cpu in ("9", "7"):
        t = os.path.join(made, "selftest", "optest" + cpu)
        with open(t + ".txt") as f:
            what.append("OPTEST%s=%s.bin@2000000:%s+%s" % (cpu, t, cpu, ",".join(x.split()[1] for x in f if x.startswith("func "))))
    subprocess.run([core, "recompile", *what, "--out", code, "--coverage", os.path.join(code, "coverage.txt")], check=True,
                   stdout=subprocess.DEVNULL)
    rt = os.path.join(ROOT, "ndskit", "runtime")

    def compiled(src):
        o = os.path.join(objs, os.path.basename(src)[:-4] + ".o")
        subprocess.run(["g++", "-std=c++20", "-O2" if src.startswith(rt) else "-O0", "-w", "-I" + rt, "-c", src, "-o", o], check=True)
        return o
    srcs = glob.glob(os.path.join(code, "*.cpp")) + [os.path.join(rt, x + ".cpp") for x in ("core", "interp", "selftest", "services_stub")]
    exe = os.path.join(out, "selftest")
    with concurrent.futures.ThreadPoolExecutor(jobs) as ex:
        subprocess.run(["g++", *ex.map(compiled, srcs), "-o", exe], check=True)
        runs = [("ARM%s %s" % (cpu, "interpreted" if way else "recompiled"),
                 ex.submit(subprocess.run, [exe, *way, os.path.join(made, "selftest", "optest%s.txt" % cpu)], capture_output=True, text=True))
                for cpu in ("9", "7") for way in ([], ["--interp"])]
        bad = ran = failed = 0
        for name, r in runs:
            r = r.result()
            bad += r.returncode != 0
            print("%s: %s" % (name, ((r.stdout + r.stderr).strip().splitlines() or ["exit code %d" % r.returncode])[-1]))
            n = re.findall(r"(\d+) vectors, (\d+) failures", r.stdout)
            if len(n) != 1 or not int(n[0][0]):         # (one part that ran nothing does not hide behind the others)
                print("%s: no vector was run" % name)
                bad += 1
            ran += sum(int(v) for v, _ in n)
            failed += sum(int(f) for _, f in n)
        print("cases: %d run, %d failed (vectors)" % (ran, failed))
    sys.exit(bad != 0)


if __name__ == "__main__":
    main()
