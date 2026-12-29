"""Whether the checks notice a change of what the code does: mutants, small faults put into a copy of it.

    python3 tests/mutants.py trial              the tool itself, on a crate made here whose answers are known
    python3 tests/mutants.py list               the mutants of the core and of nds-build, counted; none is run
    python3 tests/mutants.py rust [MODULE ...]  each mutant of a module (MODULES below), first against cargo test,
                                                then, for the core, against the checks that run what it writes
      --second                                  the second stage alone, after a first one that was stopped
    python3 tests/mutants.py runtime            the runtime's and the checks' own (RUNTIME, CHECKS below);
                                                --part 2/4: the second of four shares, for as many machines

  --out DIR (~/.cache/nds-nx/mutants)   DIR/<what>.json, and .md to read; --jobs N

Linux or WSL, with what tests/check.py needs; cargo-mutants, at the version below, is fetched. A mutant may break the
very condition that guards a deletion, so nothing of them runs beside anyone's files: in namespaces of its own (unshare),
with no network, on a copy of the tree, /home, /mnt, /media and /tmp empty, HOME and the rest temporary.

  killed       a check failed because of it             unviable    it does not compile: not in the share killed
  missed       every check given to it passed           equivalent  missed, and what it does is the same: said why
  timeout      looked at by hand, not counted as killed

The program each check of the second stage really called is known by its SHA-256. Without a green run of the unchanged copy there is no result; nor when a module has no mutant at all.
There is no threshold."""
import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.expanduser("~/.cache/nds-nx/mutants")
VERSION = "27.1.0"
URL = "https://github.com/sourcefrog/cargo-mutants/releases/download/v%s/cargo-mutants-x86_64-unknown-linux-gnu.tar.gz" % VERSION
SHA256 = "dfe6dc37d0342c891d2829b5a695aa57c2d0edecef7e7d0399a30cc6e206411e"
RUST = "1.100.1"
# module: (package, file, the functions whose mutants are asked for)
MODULES = {
    "ir": ("nds-core", "core/src/ir.rs", "may_change_memory|flags_of|foldable|mark_checks|live_flags|::block"),
    "locals": ("nds-core", "core/src/locals.rs", "renamed|used|labels|copies|place"),
    "rom": ("nds-core", "core/src/rom.rs", "part|blz|copied|Rom::segments"),
    "memory": ("nds-core", "core/src/memory.rs", "index|inside|crosses|slice"),
    "recompile": ("nds-core", "core/src/recompile.rs", "ranges|crc32|::files|emit"),
    "discover": ("nds-core", "core/src/discover.rs", "arm_switch|half_table|offset_table|continues|tail|boundary|look_after_bl|forget|not_starts|opens_none"),
    "build": ("nds-build", "crates/nds-build/src/build.rs", "needed|deps|state|finished|written|link_inputs|free_for|only_work|prune_work"),
    "nro": ("nds-build", "crates/nds-build/src/nro.rs", "program"),
    "toolchain": ("nds-build", "crates/nds-build/src/toolchain.rs", "inside|owned|lexical|forget_run"),
}
# written by hand: what the tool has no mutant for, and those whose killer is known: (module, name, old, new)
BY_HAND = [
    ("ir", "foldable: the alignment not asked for", "i.op != Op::Ldrd && at % n == 0 &&", "i.op != Op::Ldrd &&"),
    ("ir", "may_change_memory: not by a store", "Act::Store { .. } | Act::StorePair { .. } | Act::Swap { .. } | Act::StoreBlock { .. } => true,",
     "Act::Store { .. } => false,\n            Act::StorePair { .. } | Act::Swap { .. } | Act::StoreBlock { .. } => true,"),
    ("ir", "READS: HI does not read C", "V, V, C | Z, C | Z,", "V, V, Z, C | Z,"),
    ("recompile", "crc32: another polynomial", "0xEDB8_8320", "0x82F6_3B78"),
    ("build", "needed: the command line not looked at", "Ok(was) if was.lines().next() == Some(line) => state(j, line, sums)",
     "Ok(was) => state(j, was.lines().next().unwrap_or_default(), sums)"),
    ("ir", "nothing: a comment", "/// The flags each condition reads.", "/// The flags each condition reads"),
]
ARM_H, INTERP, CORE, SYSTEM, MACHINE, GPU2D = ("ndskit/runtime/" + x for x in ("arm.h", "interp.cpp", "core.cpp", "system.cpp", "machine.cpp", "gpu2d.cpp"))
# (id, file, the text, once in it; what takes its place; the check expected to fail)
RUNTIME = [
    ("lsr-carry-32", ARM_H, "cy = n == 32 ? v >> 31 : 0;", "cy = 0;", "instructions or fuzz"),
    ("ror-carry-32", ARM_H, "    v = arm_ror(v, n);\n    cy = v >> 31;", "    v = arm_ror(v, n);\n    if (n & 31) cy = v >> 31;", "instructions or fuzz"),
    ("sat-no-q", ARM_H, "if (x > INT32_MAX) { c.q = 1; return", "if (x > INT32_MAX) { return", "instructions"),
    ("ldr-not-rotated", ARM_H, "return arm_ror(nds_ld32_far<CPU>(a & ~3u), (a & 3u) * 8); }", "return nds_ld32_far<CPU>(a & ~3u); }", "fuzz or roms"),
    ("stm-two-words", ARM_H, "        std::memcpy(p, w, 4 * n);\n        nds_stored_block",
     "        std::memcpy(p, w, 4 * n);\n        if (n > 1) { std::memcpy(p, w + 1, 4); std::memcpy(p + 4, w, 4); }\n        nds_stored_block", "fuzz"),
    ("interp-eor", INTERP, "case 1: r = a ^ b;", "case 1: r = a | b;", "instructions, interpreted only"),
    ("code-always-there", CORE, "[&](uint32_t at, uint32_t n) { crc = nds_crc32(g_mem + at, n, crc); })) return crc == m->crcs[i];",
     "[&](uint32_t at, uint32_t n) { crc = nds_crc32(g_mem + at, n, crc); })) return true;", "code or roms"),
    ("timer-reload", SYSTEM, "t.counter = (uint16_t)(t.reload + rest % span);", "t.counter = (uint16_t)(rest % span);", "roms"),
    ("timer-cascade", SYSTEM, "if ((u.ctl & 0x84) == 0x84) advance(cpu, n + 1, ov);", "if ((u.ctl & 0x84) == 0x84) advance(cpu, n + 1, 1);", "roms"),
    ("dma-source-down", SYSTEM, "int32_t ss = sctl == 1 ? -(int32_t)unit", "int32_t ss = sctl == 1 ? (int32_t)unit", "roms"),
    ("irq-not-masked", MACHINE, "p.c.irq = (p.ime & 1) && (p.ie & p.iflags);", "p.c.irq = (p.ime & 1) && p.iflags;", "roms"),
    ("live-thread-taken", MACHINE, "        if (!any) continue;", "        continue;", "roms"),
    ("itcm-no-code", MACHINE, "    return nds_mem_read(cpu, pc & ~1u, &insn, (pc & 1) ? 2 : 4);", "    return pc >> 24 && nds_mem_read(cpu, pc & ~1u, &insn, (pc & 1) ? 2 : 4);", "roms"),
    ("ipc-17-words", SYSTEM, "if (g_fifo[me].size() >= 16) {", "if (g_fifo[me].size() >= 17) {", "roms"),
    ("ipc-sync-unasked", SYSTEM, "if ((v & 0x2000) && (g_sync[you] & 0x4000))", "if (v & 0x2000)", "roms"),
    ("blend-no-cap", GPU2D, "out |= (v > 63 ? 63 : v) << s;", "out |= (v & 63) << s;", "scenes"),
    ("darker-rounding", GPU2D, "c * evy + 7", "c * evy", "scenes"),
    ("main-over-dtcm", CORE, "else if (size && base - 0x02000000u < n) n = base - 0x02000000u;", "", "roms"),
    ("a-comment", ARM_H, "// ---- saturating arithmetic (ARMv5TE)", "// ---- saturating arithmetic (ARMv5TE) ", "none: the same program"),
]
CHECKS = [
    ("check-exits-1", "tests/validate_status.py", "    return bad != 0", "    return 1", "validate"),
    ("check-not-there", "tests/validate_status.py", None, None, "validate"),
    ("fuzz-no-vector", "tests/fuzz.py", "for _ in range(6)]", "for _ in range(0)]", "fuzz"),
]
# the same fault in the model and in the runtime: does anything else know better?
BOTH = ("sat-both", [(ARM_H, "if (x > INT32_MAX) { c.q = 1; return", "if (x > INT32_MAX) { return"), ("ndskit/armemu.py", "return 0x7FFFFFFF, True", "return 0x7FFFFFFF, False")], "a hand-written expectation")


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def tool():
    d = os.path.join(CACHE, "cargo-mutants-" + VERSION)
    if not os.path.exists(os.path.join(d, "cargo-mutants")):
        os.makedirs(d, exist_ok=True)
        urllib.request.urlretrieve(URL, d + ".tar.gz")
        if sha(d + ".tar.gz") != SHA256:
            sys.exit("%s is not the file it was" % URL)
        subprocess.run(["tar", "xzf", d + ".tar.gz", "-C", d], check=True)
        found = [os.path.join(b, "cargo-mutants") for b, _, n in os.walk(d) if "cargo-mutants" in n]
        if not found:
            sys.exit("cargo-mutants is not in its archive")
        if found[0] != os.path.join(d, "cargo-mutants"):
            shutil.move(found[0], d)
    return d


