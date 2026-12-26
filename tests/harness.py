"""What the checks say of themselves: python tests/harness.py

Needs g++ and core/bin/nds-core. How tests/check.py counts cases and what it makes of a check that ran none, hangs
or crashes; the kept cases of the fuzzing (none, one, one broken on purpose); what tools/coverage.py says of one
cartridge alone; what tests/cover.py makes of two reports (made here: tests/cover.py itself is run apart); what
tests/ci.py lets out as an artifact, and when it stops a release."""
import contextlib
import copy
import io
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "tests"), os.path.join(ROOT, "tools")]
import build                                            # noqa: E402
import check as checks                                  # noqa: E402
import ci                                               # noqa: E402
import cover                                            # noqa: E402
import fuzz                                             # noqa: E402

BAD, RAN = [], []


def check(what, got, want):
    RAN.append(what)
    if got != want:
        BAD.append("%s: %r, not %r" % (what, got, want))


def counting():
    n = checks.cases
    check("a check's own count", n("x\ncases: 23 run, 1 failed, 18 incomplete (cartridges)\ny"), {"run": 23, "failed": 1, "skipped": 0, "incomplete": 18})
    check("cargo's", n("cases: 9 run\ntest result: ok. 33 passed; 0 failed; 1 ignored; 0 measured\ntest result: FAILED. 1 passed; 2 failed; 0 ignored;", cargo=True),
          {"run": 36, "failed": 2, "skipped": 1, "incomplete": 0})
    check("no count", n("all is well"), None)

    def state(code, name="x", limit=None):
        r = checks.one((name, name, [sys.executable, "-c", code]), limit)
        return r["state"], r["code"]
    check("cases run", state("print('cases: 1 run, 0 failed')"), ("PASS", 0))
    check("failures, and an exit code of 0", state("print('cases: 2 run, 1 failed')"), ("FAIL", 0))
    check("none run, where some must", state("print('cases: 0 run, 0 failed')"), ("ERROR", 0))
    check("none run, where there may be none", state("print('cases: 0 run, 0 failed')", "fuzz-kept"), ("EMPTY", 0))
    check("it does not say", state("print('fine')"), ("ERROR", 0))
    check("a crash after its count", state("import os; print('cases: 1 run, 0 failed', flush=True); os.abort()")[0], "ERROR")
    check("a hang, and of what it started", state("import subprocess, sys; subprocess.run([sys.executable, '-c', 'import time; time.sleep(60)'])", limit=0.5), ("ERROR", 124))
    check("a hang", state("import time; time.sleep(60)", limit=0.5), ("ERROR", 124))
    check("no such program", checks.one(("x", "x", ["/no/such/program"]), None)["state"], "ERROR")
    check("an exit code of 1, and no case that failed", state("import sys; print('cases: 3 run, 0 failed'); sys.exit(1)"), ("ERROR", 1))
    check("left out, and tests/known.json knows nothing of it", state("print('cases: 9 run, 0 failed, 1 skipped')"), ("FAIL", 0))

    def judged(incomplete, skipped, name="x", seeds=None):
        known = {"x": [{"incomplete": 4, "skipped": 2, "why": "-"}], "s": [{"incomplete": 0, "skipped": 3, "why": "-"}, {"incomplete": 9, "skipped": 3, "why": "-"}],
                 "new": {"incomplete, at most a seed on average": 3, "why": "-"}}
        return checks.judge(name, 0, {"run": 100, "failed": 0, "incomplete": incomplete, "skipped": skipped}, seeds, known)[0]
    check("as known: something was not compared", judged(4, 2), "PARTIAL")
    check("150 not compared where 4 are known", judged(150, 2), "FAIL")
    check("one fewer: the file is to say so", (judged(3, 2), judged(4, 1)), ("FAIL", "FAIL"))
    check("one more left out", judged(4, 3), "FAIL")
    check("with a tool and without it", (judged(0, 3, "s"), judged(9, 3, "s"), judged(5, 3, "s")), ("KNOWN", "PARTIAL", "FAIL"))
    check("new seeds: a limit for each", (judged(96, 0, "new", "33-64"), judged(97, 0, "new", "33-64"), judged(0, 0, "new", "33-64")), ("PARTIAL", "FAIL", "PASS"))
    check("... and for one, or some", (judged(3, 0, "new", "33"), judged(4, 0, "new", "33"), judged(9, 0, "new", "33,40-41"), judged(10, 0, "new", "33,40-41")),
          ("PARTIAL", "FAIL", "PARTIAL", "FAIL"))
    check("nothing left out", judged(0, 0, "another"), "PASS")
    names = {c[0] for c in checks.checks(True, None, "33-64")}
    check("tests/known.json names checks there are, each with its why", [k for k, v in checks.expected().items()
          if k not in names or not all(x["why"] for x in (v if isinstance(v, list) else [v]))], [])


