"""No thread_local in what runs on the Switch: neither in the sources nor in the machine code.

libnx keeps a thread's pointer in a place of its own, which devkitPro's GCC asks for by a call (-mtp=soft). Arm's GCC,
which `nds-nx toolchain` fetches on Windows, has no such option: it reads TPIDR_EL0, which is 0 there, and the first
thread_local variable of a game was a write to address 10h (1.0.3: every game built with it crashed as it started).

    python tests/tls.py               the sources, then every file of the runtime and of the Switch's side compiled at
                                      -O1, -O2 and -O3 by the Switch's compiler that is here (tools/build.py finds it)
    python tests/tls.py --must        ... and a failure when there is no such compiler (left out otherwise: "incomplete")
    python tests/tls.py --built FILE...    built games (.elf or .nro): their code reads TPIDR_EL0 nowhere

Exit 1 if something is not as expected.
"""
import argparse
import concurrent.futures
import os
import re
import struct
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import build                                            # noqa: E402

FOLDERS = ("ndskit/runtime", "platform/switch")
# (std::call_once keeps what it calls in thread_local variables of the library, written from its header)
WORDS = re.compile(r"\b(thread_local|__thread|_Thread_local|call_once)\b")
MRS, TPIDR_EL0 = 0xFFFFFFE0, 0xD53BD040                 # mrs xN, tpidr_el0: N in the lowest five bits


def words(text):
    """The lines of C++ that have one of WORDS outside a comment."""
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m[0].count("\n"), text, flags=re.S)
    return [k for k, ln in enumerate(text.split("\n"), 1) if WORDS.search(ln.split("//")[0])]


def sections(data):
    """The parts of an .elf (an object, a program) or an .nro that hold instructions."""
    if data[:4] == b"\x7fELF":
        at, size, n = struct.unpack_from("<Q", data, 0x28)[0], *struct.unpack_from("<HH", data, 0x3A)
        heads = [struct.unpack_from("<IIQQQQ", data, at + k * size) for k in range(n)]
        found = [data[h[4]:h[4] + h[5]] for h in heads if h[1] == 1 and h[2] & 4]        # SHT_PROGBITS, SHF_EXECINSTR
    elif data[0x10:0x14] == b"NRO0":
        start, size = struct.unpack_from("<II", data, 0x20)
        found = [data[start:start + size]]
    else:
        raise ValueError("neither an .elf nor an .nro")
    if not sum(map(len, found)):
        raise ValueError("no code in it")
    return found


def reads(data):
    """How many instructions read TPIDR_EL0."""
    n = 0
    for code in sections(data):
        at = code.find(b"\xd0\x3b\xd5")
        while at >= 0:
            n += at % 4 == 1 and struct.unpack_from("<I", code, at - 1)[0] & MRS == TPIDR_EL0
            at = code.find(b"\xd0\x3b\xd5", at + 1)
    return n


def compiled(cc, src, opt, tmp):
    """The object of a source, as build.py compiles the runtime; an error is the compiler's words."""
    obj = os.path.join(tmp, "%s%s.o" % (os.path.basename(src), opt))
    p = subprocess.run([cc["gxx"], *cc["compile"], "-ffunction-sections", "-fdata-sections", "-D__SWITCH__", "-DNDEBUG", "-DNDS_NO_DEBUG",
                        "-std=gnu++20", "-I" + os.path.join(ROOT, "ndskit", "runtime"), "-I" + os.path.join(ROOT, "platform", "switch"), "-fPIE", opt,
                        "-c", src, "-o", obj], capture_output=True, text=True, errors="replace")
    if p.returncode:
        raise RuntimeError("%s %s: %s" % (os.path.basename(src), opt, p.stderr.strip()[-600:]))
    with open(obj, "rb") as f:
        return f.read()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--must", action="store_true")
    ap.add_argument("--built", nargs="+", metavar="FILE")
    a = ap.parse_args()
    ran, bad, incomplete = 0, [], 0

    def check(what, ok, why=""):
        nonlocal ran
        ran += 1
        if not ok:
            bad.append(what)
            print("%s: %s" % (what, why))

    if a.built:
        for p in a.built:
            with open(p, "rb") as f:
                n = reads(f.read())
            check(os.path.basename(p), n == 0, "%d reads of TPIDR_EL0" % n)
    else:
        check("a word in the code is seen", words("int a;\nstatic thread_local int b;") == [2])
        check("one in a comment is not", words("// thread_local\n/* __thread\n */ int a;") == [])
        for folder in FOLDERS:
            for d, _, names in os.walk(os.path.join(ROOT, folder)):
                for name in sorted(names):
                    if name.endswith((".cpp", ".h", ".c", ".hpp")):
                        with open(os.path.join(d, name), encoding="utf-8", errors="replace") as f:
                            at = words(f.read())
                        check("%s/%s" % (folder, name), not at, "thread_local at line %s" % ", ".join(map(str, at)))
        cc = build.compiler()
        if not cc and a.must:
            check("the Switch's compiler", False, "it is not here (nds-nx toolchain)")
        elif not cc:
            incomplete = 1
            print("no compiler for the Switch here: the machine code is not looked at")
        else:
            print("the compiler: %s" % {"arm": "Arm's GCC with devkitPro's libraries", "devkitpro": "devkitPro's"}[cc["kind"]])
            sources = [os.path.join(ROOT, "ndskit", "runtime", s + ".cpp") for s in build.RUNTIME] + \
                [os.path.join(ROOT, "platform", "switch", s + ".cpp") for s in build.PLATFORM]
            with tempfile.TemporaryDirectory(prefix="nds-nx-tls-") as tmp:
                # what the check has to see: the same scratch as gpu2d.cpp had, by the compiler that goes wrong
                probe = os.path.join(tmp, "probe.cpp")
                with open(probe, "w") as f:
                    f.write("struct S { int e; const void* j; int a[64]; };\nint use(S&);\n"
                            "int draw(int e, const void* j) { thread_local S s[2]; s[e].e = e; s[e].j = j; return use(s[e]); }\n")
                n = reads(compiled(cc, probe, "-O2", tmp))
                check("a thread_local variable", (n > 0) == (cc["kind"] == "arm"), "%d reads of TPIDR_EL0 with this compiler" % n)
                todo = [(s, o) for s in sources for o in ("-O1", "-O2", "-O3")]
                with concurrent.futures.ThreadPoolExecutor(max(1, min(8, os.cpu_count() or 1))) as ex:
                    for (s, o), data in zip(todo, ex.map(lambda x: compiled(cc, *x, tmp), todo)):
                        n = reads(data)
                        check("%s %s" % (os.path.basename(s), o), n == 0, "%d reads of TPIDR_EL0" % n)
    print("cases: %d run, %d failed%s" % (ran, len(bad), ", %d incomplete" % incomplete if incomplete else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
