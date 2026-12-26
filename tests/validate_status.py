"""What tools/validate.py makes of its runs (recompiled, interpreted, checked, and threaded: the recompiled one
unless given), and where it keeps a game's files: python tests/validate_status.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import validate                                         # noqa: E402

N = {"functions": 5, "calls": 9, "alike": 8, "different": 0, "not_comparable": 1}


def run(code=0, frames=100, still=99, **more):
    return dict({"code": code, "frames": frames, "why": "", "last_change": still}, **more)


def main():
    ok, checked = run(), run(checked=N)
    differ = run(code=3, checked=dict(N, different=1))
    cases = [
        ([], ok, ok, checked),
        (["NATIVE_CRASH"], run(code=-11, frames=0), ok, checked),
        (["NATIVE_CRASH"], run(code=1), ok, checked),               # all the frames, and an error all the same
        (["NATIVE_CRASH"], run(frames=50), ok, checked),
        (["INTERPRETER_CRASH"], ok, run(code=-6, frames=0), checked),
        (["INTERPRETER_CRASH", "NATIVE_CRASH"], run(code=1, frames=0), run(code=1, frames=0), checked),
        (["CHECK_FAILED", "CHECK_INCOMPLETE"], ok, ok, run(code=-11, frames=0)),
        (["CHECK_INCOMPLETE"], ok, ok, run()),
        (["CHECK_INCOMPLETE"], ok, ok, run(checked=dict(N, alike=0))),
        (["SEMANTIC_MISMATCH"], ok, ok, differ),
        (["TIMEOUT"], ok, run(code="hangs", frames=0), checked),
        (["TIMEOUT", "CHECK_INCOMPLETE"], ok, ok, run(code="hangs", frames=0)),
        (["NO_PROGRESS"], run(still=10), ok, checked),
        (["SEMANTIC_MISMATCH", "NO_PROGRESS"], run(still=0), ok, differ),
        ([], run(picture="A", ram="B"), ok, checked, run(picture="A", ram="B")),
        (["THREAD_MISMATCH"], run(picture="A", ram="B"), ok, checked, run(picture="C", ram="B")),
        (["THREAD_MISMATCH"], run(picture="A", ram="B"), ok, checked, run(picture="A", ram="D")),
        (["NATIVE_CRASH"], ok, ok, checked, run(code=-11, frames=0)),
    ]
    bad = 0
    for want, *runs in cases:
        runs += runs[:1] if len(runs) == 3 else []
        got = [s for s, _ in validate.judge(dict(zip(validate.MODES, runs)), 100)]
        if got != want:
            bad += 1
            print("BAD  %s, not %s: %s" % (got, want, runs))
    codes = ("../x", "A/B\\", "", "\0\0\0\0", "ASMP")
    for code in codes:
        p = validate.place(code, "0123456789abcdef")
        if os.path.basename(p) != p or ".." in p or "\\" in p or not p.endswith("-0123456789ab"):
            bad += 1
            print("BAD  a folder: %r" % p)
    print("cases: %d run, %d failed" % (len(cases) + len(codes), bad))
    print("%d bad" % bad)
    return bad != 0


if __name__ == "__main__":
    sys.exit(main())