def kept(tmp):
    """tests/regressions as it may be: not there, empty, with a case, with a case whose code is not what was kept."""
    def run(name):
        said = io.StringIO()
        out = os.path.join(tmp, "out-" + name)
        os.makedirs(out)
        with contextlib.redirect_stdout(said):
            bad = fuzz.regressions(out)
        n = checks.cases(said.getvalue())
        return bad, n["run"], n["failed"]
    fuzz.REGRESSIONS = os.path.join(tmp, "none")
    check("no tests/regressions", run("none"), (0, 0, 0))
    os.makedirs(fuzz.REGRESSIONS)
    check("an empty one", run("empty"), (0, 0, 0))
    code, funcs = fuzz.Gen(1, 9).program(12)
    d = os.path.join(tmp, "made")
    os.makedirs(d)
    calls = [fuzz.write(9, code, [f], 1, d, "h")[3] for f in funcs]     # (a random function may leave none to compare)

    def keep(func, code=code):
        key, label, bases, small = func
        with open(os.path.join(fuzz.REGRESSIONS, "fuzz-1-9-a.json"), "w") as f:
            json.dump({"seed": 1, "cpu": 9, "key": "%08X" % key, "label": label, "bases": bases, "small": small, "code": code.hex()}, f)
    keep((fuzz.BASE, "a loop without end", funcs[0][2], funcs[0][3]), b"\xFE\xFF\xFF\xEA")     # b .
    check("a case with no call to compare", run("nothing"), (1, 1, 1))
    keep(next(f for f, n in zip(funcs, calls) if n))
    check("a good case", run("good"), (0, 1, 0))
    # broken on purpose: armemu's answers are of one program, the recompiled one is another
    real = fuzz.write

    def wrong(cpu, code, funcs, seed, out, tag):
        made = real(cpu, code, funcs, seed, out, tag)
        txt = made[1][:-4] + ".txt"
        with open(txt) as f:
            lines = f.read().split("\n")
        k = next(k for k, x in enumerate(lines) if x.startswith("v "))
        words = lines[k].split()
        words[17] = "%08X" % (int(words[17], 16) ^ 1)   # (r0 as the first call leaves it)
        lines[k] = " ".join(words)
        with open(txt, "w") as f:
            f.write("\n".join(lines))
        return made
    fuzz.write = wrong
    try:
        check("a broken case", run("broken"), (1, 1, 1))
    finally:
        fuzz.write = real


def met(tmp):
    """One cartridge alone, timer_irq: what it touches is met, a DMA at VBlank is not."""
    subprocess.run([sys.executable, os.path.join(ROOT, "tests", "roms.py"), "timer_irq", "--out", tmp], check=True, stdout=subprocess.DEVNULL)
    tool = [sys.executable, os.path.join(ROOT, "tools", "coverage.py")]
    said = subprocess.run([*tool, tmp, "--all"], capture_output=True, text=True, check=True).stdout.split("\n")
    title = lambda t: next(k for k, x in enumerate(said) if x.startswith(t))     # noqa: E731

    def never(t):
        k = title(t) + 1
        while said[k].startswith("    never: "):
            yield said[k][11:]
            k += 1
    regs = " ".join(never("ARM9 I/O registers"))
    check("timer 0, IE, IF and IME are met", [x for x in ("04000100", "04000102", "04000208", "04000210", "04000214") if x in regs], [])
    check("a DMA register is not", "040000B0" in regs, True)
    check("a DMA at VBlank is not", "mode 1" in list(never("ARM9 DMA start modes")), True)
    check("timer 0's interrupt", said[title("ARM9 interrupts raised")].split()[3:], ["3"])
    forms = [f for f in subprocess.run([build.core(), "forms"], capture_output=True, text=True, check=True).stdout.split("\n") if f]
    for kind, name in (("arm ", "ARM"), ("thumb ", "Thumb")):
        have = int(said[title(name + " instruction forms")].split("(")[1].split()[0])
        check(name + " forms met and never met: all there are", have + len(list(never(name + " instruction forms"))), sum(f.startswith(kind) for f in forms))
    with tempfile.TemporaryDirectory() as empty:
        r = subprocess.run([*tool, tmp, empty], capture_output=True, text=True)
        check("a folder with nothing measured", (r.returncode, "nothing measured there" in r.stderr), (1, True))


