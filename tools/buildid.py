"""Which build a .nro is: its id, written into it (the log's `build:` line) and kept with its ELF on the PC.

A crash report gives addresses in the program: they mean something only with the very ELF that was linked. Each
build gets an id from all it was made of (the recompiled code's inputs, the runtime's sources, the optimisation, the
compiler); the program says it at its start, and diagnostics/builds/<id>/ keeps game.elf, game.map and manifest.json
(the last 3 builds of each cartridge). crates/nds-build/src/build.rs does the same for the window's builds.
"""
import datetime
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess

KEEP = 3                                                # builds kept for each cartridge


def sources_digest(root):
    """The runtime's and the Switch host's sources, their shaders too, as one digest (a change not yet committed
    counts too)."""
    h = hashlib.sha256()
    for d in (os.path.join(root, "ndskit", "runtime"), os.path.join(root, "platform", "switch")):
        found = [p for x in ("cpp", "h", "glsl") for p in glob.glob(os.path.join(d, "**", "*." + x), recursive=True)]
        for p in sorted(found, key=lambda p: os.path.relpath(p, d).replace(os.sep, "/")):
            h.update(os.path.relpath(p, d).replace(os.sep, "/").encode() + b"\0")
            with open(p, "rb") as f:
                h.update(f.read().replace(b"\r\n", b"\n"))      # (the same id from a Windows checkout)
    return h.hexdigest()


def git_commit(root):
    """The commit the sources are at ("+changes" when they differ from it), or "" with no git."""
    try:
        c = subprocess.run(["git", "-C", root, "rev-parse", "--short=12", "HEAD"], capture_output=True, text=True, timeout=10)
        if c.returncode:
            return ""
        d = subprocess.run(["git", "-C", root, "status", "--porcelain", "--", "ndskit/runtime", "platform/switch", "core/src"],
                           capture_output=True, text=True, timeout=10)
        return c.stdout.strip() + ("+changes" if d.stdout.strip() else "")
    except (OSError, subprocess.SubprocessError):
        return ""


def cartridge(rom):
    """(code, revision, sha256) of a dump."""
    with open(rom, "rb") as f:
        data = f.read()
    return data[0x0C:0x10].decode("ascii", "replace"), data[0x1E], hashlib.sha256(data).hexdigest()


def runtime_abi(recomp):
    """The runtime contract the recompiled code was made for (modules.cpp), or None."""
    try:
        with open(os.path.join(recomp, "modules.cpp"), encoding="utf-8", errors="replace") as f:
            m = re.search(r"nds_runtime_abi_(\d+)", f.read())
        return int(m.group(1)) if m else None
    except OSError:
        return None


def contract(root, recomp):
    """None, or why code recompiled here is not for the runtime in root/ndskit: said before the compiler and the linker
    are asked, which know it only as a symbol that is not there (core.cpp)."""
    try:
        with open(os.path.join(root, "ndskit", "runtime", "core.cpp"), encoding="utf-8", errors="replace") as f:
            m = re.search(r"\bnds_runtime_abi_(\d+) =", f.read())
    except OSError:
        m = None
    code, runtime = runtime_abi(recomp), int(m.group(1)) if m else None
    if code == runtime and code is not None:
        return None
    return "The recompiler and the runtime are of different versions: the code is made for contract %s, ndskit/runtime has %s. " \
           "Build the recompiler again (bash core/build.sh)." % (code or "none", runtime or "none")


def compiler_version(gxx):
    try:
        r = subprocess.run([gxx, "--version"], capture_output=True, text=True, timeout=30)
        return r.stdout.splitlines()[0].strip() if r.stdout else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def tools_id(gxx, words):
    """The compiler and what the link takes from the toolchain (libraries, specs, linker script), by length and time:
    one replaced in place makes another build."""
    def stat(p):
        try:
            s = os.stat(p)
            return "%s %d %d" % (p, s.st_size, s.st_mtime_ns)
        except OSError:
            return p + " -"
    dirs = [w[2:] for w in words if w.startswith("-L")]
    top = os.path.dirname(os.path.dirname(gxx))     # (the compiler proper, beside its driver)
    out = [stat(gxx)] + [stat(p) for p in sorted(glob.glob(os.path.join(top, "libexec", "gcc", "*", "*", "cc1plus*")))]
    for w in words:
        if w.startswith("-l"):
            out += [stat(os.path.join(d, "lib%s.a" % w[2:])) for d in dirs if os.path.exists(os.path.join(d, "lib%s.a" % w[2:]))][:1]
        elif w.startswith("-specs="):
            out += [stat(w[7:]), stat(os.path.join(os.path.dirname(w[7:]), "switch.ld"))]
        elif w.startswith("-Wl,-T,"):
            out.append(stat(w[7:]))
        elif not w.startswith("-") and os.path.isfile(w):
            out.append(stat(w))
    return out


