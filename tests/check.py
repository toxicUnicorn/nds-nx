"""Every check of the repository in one run, and whether all passed:

    python tests/check.py            the set for every change (about 4 minutes): ROM tests, every instruction,
                                     code changed in memory, fuzzing with the fixed seeds 1-4 and the kept cases,
                                     the tools' own tests, the compatibility list, the Rust tests
    python tests/check.py --full     before a release: fuzzing with seeds 5-32 as well, and seeds 1-4 again with the
                                     core's optimisations off

Needs what the checks need (Linux or WSL: g++, CMake, Ninja, core/bin/nds-core, cargo for the Rust part; a check
whose tool is missing fails, it is not left out). Whole games are checked elsewhere (tools/validate.py, with the
cartridges, which are not in the repository). Each check's last lines are shown when it fails; exit 1 if any did."""
import argparse
import os
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
JOBS = str(max(1, (os.cpu_count() or 2) - 2))


def checks(full):
    out = [
        ("ROM tests", [PY, "tests/roms.py"]),
        ("instructions", [PY, "tests/instructions.py"]),
        ("code changed in memory", [PY, "tests/code_changes.py"]),
        ("fuzzing, seeds 1-4", [PY, "tests/fuzz.py", "--seeds", "1-4", "--jobs", JOBS]),
        ("fuzzing, kept cases", [PY, "tests/fuzz.py", "--regressions"]),
        ("validate.py's verdicts", [PY, "tests/validate_status.py"]),
        ("switch_logs.py", [PY, "tests/switch_logs.py"]),
        ("sessions and repro.py", [PY, "tests/sessions.py"]),
        ("the Switch's renderer, without a GPU", [PY, "tests/display.py"]),
        ("compatibility list", [PY, "tools/compat.py", "--check"]),
    ]
    cargo = shutil.which("cargo") or os.path.expanduser("~/.cargo/bin/cargo")
    target = os.path.expanduser("~/.cache/nds-nx/ws-test")
    out += [("Rust: the core", [cargo, "test", "-p", "nds-core", "--target-dir", target]),
            ("Rust: nds-build", [cargo, "test", "-p", "nds-build", "--no-default-features", "--target-dir", target])]
    if full:
        out += [("fuzzing, seeds 5-32", [PY, "tests/fuzz.py", "--seeds", "5-32", "--jobs", JOBS]),
                ("fuzzing, optimisations off", [PY, "tests/fuzz.py", "--seeds", "1-4", "--off", "all", "--jobs", JOBS])]
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--full", action="store_true")
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")      # (a console that cannot show some check's letters)
    results = []
    for name, cmd in checks(a.full):
        t = time.time()
        print("== %s" % name, flush=True)
        try:
            r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, errors="replace")
            code, text = r.returncode, (r.stdout + r.stderr).strip()
        except OSError as e:
            code, text = 127, str(e)
        last = text.splitlines()[-1] if text else ""
        results.append((name, code == 0, time.time() - t))
        print("   %s  %.0f s  %s" % ("PASS" if code == 0 else "FAIL", time.time() - t, last[:150]), flush=True)
        if code != 0:
            print("\n".join("   | " + ln for ln in text.splitlines()[-15:]))
    bad = [n for n, ok, _ in results if not ok]
    print("\n%d of %d checks pass%s" % (len(results) - len(bad), len(results), "; failed: " + ", ".join(bad) if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