def returned():
    """A call that ends anywhere but at its return address is not compared: code that writes a random FFFFFFF1 over
    that address goes on there in Thumb (found by seed 136 of the nightly fuzzing)."""
    st = fuzz.st
    code = b"".join(h.to_bytes(2, "little") for h in (0xB500, 0x9100, 0xBC08, 0x469E, 0x4770, 0x46C0))
    # push {lr}; str r1, [sp]; pop {r3}; mov lr, r3; bx lr
    for cpu in (9, 7):
        for r1, n in ((0xFFFFFFF0, 1), (0xFFFFFFF1, 0)):
            mem = st.new_memory(cpu, [(code, fuzz.BASE)])
            state = [0, r1] + [0] * 11 + [st.STACK_TOP, st.SENTINEL, 0x1F]
            check("ARM%d: a call that goes to %08X, compared" % (cpu, r1), st.record(mem, cpu, fuzz.BASE | 1, "x", [state], {})[1], n)
    # push {lr}; pop {pc}: on the ARM7 it returns in Thumb, to the right address
    mem = st.new_memory(7, [(b"\x00\xB5\x00\xBD", fuzz.BASE)])
    lines, n = st.record(mem, 7, fuzz.BASE | 1, "x", [[0] * 13 + [st.STACK_TOP, st.SENTINEL, 0x1F]], {})
    check("ARM7: pop {pc} into the return address, compared, and still in Thumb", (n, lines[1].split()[-1]), (1, "0000003F"))


def reports():
    def f(ran, missed, **more):
        return {"language": "python", "lines": len(cover.numbers(ran) | cover.numbers(missed)), "covered": len(cover.numbers(ran)), "ran": ran, "missed": missed, **more}
    a = {"complete": True, "versions": {"gcc": "13"}, "seeds": "1-4", "files": {"all.py": f("1-9", ""), "some.py": f("1-4 8", "5-7"), "none.py": f("", "1-3")}}
    check("a report and itself", cover.compare(a, a), (0, ["no difference"]))
    b = copy.deepcopy(a)
    b["files"]["all.py"] = f("1-3 5-9", "4")
    b["files"]["other.py"] = b["files"].pop("some.py")
    b["files"]["new.py"] = f("1", "2")
    check("a line lost, a file renamed, one added", cover.compare(a, b),
          (1, ["renamed: some.py -> other.py", "new: new.py (1 of 2 lines run)", "all.py: no longer run: 4"]))
    check("the other way round", cover.compare(b, a)[1], ["no longer there: new.py", "renamed: other.py -> some.py", "all.py: run now: 4"])
    for k, v in (("versions", {"gcc": "14"}), ("seeds", "1-8"), ("complete", False)):
        check("reports that differ in " + k, cover.compare(a, dict(a, **{k: v}))[0], None)
    with tempfile.TemporaryDirectory() as d:            # somebody's folder, with a "work" in it
        os.makedirs(os.path.join(d, "work"))
        try:
            cover.measure(d, False, 1)
        except SystemExit:
            pass
        check("a folder that is not the tool's is not emptied", os.listdir(d), ["work"])
    check("spans", (cover.spans([1, 2, 3, 7]), cover.numbers("1-3 7"), cover.spans([])), ("1-3 7", {1, 2, 3, 7}, ""))


