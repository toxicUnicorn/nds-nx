"""tools/decomp.py on made-up lists: what each function's state is, and that nothing is lost.

    python3 tests/decomp.py

No cartridge, no decompilation's data and no recompiler is needed: two overlays at one address, a program, and the
lists of two sides are written here, with the state each function must get."""
import collections
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools")]
import decomp                                           # noqa: E402
from ndskit.recomp import discover                      # noqa: E402

BASE = 0x02100000
NOP, BX_LR, LDR = 0xE1A00000, 0xE12FFF1E, 0xE59F0000    # LDR: ldr r0, [pc]: the word two after it
count = failed = 0


def fact(what, ok):
    global count, failed
    count, failed = count + 1, failed + (not ok)
    if not ok:
        print("FAIL %s" % what)


def words(*w):
    return b"".join(x.to_bytes(4, "little") for x in w)


def go(op, at, to):
    return op | ((to - at - 8) >> 2) & 0xFFFFFF


def segment(overlay, base, data):
    s = decomp.Segment(overlay, base, data)
    return s, discover.Memory([discover.Segment(base, data)], 5)


def states(rows):
    return {at: state for state, _, at, _, _ in rows}


def compared():
    """An overlay with a function for each state, by offset: its code, ours, theirs, the state."""
    code = words(NOP, BX_LR,                            # 00 alike
                 LDR, BX_LR, 0x12345678,                # 08 its literal counted by them, not by us
                 NOP, BX_LR, 0,                         # 14 with the padding
                 NOP, BX_LR,                            # 20 Thumb for them
                 NOP, NOP, BX_LR,                       # 28 theirs goes on: other size
                 NOP, NOP, BX_LR,                       # 34 ours goes on
                 NOP, NOP, BX_LR,                       # 40 one of theirs, cut in two by ours at 44
                 NOP, BX_LR,                            # 4C theirs only
                 NOP, BX_LR,                            # 54 ours only
                 NOP, BX_LR)                            # 5C left to the interpreter
    A, T = False, True
    mine = {0x00: (A, 8), 0x08: (A, 8), 0x14: (A, 8), 0x20: (A, 8), 0x28: (A, 8), 0x34: (A, 12), 0x40: (A, 4), 0x44: (A, 8), 0x54: (A, 8)}
    their = {0x00: (A, 8), 0x08: (A, 12), 0x14: (A, 12), 0x20: (T, 8), 0x28: (A, 12), 0x34: (A, 8), 0x40: (A, 12), 0x4C: (A, 8), 0x5C: (A, 8)}
    want = {0x00: "same", 0x08: "same", 0x14: "same", 0x20: "other state", 0x28: "other size", 0x34: "other size", 0x40: "other size",
            0x44: "ours only", 0x4C: "theirs only", 0x54: "ours only", 0x5C: "theirs only"}
    why = {0x28: "not ours, at the end", 0x34: "ours goes on", 0x44: "in the middle of theirs", 0x4C: "in none of ours",
           0x54: "outside theirs", 0x5C: "left to the interpreter"}
    seg, memory = segment(5, BASE, code)
    keys = {BASE + a | t: [(BASE + a, BASE + a + n)] for a, (t, n) in mine.items()}
    lists = {BASE + a: f for a, f in their.items()}
    rows = decomp.compare(seg, memory, keys, {BASE + 0x5C}, lists)
    for at, state in want.items():
        fact("%02X is %s and not %s" % (at, state, states(rows).get(BASE + at)), states(rows).get(BASE + at) == state)
    for at, text in why.items():
        said = next(r[1] for r in rows if r[2] == BASE + at)
        fact("%02X: %r says why: %s" % (at, said, text), decomp.kind(said) == text)
    fact("every function has one state", len(rows) == len(want))
    # one record changed: that one alone gets another state
    for at in (0x00, 0x08, 0x14):
        now = states(decomp.compare(seg, memory, keys, {BASE + 0x5C}, {**lists, BASE + at: (T, lists[BASE + at][1])}))
        fact("%02X in the other state is seen, and it alone" % at, now == {**states(rows), BASE + at: "other state"})
    # the switch's table in Thumb: add pc, r1; two halfwords; the cases
    code = b"".join(x.to_bytes(2, "little") for x in (0x448F, 0x0002, 0x0002, 0x4770))
    seg, memory = segment(None, BASE, code)
    ours = {BASE | 1: [(BASE, BASE + 2), (BASE + 6, BASE + 8)]}
    fact("a switch's table is no difference", states(decomp.compare(seg, memory, ours, set(), {BASE: (T, 8)})) == {BASE: "same"})
    code = b"\x01\x30" + code[2:]
    seg, memory = segment(None, BASE, code)
    fact("the same with no switch before it is one", states(decomp.compare(seg, memory, ours, set(), {BASE: (T, 8)})) == {BASE: "other size"})