class Jail:
    """A place to run mutants in: DIR is /srv/w inside; the compilers are there to read; nothing else of the user's."""

    def __init__(self, d):
        self.d = d
        for x in ("home", "tmp", "cargo"):
            os.makedirs(os.path.join(d, x), exist_ok=True)
        self.tool = tool()

    def crates(self):
        """The dependencies, fetched before the network goes."""
        env = dict(os.environ, CARGO_HOME=os.path.join(self.d, "cargo"), RUSTUP_TOOLCHAIN=RUST, PATH=os.path.expanduser("~/.cargo/bin") + os.pathsep + os.environ["PATH"])
        subprocess.run([os.path.expanduser("~/.cargo/bin/cargo"), "fetch", "--locked", "-q"], cwd=os.path.join(self.d, "tree"), env=env, check=True)

    def run(self, *cmd, cwd="/srv/w", env=None, timeout=None, **more):
        inside = "; ".join([
            "set -e", "mount --make-rprivate /", "mount -t tmpfs none /srv", "mkdir /srv/w /srv/rustup /srv/bin /srv/mutants",
            'mount --bind "$J" /srv/w', 'mount --bind "$RUSTUP" /srv/rustup', "mount -o remount,ro,bind /srv/rustup",
            'mount --bind "$BIN" /srv/bin', "mount -o remount,ro,bind /srv/bin", 'mount --bind "$MUTANTS" /srv/mutants',
            "mount -o remount,ro,bind /srv/mutants", "for x in /home /mnt /media /tmp /var/tmp; do mount -t tmpfs none $x; done",
            # what else is mounted: the system to be read, another volume (/data, /run ...) hidden; the root last: /srv/w is bound by now
            r"""awk '{print $5, $6}' /proc/self/mountinfo | while read -r at how; do at=$(printf '%b' "$at"); case "$at" in
                /|/srv|/srv/*|/proc|/proc/*|/sys|/sys/*|/dev|/dev/pts|/home|/mnt|/media|/tmp|/var/tmp) ;;
                /usr|/usr/*|/etc|/etc/*|/lib*|/bin|/init) [ ! -e "$at" ] || mount -o "remount,bind,$(echo "$how" | sed 's/^rw/ro/')" "$at";;
                *) [ ! -d "$at" ] || mount -t tmpfs none "$at";; esac; done""",
            "mount -o remount,ro,bind /", "mount -t proc none /proc",      # (a /proc of its own: no process of the user's in it)
            "ip link set lo up 2>/dev/null || true", 'cd "$1"; shift', 'exec "$@"'])
        e = {"J": self.d, "RUSTUP": os.path.expanduser("~/.rustup"), "BIN": os.path.expanduser("~/.cargo/bin"), "MUTANTS": self.tool,
             "HOME": "/srv/w/home", "LOCALAPPDATA": "/srv/w/home", "TMPDIR": "/srv/w/tmp", "CARGO_HOME": "/srv/w/cargo", "RUSTUP_HOME": "/srv/rustup",
             "RUSTUP_TOOLCHAIN": RUST, "CARGO_NET_OFFLINE": "true", "PATH": "/srv/mutants:/srv/bin:/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1", "LANG": "C.UTF-8"}
        return subprocess.run(["unshare", "-rmn", "--pid", "--fork", "--kill-child", "bash", "-o", "pipefail", "-c", inside, "jail", cwd, *cmd], env={**e, **(env or {})},
                              capture_output=True, text=True, errors="replace", timeout=timeout, **more)