def make(root, recomp_sum, rom, recomp, opt, gxx, flags):
    """The manifest of a build: its id and what it was made of."""
    code, rev, sha = cartridge(rom)
    compiler = compiler_version(gxx)
    m = {"build_id": "", "git_commit": git_commit(root), "rom_code": code, "rom_revision": rev, "rom_sha256": sha,
         "runtime_abi": runtime_abi(recomp), "compiler_version": compiler, "optimization_flags": opt,
         "sources": sources_digest(root), "recompiled_from": recomp_sum}
    h = hashlib.sha256(json.dumps([m, flags, tools_id(gxx, [w for f in flags for w in f])], sort_keys=True).encode())
    m["build_id"] = h.hexdigest()[:12]
    return m


def line(m):
    """The text the program logs at its start (`build: ...`)."""
    return "%s; commit %s; cartridge %s rev %d, sha256 %s; runtime contract %s; %s; %s" % (
        m["build_id"], m["git_commit"] or "none", m["rom_code"], m["rom_revision"], m["rom_sha256"][:16],
        m["runtime_abi"], m["optimization_flags"], m["compiler_version"] or "compiler unknown")


def source(m):
    """build_info.cpp: the line as nds_build_info."""
    text = line(m).replace("\\", "\\\\").replace('"', '\\"')
    return 'extern "C" const char nds_build_info[] = "%s";\n' % text


def archive(home, build, m, title):
    """game.elf, game.map and manifest.json to home/diagnostics/builds/<id>/; only the last KEEP of the cartridge stay.
    Returns the folder."""
    top = os.path.join(home, "diagnostics", "builds")
    d = os.path.join(top, m["build_id"])
    # (no link or junction on the way, each looked at before anything is made in it: the folder is where home says,
    # home's own place taken as it is)
    at, want = home, os.path.realpath(home)
    for part in ("diagnostics", "builds", m["build_id"]):
        at, want = os.path.join(at, part), os.path.join(want, part)
        if os.path.lexists(at) and os.path.realpath(at) != want:
            raise OSError("%s: a link where the builds are kept" % at)
        os.makedirs(at, exist_ok=True)
    for f in ("game.elf", "game.map", "manifest.json"):         # (what a run before left half written, or a link)
        for x in (f + ".new",) + ((f,) if os.path.islink(os.path.join(d, f)) else ()):
            if os.path.lexists(os.path.join(d, x)):
                os.remove(os.path.join(d, x))
    for f in ("game.elf", "game.map"):
        if os.path.exists(os.path.join(build, f)):
            shutil.copyfile(os.path.join(build, f), os.path.join(d, f + ".new"))
            os.replace(os.path.join(d, f + ".new"), os.path.join(d, f))
        elif os.path.lexists(os.path.join(d, f)):
            os.remove(os.path.join(d, f))               # (not another build's left in its place)
    with open(os.path.join(d, "manifest.json.new"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(dict(m, title=title, built_at=datetime.datetime.now().astimezone().isoformat(timespec="seconds")),
                  f, ensure_ascii=False, indent=2)
    os.replace(os.path.join(d, "manifest.json.new"), os.path.join(d, "manifest.json"))
    same = []
    for e in os.listdir(top):
        p, here = os.path.join(top, e, "manifest.json"), os.path.join(top, e)
        if not re.fullmatch(r"[0-9a-f]{12}", e) or os.path.islink(here) or os.path.islink(p):
            continue                                    # (only the folders it makes)
        try:
            with open(p, encoding="utf-8") as f:
                v = json.load(f)
            if v.get("build_id") == e != m["build_id"] and v.get("rom_code") == m["rom_code"]:   # (this one stays)
                same.append((os.path.getmtime(p), here))
        except (OSError, ValueError, AttributeError):
            continue                                    # (not one of these: left alone)
    for _, old in sorted(same, reverse=True)[KEEP - 1:]:
        shutil.rmtree(old)
    return d