def reached():
    """Where branches and calls go: the overlay at BASE, the program at 02000000."""
    BL, B = 0xEB000000, 0xEA000000
    own, _ = segment(None, 0x02000000, words(NOP, BX_LR, NOP, NOP, BX_LR, 0x1234))
    code = words(go(BL, BASE, 0x02000000), go(BL, BASE + 4, 0x0200000C), go(BL, BASE + 8, BASE + 0x1C), go(BL, BASE + 0xC, 0x03000000),
                 go(B, BASE + 0x10, BASE + 0x14), go(B, BASE + 0x14, BASE + 0x20), go(BL, BASE + 0x18, 0x02000014),
                 NOP, BX_LR)
    seg, memory = segment(1, BASE, code)
    goes, none = [], []
    main = decomp.compare(own, discover.Memory([discover.Segment(own.base, own.data)], 5), {own.base: [(own.base, own.base + 8)]}, set(),
                          {own.base: (False, 8), own.base + 8: (False, 12)}, none)
    rows = decomp.compare(seg, memory, {BASE: [(BASE, BASE + 0x1C)]}, set(), {BASE: (False, 0x1C), BASE + 0x1C: (False, 8)}, goes)
    out, away = decomp.targets(decomp.Where(seg, rows), [decomp.Where(own, main)], goes)
    got = {at - BASE: (call, what, belongs) for at, call, _, what, belongs in out}
    fact("the places reached: %s" % got, got == {
        0x04: (True, "into the middle of theirs", "theirs only"), 0x08: (True, "to none of ours", "theirs only"),
        0x14: (False, "into the middle of theirs", "theirs only"), 0x18: (True, "to none of theirs", "unexplained")})
    fact("one goes to neither", away == 1)


def adapters():
    """Both forms, the same three modules; and no data at all."""
    with tempfile.TemporaryDirectory() as d:
        rows = [("main", 0x02000000, 8, "A"), ("main", 0x02000009 - 1, 6, "T"), ("ov000", BASE, 12, "A"), ("ov012", BASE, 4, "T")]
        os.makedirs(os.path.join(d, "one"))
        with open(os.path.join(d, "one", "functions.tsv"), "w") as f:
            f.write("".join("%s\t%08X\t%d\t%s\n" % r for r in rows))
        text = collections.defaultdict(str)
        for m, at, n, s in rows:
            text[m] += "a_name kind:function(%s,size=0x%x) addr:0x%08x\n" % ("arm" if s == "A" else "thumb", n, at)
        text["main"] += "some_data kind:data(any) addr:0x02000020\n"
        for m, t in text.items():
            top = os.path.join(d, "two", *([] if m == "main" else ["overlays", m]))
            os.makedirs(top, exist_ok=True)
            with open(os.path.join(top, "symbols.txt"), "w") as f:
                f.write(t)
        a, b = decomp.replumbed(os.path.join(d, "one")), decomp.dsd(os.path.join(d, "two"))
        want = {"main": {0x02000000: (False, 8), 0x02000008: (True, 6)}, 0: {BASE: (False, 12)}, 12: {BASE: (True, 4)}}
        fact("replumbed's form: %s" % a, a == want)
        fact("dsd's form: %s" % b, b == want)
        empty = os.path.join(d, "empty")
        os.makedirs(empty)
        for what, args in (("no folder is named", ["dsd"]), ("it is not there", ["dsd", os.path.join(d, "nothing")]),
                           ("nothing is in it, dsd", ["dsd", empty]), ("nothing is in it, replumbed", ["replumbed", empty])):
            p = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "decomp.py"), __file__, *args], capture_output=True, text=True)
            fact("skipped, with a code of its own: %s" % what, p.returncode == 4 and p.stdout.startswith("skipped"))


def baseline():
    """What a report is held to: the same cartridge and list only; fewer alike or more of another state is worse."""
    was = {"A": {"rom_sha1": "r", "list_sha256": "l", "revision": "0123456789abcdef", "states": dict(zip(decomp.STATES, (100, 0, 3, 5, 7, 0)))}}

    def now(code="A", rom="r", facts="l", **states):
        got = dict(was["A"]["states"], **{k.replace("_", " "): v for k, v in states.items()})
        return decomp.worse({"code": code, "rom_sha1": rom, "states": got}, facts, was)
    fact("the same", now() == ("as the baseline", False))
    fact("one fewer alike", now(same=99) == ("WORSE than the baseline: same 99, was 100", True))
    fact("one more of ours only, though more are alike", now(same=101, ours_only=8)[1])
    for state in decomp.STATES[1:]:
        fact("one more: %s" % state, now(**{state.replace(" ", "_"): was["A"]["states"][state] + 1})[1])
    fact("better is no fault", now(same=101, theirs_only=4) == ("better than the baseline (--keep writes it)", False))
    for what, args in (("another game", {"code": "B"}), ("another cartridge", {"rom": "x"}), ("another list", {"facts": "x"})):
        said, bad = now(same=1, **args)
        fact("%s is not judged, and it says so" % what, not bad and ("no baseline" in said or "not compared" in said))
    with open(decomp.BASELINE, encoding="utf-8") as f:
        for code, b in json.load(f).items():
            fact("the baseline kept for %s: its source, and it adds up" % code,
                 b["source"].startswith("https://") and len(b["revision"]) == 40 and set(b["states"]) == set(decomp.STATES)
                 and b["theirs"] == sum(b["states"].values()) - b["states"]["ours only"])


compared()
reached()
adapters()
baseline()
print("cases: %d run, %d failed, 0 skipped" % (count, failed))
sys.exit(failed != 0)