def copy_tree(to):
    """The repository's files as they are now, with no games, builds or history."""
    names = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split("\n")
    for n in names:
        if n and os.path.isfile(os.path.join(ROOT, n)) and not n.startswith(("legacy/", "baseline/")):
            os.makedirs(os.path.dirname(os.path.join(to, n)), exist_ok=True)
            with open(os.path.join(ROOT, n), "rb") as f:
                data = f.read()
            with open(os.path.join(to, n), "wb") as f:  # (a Windows checkout's line ends: a change is told in the others)
                f.write(data if b"\0" in data else data.replace(b"\r\n", b"\n"))
            shutil.copymode(os.path.join(ROOT, n), os.path.join(to, n))


STATES = {"CaughtMutant": "killed", "MissedMutant": "missed", "Timeout": "timeout", "Unviable": "unviable"}


def outcomes(d):
    """cargo-mutants' account: ([mutant], whether it finished and its own baseline passed)."""
    p = os.path.join(d, "mutants.out", "outcomes.json")
    if not os.path.exists(p):
        return [], False
    with open(p) as f:
        r = json.load(f)
    base = [o for o in r["outcomes"] if o["scenario"] == "Baseline"]
    out = []
    for o in r["outcomes"]:
        if o["scenario"] == "Baseline":
            continue
        m = o["scenario"]["Mutant"]
        with open(os.path.join(d, "mutants.out", o["log_path"]), encoding="utf-8", errors="replace") as f:
            built = re.search(r"^ +Compiling %s v" % re.escape(m["package"]), f.read().split("\n*** result", 1)[0], re.M)     # (its first step is the build)
        out.append({"name": m["name"], "file": m["file"], "line": m["span"]["start"]["line"], "state": STATES.get(o["summary"], o["summary"]),
                    "diff": os.path.join(d, "mutants.out", o["diff_path"]) if o.get("diff_path") else None, "stage": 1})
        if not built:                                   # (cargo goes by the files' times, and a clock set back, as WSL's is, hides a change)
            out[-1].update(state="not run", why="cargo did not build it: what ran was the mutant before it")
    whole = bool(base) and base[0]["summary"] == "Success" and len(out) == r.get("total_mutants", -1)
    return sorted(out, key=lambda m: (m["file"], m["line"], m["name"])), whole