def artifacts(tmp):
    def stops(f, *args):
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                f(*args)
        except SystemExit as e:
            return str(e.code)
        return None

    def put(path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
    base = os.path.join(tmp, "base")
    put(os.path.join(base, "checks.json"), b'[{"command": "python tests/roms.py --out /home/runner/work/_temp/x"}]')
    put(os.path.join(base, "fuzz-new", "failures.txt"), b"seed 65: FAIL\n")
    put(os.path.join(base, "roms", "timer_irq.nds"), b"a cartridge made here")
    up = os.path.join(tmp, "up")
    check("the files of the kind, and their sums", (stops(ci.artifact, "checks", up, base), sorted(os.listdir(up))),
          (None, ["SHA256SUMS", "checks.json", "fuzz-new-failures.txt"]))
    check("as they were made", stops(ci.sums, up), None)
    put(os.path.join(up, "checks.json"), b"[]")
    check("one changed since", stops(ci.sums, up), "not as SHA256SUMS has them: checks.json")
    put(os.path.join(up, "more.txt"), b"")
    check("one more", stops(ci.sums, up), "not as SHA256SUMS has them: checks.json, more.txt")
    check("a folder in use", "is not empty" in (stops(ci.artifact, "checks", up, base) or ""), True)
    cartridge = bytearray(0x200)
    cartridge[0x15C:0x15E] = b"\x56\xCF"
    for k, (what, data) in enumerate((
            ("a path of Linux", b"see /home/" + b"someone/games"), ("a path of Windows", b"C:\\Users\\" + b"Someone\\x"), ("... in JSON", b'"C:\\\\Users\\\\' + b'Someone"'),
            ("a zip", b"PK\3\4..."), ("a gzip", b"\x1f\x8b..."), ("a tar", b"\0" * 257 + b"ustar"), ("a cartridge under another name", bytes(cartridge)),
            ("an NRO", b"\0" * 16 + b"NRO0"), ("an ELF", b"\x7fELF"))):
        d = os.path.join(tmp, "bad%d" % k)
        put(os.path.join(d, "checks.json"), data)
        check(what + ": no artifact", ((stops(ci.artifact, "checks", d + "-up", d) or "")[:13], os.listdir(d + "-up")), ("no artifact: ", []))
    for name in ("x.nds", "x.nro", "x.SAV"):
        put(os.path.join(tmp, name), b"")
        check(name, ci.wrong(os.path.join(tmp, name)) is not None, True)
    check("nothing to upload", stops(ci.artifact, "checks", os.path.join(tmp, "none-up"), os.path.join(tmp, "none")), "no artifact: none of its files is there")
    root = os.path.join(tmp, "root")
    files = {"crates/nds-nx/Cargo.toml": 'version = "1.2.3"', "crates/nds-build/Cargo.toml": 'version = "1.2.3"', "tools/build.py": 'VERSION = "1.2.3"',
             "Cargo.lock": 'name = "nds-nx"\nversion = "1.2.3"', "CHANGELOG.md": "# Changes\n\n## 1.2.3 (today)"}
    for p, text in files.items():
        put(os.path.join(root, p), text.encode())
    check("one version", stops(ci.version, root), None)
    for p in ("core/src/a.rs", "core/src/b/c.rs", "core/Cargo.toml", "Cargo.toml"):
        put(os.path.join(root, p), b"1\n2\n")
    put(os.path.join(root, "core/bin/nds-core"), b"one")
    said = [ci.old_core(root) is None]
    ci.mark(root)
    said.append(ci.old_core(root) is None)
    put(os.path.join(root, "core/src/a.rs"), b"1\r\n2\r\n")
    said.append(ci.old_core(root) is None)
    put(os.path.join(root, "core/src/b/c.rs"), b"1\n3\n")
    said.append(ci.old_core(root) is None)
    ci.mark(root)
    put(os.path.join(root, "core/bin/nds-core"), b"another")
    said.append(ci.old_core(root) is None)
    check("the recompiler: no mark, marked, other ends of lines, sources changed since, another program put there", said, [False, True, True, False, False])

    def speed(code, *states):
        path = os.path.join(tmp, "speed.json")
        with open(path, "w") as f:
            json.dump({"programs": [{"name": "p%d" % k, "comparison": {"state": s, "why": "w", "verdict": v, "change": 9.0}} for k, (s, v) in enumerate(states)]}, f)
        said, red = io.StringIO(), False
        with contextlib.redirect_stdout(said):
            try:
                ci.speed(str(code), path)
            except SystemExit:
                red = True
        return red, said.getvalue().count("::warning"), said.getvalue().count("::error")
    fine, slow, other, none = ("comparable", "within the spread"), ("comparable", "slower"), ("behaviour differs", None), ("invalid", None)
    check("speed: measured", speed(0, fine, fine), (False, 0, 0))
    check("speed: slower is a warning", speed(0, fine, slow), (False, 1, 0))
    check("speed: not the same work is a warning of its own", speed(4, fine, other), (False, 1, 0))
    check("speed: no measurement is red, whatever the others say", speed(3, none, slow, other), (True, 2, 1))
    check("speed: an exit code the report does not bear out", (speed(1, fine)[0], speed(0, none)[0], speed(0, other)[0], speed(0)[0]), (True,) * 4)
    check("speed: no report", stops(ci.speed, "3", os.path.join(tmp, "no such file")) is not None, True)
    put(os.path.join(root, "tools", "build.py"), b'VERSION = "1.2.4"')
    check("two versions", (stops(ci.version, root) or "")[:15], "not one version")
    check("the seeds of the nights", [checks.new_seeds(n) for n in (1, 2, 1)], ["33-64", "65-96", "33-64"])


def main():
    counting()
    returned()
    reports()
    with tempfile.TemporaryDirectory(prefix="nds-nx-harness-") as tmp:
        for name, f in (("kept", kept), ("met", met), ("artifacts", artifacts)):
            d = os.path.join(tmp, name)
            os.makedirs(d)
            f(d)
    print("cases: %d run, %d failed" % (len(RAN), len(BAD)))
    print("\n".join(BAD) if BAD else "the checks themselves: as they should be")
    return bool(BAD)


if __name__ == "__main__":
    sys.exit(main())
