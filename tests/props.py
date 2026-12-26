"""The properties of the Rust half (core/src/prop.rs): rules tried on many made inputs.

    python tests/props.py [--seeds 1] [--times 1]    every property of the list below, with these seeds, that many
                                                     times as many inputs each; and prop.rs's own rules from outside
    python tests/props.py --case FILE                one input again: the file a failure names

Needs cargo. The same properties run in `cargo test` with seed 1; here each of them has to have run (one renamed, or
that tried nothing, is a failure), on one thread and on eight, with the same inputs. A failure says its input, made
small, and the command that tries it again. To keep an input for good, copy its file into tests/regressions/: every
run tries it from then on."""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEPT = os.path.join(ROOT, "tests", "regressions")
# those that must run
PROPERTIES = {
    "nds-core": ["blz_gives_back_what_was_packed", "blz_answers_for_any_bytes", "changed_tables_are_read_within_the_file",
                 "memory_reads_as_the_simple_search_does", "marks_are_a_dictionary", "crc32_is_the_bit_by_bit_one",
                 "parallel_does_each_job_once_in_its_place"],
    "nds-build": ["a_romfs_read_back_is_what_was_put_in", "a_nacp_cuts_a_title_between_letters", "any_order_of_changes_compiles_what_the_model_says"],
}
FALSE = "no_number_above_100"                           # (prop_tests.rs: false on purpose, and ignored)
DONE = re.compile(r"^property (\w+): made (\d+), tried (\d+), dropped (\d+), kept (\d+), their sum ([0-9a-f]{16})$", re.M)
BAD, RAN = [], []


def check(what, got, want):
    RAN.append(what)
    if got != want:
        BAD.append("%s: %r, not %r" % (what, got, want))


def cargo(crate, names, threads=8, ignored=False, **env):
    """(exit code, output) of the tests of these names."""
    exe = shutil.which("cargo") or os.path.expanduser("~/.cargo/bin/cargo")
    target = os.environ.get("CARGO_TARGET_DIR") or os.path.expanduser("~/.cache/nds-nx/ws-test")
    features = ["--no-default-features"] if crate == "nds-build" else []
    r = subprocess.run([exe, "test", "-q", "-p", crate, *features, "--lib", "--target-dir", target, "--", *names, "--test-threads", str(threads),
                        *(["--ignored"] if ignored else [])],
                       cwd=ROOT, env=dict({k: v for k, v in os.environ.items() if not k.startswith("NDS_PROP_")}, **env), capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def named(path):
    """The property a kept case is of."""
    try:
        with open(path, encoding="utf-8") as f:
            return f.readline().rstrip("\n").removeprefix("property ")
    except (OSError, UnicodeDecodeError) as e:
        sys.exit("%s: not a kept case: %s" % (path, e))


def case(path):
    name = named(path)
    crate = next((c for c, names in PROPERTIES.items() if name in names), "nds-core" if name == FALSE else None)
    if not crate:
        sys.exit("%s: not a kept case of a property there is (%s)" % (path, name))
    code, text = cargo(crate, [name], ignored=name == FALSE, NDS_PROP_CASE=os.path.abspath(path))
    said = re.search(r"^(property .*? does not hold\nwhy: .*\n(?:row.*\n)*|.*: not a kept case.*|.*: no input for this property)", text, re.M)
    if code == 0 and "1 passed" not in text:
        code, said = 1, None
    print(said[1].rstrip() if said else "holds now" if code == 0 else text[-3000:])
    return int(code != 0)


def rules(tmp):
    """What prop.rs promises that only a process of its own shows, on the property that is false."""
    def false(seed):
        code, text = cargo("nds-core", [FALSE], ignored=True, NDS_PROP_OUT=tmp, NDS_PROP_SEED=str(seed))
        return code != 0, re.findall(r"^property %s: seed (\d+)" % FALSE, text, re.M)[:1], re.search(r"^why: .*\n(?:row.*\n)*", text, re.M), \
            re.search(r"^again: python (tests/props.py --case) (.*)$", text, re.M)
    failed, seed, small, again = false(7)
    check("a false property fails, its seed said, its input made small", (failed, seed, small and small[0]), (True, ["7"], "why: 101 is above 100\nrow 101\n"))
    if not again:
        return check("it says how to try it again", None, "a command")
    for what in ("the command it gives", "... with the file of another version of the generator"):
        r = subprocess.run([sys.executable, *again[1].split(), again[2]], cwd=ROOT, capture_output=True, text=True)
        check(what, (r.returncode, r.stdout), (1, "property %s does not hold\nwhy: 101 is above 100\nrow 101\n" % FALSE))
        with open(again[2], encoding="utf-8") as f:
            text = f.read()
        with open(again[2], "w", encoding="utf-8", newline="\n") as f:
            f.write(re.sub(r"^generator \d+$", "generator 999", text, flags=re.M))
    with open(again[2], "w", encoding="utf-8", newline="\n") as f:
        f.write("property %s\nrow 1\nend\n" % FALSE)
    r = subprocess.run([sys.executable, *again[1].split(), again[2]], cwd=ROOT, capture_output=True, text=True)
    check("an input it holds for", (r.returncode, r.stdout), (0, "holds now\n"))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seeds", default="1", help="1, or 33-64")
    ap.add_argument("--times", type=int, default=1)
    ap.add_argument("--case")
    a = ap.parse_args()
    if a.case:
        return case(a.case)
    lo, _, hi = a.seeds.partition("-")
    seeds = range(int(lo), int(hi or lo) + 1)
    kept = sorted(p for p in (os.listdir(KEPT) if os.path.isdir(KEPT) else []) if p.startswith("prop-"))
    for p in kept:                                      # (a kept case of a property that is gone would never be tried)
        check("%s is of a property there is" % p, any(p.startswith("prop-%s." % n) and named(os.path.join(KEPT, p)) == n for x in PROPERTIES.values() for n in x), True)
    tried = dropped = 0
    for seed in seeds:
        for crate, names in PROPERTIES.items():
            def run(threads):
                code, text = cargo(crate, names, threads, NDS_PROP_SEED=str(seed), NDS_PROP_TIMES=str(a.times))
                found = {m[0]: tuple(m[1:]) for m in DONE.findall(text)}
                if code:                                # (what failed, whole: its input and the command)
                    print(text[-6000:])
                return code, found
            code, found = run(8)
            check("%s, seed %d: exit code" % (crate, seed), code, 0)
            check("%s, seed %d: those that tried something" % (crate, seed), sorted(n for n, x in found.items() if int(x[1])), sorted(names))
            if seed == seeds[0]:
                check("%s, seed %d: on one thread, the same inputs" % (crate, seed), run(1), (code, found))
            for n, x in sorted(found.items()):
                tried, dropped = tried + int(x[1]) + int(x[3]), dropped + int(x[2])
                print("seed %d %-52s made %6s, tried %6s, dropped %5s, kept %s, %s" % (seed, n, *x))
    with tempfile.TemporaryDirectory(prefix="nds-nx-props-") as tmp:
        rules(tmp)
    print("%d inputs tried, %d dropped, %d kept cases" % (tried, dropped, len(kept)))
    print("cases: %d run, %d failed" % (tried + len(RAN) if tried else 0, len(BAD)))
    print("\n".join(BAD) if BAD else "every property holds")
    return int(bool(BAD))


if __name__ == "__main__":
    sys.exit(main())