def mutate(jail, tree, out, args, jobs, timeout="60"):
    p = jail.run("cargo-mutants", "mutants", "--no-shuffle", "--colors", "never", "--timeout", timeout, "-j", str(jobs), "-o", "/srv/w/" + out, *args, cwd="/srv/w/" + tree)
    found, whole = outcomes(os.path.join(jail.d, out))
    return found, whole, p


TOY = {"Cargo.toml": '[package]\nname = "toy"\nversion = "0.0.0"\nedition = "2021"\n[workspace]\n', "src/lib.rs": """
pub fn exact(a: u32) -> u32 { a + 3 }
pub fn called(a: u32) -> u32 { a + 5 }
pub fn turns(n: u32) -> u32 { let mut i = 0; while i < n { i += 1; } i }
#[cfg(test)]
mod tests {
    #[test] fn exact() { assert_eq!(super::exact(4), 7); }
    #[test] fn called() { super::called(4); }
    #[test] fn turns() { assert_eq!(super::turns(9), 9); }
}
"""}


def trial(work, jobs):
    """The tool on a crate whose answers are known; and that what surrounds it is out of its reach."""
    bad = []

    def check(what, ok):
        print("%-4s %s" % ("ok" if ok else "BAD", what), flush=True)
        bad.extend([] if ok else [what])
    all_ = list(range(24))
    for n in (1, 2, 4, 7):
        shares = [share_of(all_, (k, n)) for k in range(1, n + 1)]
        check("%d shares: each begins with the unchanged copy, every other is in one" % n,
              all(s[0] == 0 for s in shares) and sorted(x for s in shares for x in s[1:]) == all_[1:])
    jail = Jail(work)

    def toy(name, change=("", "")):
        for p, text in TOY.items():
            f = os.path.join(work, name, p)
            os.makedirs(os.path.dirname(f), exist_ok=True)
            with open(f, "w") as g:
                g.write(text.replace(*change) if change[0] else text)
        jail.run("cargo", "generate-lockfile", "--offline", "-q", cwd="/srv/w/" + name, check=True)
        return name
    mark = os.path.join(CACHE, "mark")
    with open(mark, "w") as f:
        f.write("not to be touched")
    before = sha(mark)
    found, whole, _ = mutate(jail, toy("toy"), "toy-out", [], jobs, "5")
    of = lambda f: {m["state"] for m in found if " %s" % f in m["name"] or m["name"].endswith(f)}     # noqa: E731
    check("the run is whole", whole)
    check("a function with an exact test: each mutant killed (%s)" % of("exact"), of("exact") == {"killed"})
    check("one called and not looked at: some missed (%s)" % of("called"), "missed" in of("called"))
    stale = [m["name"] for m in found if m["state"] == "not run"]
    check("each was built (not: %s; did the clock go back?)" % stale, not stale)
    check("a loop that no longer ends: a timeout, not a kill (%s)" % of("turns"), "timeout" in of("turns"))
    logs = os.path.join(work, "toy-out", "mutants.out", "log")
    first = sorted(x for x in os.listdir(logs) if x != "baseline.log")[0]
    with open(os.path.join(logs, first), encoding="utf-8") as f:
        text = f.read()
    with open(os.path.join(logs, first), "w", encoding="utf-8") as f:
        f.write(text.replace("   Compiling toy v", "       Fresh toy v"))
    check("one that cargo did not build is no result", sum(m["state"] == "not run" for m in outcomes(os.path.join(work, "toy-out"))[0]) == len(stale) + 1)
    red, whole, _ = mutate(jail, toy("red", ("(4), 7)", "(4), 8)")), "red-out", [], jobs, "5")
    check("tests red before any mutant: no result", not whole and not red)
    none, whole, p = mutate(jail, "toy", "none-out", ["--re", "no_such_function"], jobs, "5")
    check("no mutant found is not a run", not none and not whole)
    said = [verdict([{"state": s, "code": c} for s, c in rs], built) for rs, built in
            (([("PASS", 0)], True), ([("PASS", 0), ("FAIL", 1)], True), ([("FAIL", 124)], True), ([("FAIL", 124), ("FAIL", 1)], True), ([("FAIL", 1)], False))]
    told = surprises([{"name": n, "expected": e, "state": s} for n, e, s in (("clean", "none", "missed"), ("comment", "none: the same program", "missed"), ("a", "roms", "killed"),
                      ("b", "roms", "missed"), ("c", "roms", "timeout"), ("d", "roms", "unviable"), ("e", "none: the same program", "killed"))])
    check("a fault not noticed is told (%s)" % ", ".join(told), told == ["b", "c", "d", "e"])
    check("a check out of time is no kill (%s)" % ", ".join(said), said == ["missed", "killed", "timeout", "killed", "unviable"])
    p = jail.run("bash", "-c", 'ls -A /home /mnt /tmp | grep -v : ; echo x > "%s" && echo written; getent hosts github.com || echo no network' % mark)
    check("no home, no drives, no network in there (%r)" % p.stdout, p.stdout.strip() == "no network")
    check("the mark outside is as it was", sha(mark) == before)
    p = jail.run("bash", "-c", "ls /proc | grep -c '^[0-9]'; ps -p %d >/dev/null && echo seen" % os.getpid())
    check("no process of the user's is seen (%r)" % p.stdout, p.stdout.split()[1:] == [] and int(p.stdout) < 10)
    p = jail.run("bash", "-c", r"""awk '$5 !~ "^/(srv/w|proc|sys|dev)(/|$)" {print $5}' /proc/self/mountinfo | sort -u | while read -r at; do
        [ ! -w "$at" ] || [ "$(stat -f -c %T "$at")" = tmpfs ] || echo "$at"; done; echo x > /usr/x || echo x > /x || echo closed""")
    check("nothing that is kept can be written but the work folder (%r)" % p.stdout, p.stdout.strip() == "closed")
    print("%d mutants of the toy; %s" % (len(found), "the tool tells them apart" if not bad else "NOT to be trusted"))
    return bool(bad)


def selection(names):
    for n in names or MODULES:
        yield (n, *MODULES[n])


def listing(jail, names):
    out = {}
    for n, package, path, functions in selection(names):
        for title, more in ((n, ["--re", functions]), (n + ", the whole file", [])):
            p = jail.run("cargo-mutants", "mutants", "--list", "--json", "-p", package, "--file", path, *more, cwd="/srv/w/tree")
            if p.returncode:
                sys.exit(p.stderr)
            out[title] = [{"file": m["file"], "line": m["span"]["start"]["line"], "change": m["name"], "kind": m.get("genre")} for m in json.loads(p.stdout or "[]")]
            if not out[title]:
                sys.exit("%s: no mutant found: its functions are named otherwise now?" % title)
    return out


GROUPS = "functions,optimisations,roms,code,fuzz,instructions,repeat"
RUNTIME_GROUPS = GROUPS + ",scenes,dma-count"


def apply(tree, mutant):
    if mutant.get("edit"):
        return change(tree, [mutant["edit"]])
    with open(mutant["diff"]) as f:
        p = subprocess.run(["patch", "-s", mutant["file"]], cwd=tree, stdin=f, capture_output=True, text=True)
    if p.returncode:
        raise RuntimeError("%s: the change does not apply: %s" % (mutant["name"], p.stdout))


def by_hand(jail, module, jobs):
    """The mutants of BY_HAND in a module, through the same first stage."""
    package, path, _ = MODULES[module]

    def one(x):
        k, (_, name, old, new) = x
        tree = os.path.join(jail.d, "h-%s-%d" % (module, k))
        shutil.copytree(os.path.join(jail.d, "tree"), tree)
        m = {"name": "by hand: " + name, "file": path, "line": 0, "edit": (path, old, new), "stage": 1}
        apply(tree, m)
        with open(os.path.join(tree, path), encoding="utf-8") as f:
            m["line"] = f.read().split(new)[0].count("\n") + 1
        p = jail.run("cargo", "test", "-q", "-p", package, *(["--no-default-features"] if package != "nds-core" else []),
                     "--target-dir", "/srv/w/tmp/h-%s-%d" % (module, k), cwd="/srv/w/" + os.path.basename(tree), timeout=900)
        shutil.rmtree(tree)
        shutil.rmtree(os.path.join(jail.d, "tmp", "h-%s-%d" % (module, k)), ignore_errors=True)
        said = re.findall(r"^    (\w[\w:]*)$", p.stdout, re.M)
        m["state"] = "missed" if not p.returncode else "killed" if "test result: FAILED" in p.stdout else "unviable"
        m["by"] = ", ".join(sorted(set(said))[:3])
        return m
    with concurrent.futures.ThreadPoolExecutor(jobs) as ex:
        return list(ex.map(one, enumerate(x for x in BY_HAND if x[0] == module)))


def second(jail, mutant, k, clean):
    """A mutant of the core that cargo test missed: built, and given to the checks that run what it writes."""
    name = "m%d" % k
    tree = os.path.join(jail.d, name)
    shutil.copytree(os.path.join(jail.d, "tree"), tree)
    try:
        if mutant is not None:
            apply(tree, mutant)
        target = "/srv/w/%s-target" % name
        p = jail.run("cargo", "build", "--release", "-q", "-p", "nds-core", "--target-dir", target, cwd="/srv/w/" + name)
        if p.returncode:
            return {"state": "unviable"}
        core = os.path.join(jail.d, name + "-target", "release", "nds-core")
        out = {"sha256": sha(core)}
        env = {"NDS_CORE_DIR": target + "/release"}
        if mutant is not None and out["sha256"] == clean["sha256"]:
            return {**out, "state": "equivalent", "why": "the same program, byte for byte"}
        for g in GROUPS.split(","):                     # (the quickest first; one that fails is enough)
            p = jail.run("python3", "tests/check.py", "--only", g, "--limit", "900", "--out", "/srv/w/%s-out" % name, "--json", "/srv/w/%s.json" % name, cwd="/srv/w/" + name, env=env)
            if sha(core) != out["sha256"]:
                raise RuntimeError("another nds-core was run")
            if p.returncode:
                with open(os.path.join(jail.d, name + ".json")) as f:
                    r = json.load(f)[0]
                return {**out, "state": "timeout" if r["code"] == 124 else "killed", "by": g, "stage": 2}
        return {**out, "state": "missed", "why": "every check passed"}
    finally:
        for x in ("", "-target", "-out"):
            shutil.rmtree(tree + x, ignore_errors=True)


def rust(jail, names, jobs, known, again=False):
    out = {}
    for n, package, path, functions in selection(names):
        t = time.monotonic()
        found, whole, p = (*outcomes(os.path.join(jail.d, "out-" + n)), None) if again else mutate(jail, "tree", "out-" + n, ["-p", package, "--file", path, "--re", functions,
                                                            *(["--no-default-features"] if package != "nds-core" else [])], jobs)
        if not found and not whole:
            sys.exit("%s: no result (tests red without a mutant, or no mutant found):\n%s" % (n, (p.stdout + p.stderr)[-1500:] if p else ""))
        found += by_hand(jail, n, max(1, jobs // 4))
        for m in found:
            m["said"] = known.get(re.sub(r":\d+:\d+", "", m["name"]))
            if isinstance(m["said"], dict):             # {a part of the line it is in, the operator between the marks: why}
                with open(os.path.join(jail.d, "tree", m["file"]), encoding="utf-8") as f:
                    text = f.read().split("\n")[m["line"] - 1]
                at = int(m["name"].split(":")[2]) - 1
                m["said"] = next((why for (a, op, b), why in ((re.split("[«»]", k), w) for k, w in m["said"].items())
                                  if text[:at].endswith(a) and text[at:].startswith(op + b)), None)
        out[n] = {"whole": whole, "mutants": found, "seconds": round(time.monotonic() - t)}
        print("%s: %s" % (n, share(found)), flush=True)
    left = [m for n in out for m in out[n]["mutants"] if m["state"] == "missed" and MODULES[n][0] == "nds-core"]
    if left:
        clean = {}
        first = second(jail, None, 0, clean)
        if first["state"] != "missed":
            sys.exit("the unchanged core fails the checks: no result (%s)" % first)
        clean.update(first)
        print("%d of the core go on to the second stage (the clean core: %s)" % (len(left), clean["sha256"][:16]), flush=True)
        with concurrent.futures.ThreadPoolExecutor(max(1, jobs // 3)) as ex:
            def told(x):
                try:
                    return second(jail, x[1], x[0], clean)
                except (RuntimeError, OSError, ValueError) as e:
                    return {"state": "not run", "why": str(e)[-300:]}
            for m, r in zip(left, ex.map(told, enumerate(left, 1))):
                m.update(r)
                print("  %-10s %s %s" % (m["state"], m["name"], m.get("by") or m.get("why") or ""), flush=True)
    for n in out:
        for m in out[n]["mutants"]:
            if m["state"] == "missed" and m["said"]:
                m["state"], m["why"] = "equivalent", m["said"]
            m.pop("diff", None)
            m.pop("edit", None)
    return out


def share(ms):
    n = {s: sum(m["state"] == s for m in ms) for s in ("killed", "missed", "timeout", "unviable", "equivalent", "not run")}
    real = len(ms) - n["unviable"] - n["equivalent"]
    return "%d mutants: %s; killed %s" % (len(ms), ", ".join("%d %s" % (v, k) for k, v in n.items() if v), "%.0f%% of %d" % (100 * n["killed"] / real, real) if real else "-")


def change(tree, edits):
    for path, old, new in edits:
        p = os.path.join(tree, path)
        if old is None:
            os.remove(p)
            continue
        with open(p, encoding="utf-8", newline="") as f:
            text = f.read().replace("\r\n", "\n")
        if text.count(old) != 1:
            raise RuntimeError("%s: %r is there %d times, not once" % (path, old[:50], text.count(old)))
        with open(p, "w", encoding="utf-8", newline="\n") as f:
            f.write(text.replace(old, new))


def verdict(rs, built):
    """What check.py's results say of a mutant. A check that ran out of time has not seen it."""
    bad = [r for r in rs if r["state"] in ("FAIL", "ERROR")]
    return "missed" if not bad else "unviable" if not built else "timeout" if all(r["code"] == 124 for r in bad) else "killed"


def surprises(out):
    """Of runtime()'s results, those that are not as expected: a fault nobody noticed or nobody could try, or a kill of none."""
    return [r["name"] for r in out if r["state"] != ("missed" if r["expected"].startswith("none") else "killed")]


def share_of(todo, part):
    """The K-th of N shares of a run, (K, N): the unchanged copy, first, in each of them; every other in one alone."""
    k, n = part
    return todo[:1] + todo[k::n]


def runtime(jail, jobs, part=(1, 1)):
    todo = [("clean", [], RUNTIME_GROUPS, "none")]
    todo += [(i, [(p, a, b)], RUNTIME_GROUPS, want) for i, p, a, b, want in RUNTIME]
    todo += [(i, [(p, a, b)], want, want) for i, p, a, b, want in CHECKS]
    todo += [(BOTH[0], BOTH[1], RUNTIME_GROUPS, BOTH[2])]
    todo = share_of(todo, part)
    print("part %d of %d: %s" % (*part, ", ".join(x[0] for x in todo)), flush=True)

    def one(x):
        name, edits, groups, want = x
        tree = os.path.join(jail.d, "r-" + name)
        shutil.copytree(os.path.join(jail.d, "tree"), tree)
        change(tree, edits)                             # (each in a folder of its own: no object of another is used)
        p = jail.run("python3", "tests/check.py", "--only", groups, "--limit", "1200", "--together", "2", "--out", "/srv/w/r-%s-out" % name, "--json", "/srv/w/r-%s.json" % name,
                     cwd="/srv/w/r-" + name, env={"NDS_CORE_DIR": "/srv/w/bin"})
        with open(os.path.join(jail.d, "r-%s.json" % name)) as f:
            rs = json.load(f)
        shutil.rmtree(tree)
        shutil.rmtree(tree + "-out", ignore_errors=True)
        bad = [r["name"] for r in rs if r["state"] in ("FAIL", "ERROR")]
        said = [ln.strip(" |") for ln in p.stdout.split("\n") if re.search(r"FAIL [0-9A-F]{8} |BAD|error: |(recompiled|interpreted|checked): (FAIL|not|exit|hangs)|can't open|no call was compared", ln)]
        return {"name": name, "file": ", ".join(e[0] for e in edits), "expected": want, "state": verdict(rs, all(r["built"] for r in rs)), "by": ", ".join(bad), "first": said[0][:200] if said else ""}
    with concurrent.futures.ThreadPoolExecutor(max(1, jobs // 5)) as ex:
        out = []
        for r in ex.map(one, todo):
            print("%-9s %-18s by %-28s expected: %s\n          %s" % (r["state"], r["name"], r["by"] or "-", r["expected"], r["first"]), flush=True)
            out.append(r)
    if out[0]["state"] != "missed":
        print("the unchanged copy fails: none of these is a result")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=("trial", "list", "rust", "runtime"))
    ap.add_argument("modules", nargs="*")
    ap.add_argument("--second", action="store_true")
    ap.add_argument("--part", default="1/1", metavar="K/N")
    ap.add_argument("--out", default=CACHE)
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 4) // 2))
    a = ap.parse_args()
    if [m for m in a.modules if m not in MODULES]:
        ap.error("modules: " + ", ".join(MODULES))
    m = re.fullmatch(r"([1-9]\d?)/([1-9]\d?)", a.part)
    part = (int(m[1]), int(m[2])) if m else (0, 0)
    if not 1 <= part[0] <= part[1] <= len(RUNTIME) or part != (1, 1) and a.what != "runtime":
        ap.error("--part K/N: the K-th of N shares of a runtime run")
    out = os.path.abspath(a.out)
    work = os.path.join(out, "work-" + a.what)
    if a.second and (a.what != "rust" or not os.path.isdir(work)):
        ap.error("--second goes on with a rust run that was stopped: there is none in %s" % out)
    mark = os.path.join(work, "made-by-mutants.py")
    if os.path.lexists(work) and not os.path.exists(mark):
        ap.error("%s is there and is not marked as made by this program: it is not emptied" % work)
    if not a.second:
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work)
        open(mark, "w").close()
    if a.what == "trial":
        return trial(work, a.jobs)
    real = os.path.join(ROOT, "core", "bin", "nds-core")
    state = lambda: (subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout, sha(real) if os.path.exists(real) else None)     # noqa: E731
    before = state()
    copy_tree(os.path.join(work, "tree"))
    jail = Jail(work)
    jail.crates()
    edits = [(MODULES[m][1], old) for m, _, old, _ in BY_HAND] + [x[1:3] for x in RUNTIME + CHECKS if x[2]] + [x[:2] for x in BOTH[1]]
    for path, old in edits:                             # (all of them, before the first is run)
        with open(os.path.join(work, "tree", path), encoding="utf-8") as f:
            n = f.read().count(old)
        if n != 1:
            sys.exit("%s: %r is there %d times, not once: no run" % (path, old[:60], n))
    known = {}
    p = os.path.join(ROOT, "tests", "cover", "equivalent.json")      # {file and change, no line number: why it changes nothing}
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            known = json.load(f)
    if a.what == "list":
        result = listing(jail, a.modules)
        for n, ms in result.items():
            print("%-30s %d" % (n, len(ms)))
    elif a.what == "rust":
        result = rust(jail, a.modules, a.jobs, known, a.second)
    else:
        p = jail.run("cargo", "build", "--release", "-q", "-p", "nds-core", "--target-dir", "/srv/w/target", cwd="/srv/w/tree")
        if p.returncode:
            sys.exit(p.stderr)
        os.makedirs(os.path.join(work, "bin"))
        shutil.copy2(os.path.join(work, "target", "release", "nds-core"), os.path.join(work, "bin"))
        result = runtime(jail, a.jobs, part)
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    with open(os.path.join(out, a.what + ".json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump({"commit": commit, "cargo-mutants": VERSION, "rustc": RUST, "result": result}, f, indent=1)
    if a.what == "rust":
        for n, r in result.items():
            print("%-10s %4d s%s  %s" % (n, r["seconds"], "" if r["whole"] else "  INCOMPLETE", share(r["mutants"])))
    if a.what == "runtime" and surprises(result):
        print("not as expected: " + ", ".join(surprises(result)))
        return 1
    if any(m["state"] == "not run" for r in (result.values() if a.what == "rust" else ()) for m in r["mutants"]):
        print("some could not be run: %s is kept" % work)
        return 1
    if state() != before:
        print("the repository is not as it was before the run: its status, or core/bin/nds-core")
        return 1
    shutil.rmtree(work, ignore_errors=True)
    print(os.path.join(out, a.what + ".json"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
