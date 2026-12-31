"""Your own DS dump → a Switch homebrew, on Windows or Linux:

    python tools/build.py GAME.nds [NAME]        → games/NAME/NAME.nro

Needs Python 3.10+, Ninja (pip install ninja) and the Switch's compiler: devkitPro's own (from $DEVKITPRO,
/opt/devkitpro, C:/devkitPro or ~/.nds-nx/devkitpro), or on Windows the set tools/get_toolchain.py puts in
%LOCALAPPDATA%/nds-nx/toolchain. The dump goes inside the .nro: copy it to sdmc:/switch/ and that is all.

  --title T      the name in the Homebrew Menu (the cartridge's otherwise)
  --icon X.jpg   its icon, a 256x256 JPEG (the cartridge's otherwise)
  --opt=-O2      1.7 times the compile time; 2% faster on a PC, some 10% of the game's own code by a model of the
                 console's caches, not measured there yet (-O1 otherwise)
  --no-rom       the dump stays out: then it goes beside the .nro, as NAME.nds
  --jobs N       how many cores
  --log FILE     a log of the game played (log.txt beside its saves): the places it says were interpreted are
                 converted too
  --profile FILE what a run of the game showed (tools/profile.py): the places it interpreted converted, calls
                 through registers made direct where they nearly always go to one function, the hot code compiled
                 harder
  --plain FILE   functions (keys in hex, a line each) built with none of the recompiler's optimisations: what
                 tools/diagnose.py --apply finds
  --conservative the recompiler's optimisations off (constants from the program, flags computed only where
                 read, direct calls): slower, and what tells whether a fault comes of them
  --replay       a developer's build: when the card has a recorded run (sdmc:/switch/nds-nx/<code>/test/input.txt) it plays
                 that, in a folder of its own, and says whether the run was the same (platform/switch/replay.h)
  --sample       a developer's build: the log ends with where the game's thread was, a thousand times a second
                 (platform/switch/sample.h, tools/samples.py); --sample-last N: its last N thousand
                 looks alone, some N seconds, for a run that ends where it is slow
  --out DIR      where the games go (games/ here): DIR/NAME/NAME.nro
  --work DIR     where the C++ and the objects are kept: a second build does only what changed
"""
import argparse
import glob
import hashlib
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import buildid                                                                       # noqa: E402
import icon                                                                          # noqa: E402
import nro                                                                           # noqa: E402
import rominfo                                                                       # noqa: E402

WINDOWS = os.name == "nt"
HOME = os.path.join(os.environ.get("LOCALAPPDATA", ""), "nds-nx") if WINDOWS else os.path.expanduser("~/.nds-nx")
TOOLS = os.path.join(HOME, "toolchain")               # Arm's GCC in gcc/, devkitPro's libraries in libs/
EXE = ".exe" if WINDOWS else ""
VERSION = "1.1.0"
SHADERS = {"full_vsh": "vert", "render_vsh": "vert", "render_fsh": "frag", "render_w_fsh": "frag", "render_s_fsh": "frag",
           "clear_fsh": "frag", "fog_only_fsh": "frag", "edge_fsh": "frag", "edge_fog_fsh": "frag", "comp_fsh": "frag", "ovl_fsh": "frag"}
# a source built with these defined (as 1, or as what is said)
MADE = {"render_w_fsh": ("render_fsh", "WBUFFER"), "render_s_fsh": ("render_fsh", "SOLID"), "clear_fsh": ("fog_fsh", "CLEAR"),
        "fog_only_fsh": ("fog_fsh", "FOG"), "edge_fsh": ("fog_fsh", "EDGES"), "edge_fog_fsh": ("fog_fsh", "EDGES FOG")}
# ... and those of the 3D for most polygons (display_dk.cpp, kind_of)
MADE |= {"render_%s_fsh" % (o + name): ("render_fsh", "KIND=" + of + toon) for o, toon in (("", ""), ("o", " TOON")) for name, of in {
    "sn": "0 SOLID", "st": "1 SOLID", "stt": "1 SOLID TURNED", "t": "1", "tt": "1 TURNED",
    "a": "2", "at": "2 TURNED", "wa": "2 WBUFFER", "wat": "2 WBUFFER TURNED"}.items()}
SHADERS |= {name: "frag" for name in MADE}
RUNTIME = "core interp machine bios mmio system video gpu2d gx png cart spi sound input".split()
PLATFORM = "main_switch display_dk menu audio_switch coro_a64".split()


def compiler():
    """{gxx, ar, compile, link, before, libs}: how to call the compiler, or None when there is none."""
    arch = ["-march=armv8-a+crc+crypto", "-mtune=cortex-a57"]
    for d in (os.environ.get("DEVKITPRO", ""), "/opt/devkitpro", "C:/devkitPro" if WINDOWS else "",
              os.path.join(HOME, "devkitpro")):
        b = os.path.join(d, "devkitA64", "bin", "aarch64-none-elf-")
        if d and os.path.exists(b + "g++" + EXE) and os.path.exists(os.path.join(d, "libnx", "switch.specs")):
            nx = os.path.join(d, "libnx")
            return {"kind": "devkitpro", "dir": d, "gxx": b + "g++" + EXE, "ar": b + "gcc-ar" + EXE,
                    "compile": arch + ["-mtp=soft", "-ftls-model=local-exec", "-isystem", os.path.join(nx, "include")],
                    "link": arch + ["-mtp=soft", "-fPIE", "-specs=" + os.path.join(nx, "switch.specs"), "-L" + os.path.join(nx, "lib")],
                    "before": [], "libs": ["-ldeko3d", "-lnx", "-lm"]}
    gcc, lib = os.path.join(TOOLS, "gcc", "bin", "aarch64-none-elf-"), os.path.join(TOOLS, "libs")
    if not (os.path.exists(gcc + "g++" + EXE) and os.path.exists(os.path.join(lib, "libnx", "switch.ld"))):
        return None
    # Arm's build of the same GCC with devkitPro's headers and libraries in place of its own. Their startup
    # files and the order of the libraries are written out, as devkitPro's compiler has them built in.
    inc = os.path.join(lib, "include")
    cxx = os.path.join(inc, "c++", next(iter(os.listdir(os.path.join(inc, "c++")))))
    own = glob.glob(os.path.join(TOOLS, "gcc", "lib", "gcc", "aarch64-none-elf", "*", "include"))[0]
    system = [cxx, os.path.join(cxx, "aarch64-none-elf", "pic"), os.path.join(cxx, "aarch64-none-elf"), os.path.join(cxx, "backward"),
              own, inc, os.path.join(lib, "libnx", "include")]
    crt = os.path.join(lib, "gcc")
    return {"kind": "arm", "dir": TOOLS, "gxx": gcc + "g++" + EXE, "ar": gcc + "gcc-ar" + EXE,
            "compile": arch + ["-nostdinc", "-nostdinc++", "-fno-use-cxa-atexit"] + [x for d in system for x in ("-isystem", d)],
            "link": arch + ["-nostdlib", "-Wl,-T," + os.path.join(lib, "libnx", "switch.ld"),
                            "-Wl,-pie,--no-dynamic-linker,--spare-dynamic-tags=0,--gc-sections,-z,text,-z,now,"
                            "-z,nodynamic-undefined-weak,-z,pack-relative-relocs,--build-id=sha1,--require-defined=main",
                            "-L" + os.path.join(lib, "libnx", "lib"), "-L" + os.path.join(lib, "lib"), "-L" + crt],
            "before": [os.path.join(crt, "crti.o"), os.path.join(crt, "crtbegin.o")],
            "libs": ["-ldeko3d", "-lnx", "-lstdc++", "-lm", "-Wl,--start-group", "-lgcc", "-lsysbase", "-lc", "-Wl,--end-group",
                     os.path.join(crt, "crtend.o"), os.path.join(crt, "crtn.o")]}


def ninja():
    """Ninja beside this Python (pip install ninja), or on the PATH."""
    for d in (os.path.dirname(sys.executable), os.path.join(os.path.dirname(sys.executable), "Scripts")):
        if os.path.exists(os.path.join(d, "ninja" + EXE)):
            return os.path.join(d, "ninja" + EXE)
    return shutil.which("ninja")


def core():
    """The recompiler (core/, in Rust): its program for this system, or None."""
    for d in (os.environ.get("NDS_CORE_DIR", ""), os.path.join(ROOT, "core", "bin"), os.path.join(ROOT, "core", "target", "release")):
        if d and os.path.exists(os.path.join(d, "nds-core" + EXE)):
            return os.path.join(d, "nds-core" + EXE)
    return shutil.which("nds-core")


def slashes(p):
    return p.replace("\\", "/")


def esc(p):
    """A path in a build.ninja's list."""
    return slashes(p).replace("$", "$$").replace(" ", "$ ").replace(":", "$:")


def words(args):
    """A command line's words, quoted where they need it."""
    return " ".join('"%s"' % slashes(a) if " " in a else slashes(a) for a in args).replace("$", "$$")


# Calls that pass through display_dk.cpp first (__wrap_...): what the console says of a GPU fault, and deko3d's own end of the
# program. The same in crates/nds-build/src/build.rs, for the players' program (tests/abi.py).
WRAPS = ("nvGpuChannelGetErrorNotification", "nvGpuChannelGetErrorInfo", "diagAbortWithResult")


def write_ninja(path, cc, recomp, opt, info=None, tools="", extra=()):
    rt, here = os.path.join(ROOT, "ndskit", "runtime"), os.path.join(ROOT, "platform", "switch")
    base = cc["compile"] + ["-ffunction-sections", "-fdata-sections", "-D__SWITCH__", "-DNDEBUG", "-DNDS_NO_DEBUG", "-std=gnu++20",
                            "-I" + rt] + (["-DNDS_TOOLCHAIN=" + tools] if tools else [])   # (another compiler: all again)
    # what is hardly ever run is put apart from the rest (ARM_COLD, ARM_UNLIKELY): an eighth less to go through the console's
    # instruction cache
    # (hidden, all in one program: its data is found from where the code is, not by a table of addresses read first each time)
    game = base + ["-fPIE", "-fvisibility=hidden", opt, "-freorder-blocks", "-freorder-blocks-and-partition", "-g0", "-Wno-unused-label", "-Wno-unused-variable", "-Wno-unused-but-set-variable"]
    own = base + ["-fPIE", "-fvisibility=hidden", "-O2"] + list(extra)
    out = ["ninja_required_version = 1.5", "",
           # NDS_CCACHE: a compiler cache to call the compiler through (a developer's: the same runtime, or a game's
           # code that did not change, compiled once for all builds)
           "rule cc", "  command = %s $flags -MD -MF $out.d -c $in -o $out" % words(([os.environ["NDS_CCACHE"]] if os.environ.get("NDS_CCACHE") else []) + [cc["gxx"]]),
           "  depfile = $out.d", "  deps = gcc", "  description = $what", "",
           # the objects in a list: hundreds of names do not fit a command line of Windows
           # (and its map, kept with it: diagnostics/builds/<id>/)
           "rule link", "  command = %s %s -Wl,-Map=game.map%s -o $out %s @$out.rsp %s" % (words([cc["gxx"]]), words(cc["link"]), "".join(",--wrap=" + w for w in WRAPS), words(cc["before"]), words(cc["libs"])),
           "  rspfile = $out.rsp", "  rspfile_content = $in_newline", "  description = linking", "",
           "game = " + words(game), "hot = " + words([x for x in game if x not in ("-O0", "-O1", "-Os")] + ["-O2"]),
           "own = " + words(own), "fast = " + words(own + ["-O3"]), ""]
    objs = []

    def add(src, folder, flags):
        o = "%s/%s.o" % (folder, os.path.splitext(os.path.basename(src))[0])
        objs.append(o)
        out.extend(["build %s: cc %s" % (o, esc(src)), "  flags = $%s" % flags, "  what = %s" % os.path.basename(src)])
    for s in PLATFORM:
        add(os.path.join(here, s + ".cpp"), "nx", "own")
    for s in RUNTIME:
        add(os.path.join(rt, s + ".cpp"), "nx", "fast" if s == "gpu2d" else "own")      # its lines as vectors
    if cc["kind"] == "arm":                 # what devkitPro's linker makes of --nx-module-name
        with Same(os.path.join(os.path.dirname(path), "module_name.cpp")) as f:
            f.write('__attribute__((section(".nx-module-name"), used)) static const struct { unsigned zero, size; char name[5]; }'
                    ' n = {0, 4, "game"};\n')
        add(os.path.join(os.path.dirname(path), "module_name.cpp"), "nx", "own")
    if info is not None:                    # which build this is (buildid.py): the log's `build:` line
        with Same(os.path.join(os.path.dirname(path), "build_info.cpp")) as f:
            f.write(info)
        add(os.path.join(os.path.dirname(path), "build_info.cpp"), "nx", "own")
    for s in sorted(glob.glob(os.path.join(recomp, "*.cpp"))):
        add(s, "game", "hot" if "_hot_" in os.path.basename(s) else "game")      # (a profile's hot code: harder)
    out += ["build game.elf | game.map: link " + " ".join(objs), "default game.elf", ""]
    with Same(path) as f:
        f.write("\n".join(out))


class Same:
    """A file written only if it changes, so that nothing built from it is built again."""
    def __init__(self, path):
        self.path, self.text = path, ""

    def __enter__(self):
        return self

    def write(self, t):
        self.text += t

    def __exit__(self, kind, *_):
        if kind:
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                if f.read() == self.text:
                    return
        except OSError:
            pass
        with open(self.path, "w", encoding="utf-8", newline="\n") as f:
            f.write(self.text)


def shaders(cc, work):
    """{romfs path: file}. Built already in shaders/dksh; whoever changes a shader has uam (devkitPro's)."""
    src, made = os.path.join(ROOT, "platform", "switch", "shaders"), {}
    h = hashlib.sha256()
    for s in sorted({MADE[s][0] if s in MADE else s for s in SHADERS}):
        with open(os.path.join(src, s + ".glsl"), encoding="utf-8") as f:
            h.update(f.read().encode())
    mark = os.path.join(src, "dksh", "sources.sha256")
    try:
        with open(mark) as f:
            fresh = f.read().strip() == h.hexdigest() and all(os.path.isfile(os.path.join(src, "dksh", s + ".dksh")) for s in SHADERS)
    except OSError:
        fresh = False
    if not fresh:
        uam = os.path.join(cc["dir"], "tools", "bin", "uam" + EXE)
        if not os.path.exists(uam):
            sys.exit("the shaders changed (or one is missing), and only devkitPro's uam can build them")
        for s, stage in SHADERS.items():
            f = os.path.join(src, s + ".glsl")
            if s in MADE:
                with open(os.path.join(src, MADE[s][0] + ".glsl"), encoding="utf-8") as g:
                    w = g.read().replace("#version 460", "#version 460" + "".join("\n#define " + (x.replace("=", " ") if "=" in x else x + " 1") for x in MADE[s][1].split()))
                f = os.path.join(work, s + ".glsl")
                with open(f, "w", encoding="utf-8", newline="\n") as g:
                    g.write(w)
            subprocess.run([uam, "-s", stage, "-o", os.path.join(src, "dksh", s + ".dksh"), f], check=True)
        with open(mark, "w") as f:
            f.write(h.hexdigest() + "\n")
    for s in SHADERS:
        made["/shaders/%s.dksh" % s] = os.path.join(src, "dksh", s + ".dksh")
    return made


def clean(name):
    return re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9._-]", "_", name)).strip("_.-") or "game"


def own_name(out, name, code):
    """The name, with the cartridge's code after it when another cartridge's game has it already."""
    try:
        with open(os.path.join(out, name, "cartridge.txt"), encoding="ascii") as f:
            return name if f.read().strip() == code else clean("%s-%s" % (name, code))
    except OSError:
        return name


def main():
    for f in (sys.stdout, sys.stderr):
        f.reconfigure(errors="replace")               # a title may have letters the console has not (Pokémon)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("rom")
    ap.add_argument("name", nargs="?")
    ap.add_argument("--title")
    ap.add_argument("--icon")
    ap.add_argument("--opt", default="-O1", choices=("-O0", "-O1", "-O2", "-O3"))
    ap.add_argument("--no-rom", action="store_true")
    ap.add_argument("--log")
    ap.add_argument("--conservative", action="store_true")
    ap.add_argument("--replay", action="store_true")
    ap.add_argument("--sample", action="store_true")
    ap.add_argument("--sample-last", type=int, default=1200, metavar="N")
    ap.add_argument("--plain")
    ap.add_argument("--profile")
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    ap.add_argument("--out", default=os.path.join(ROOT, "games"))
    ap.add_argument("--work", default=os.path.join(HOME, "work"))
    a = ap.parse_args()
    if os.name != "nt" and os.environ.get("NDS_GROUP"):
        os.setpgrp()                                  # the window ends a build with all it has started
    try:
        info = rominfo.read(a.rom)
    except (OSError, ValueError) as e:
        sys.exit("%s: %s" % (a.rom, e))
    cc, nj = compiler(), ninja()
    if not cc:
        sys.exit("the Switch's compiler is not here: python tools/get_toolchain.py")
    if not nj:
        sys.exit("ninja is not here: python -m pip install ninja")
    name = clean(a.name or os.path.splitext(os.path.basename(a.rom))[0])
    if not a.name:
        name = own_name(a.out, name, info["code"])
    title = (a.title or info["title"]).strip()
    work = os.path.join(os.path.abspath(a.work), name)
    recomp, build = os.path.join(work, "recomp"), os.path.join(work, "build")
    os.makedirs(recomp, exist_ok=True)
    os.makedirs(build, exist_ok=True)

    h = hashlib.sha256()
    program = core()
    if not program:
        sys.exit("The recompiler is not built: bash core/build.sh (Linux or WSL, with Rust)")
    for f in [program, a.rom] + ([a.log] if a.log else []) + ([a.plain] if a.plain else []) + ([a.profile] if a.profile else []):
        with open(f, "rb") as g:
            h.update(g.read())
    extra = (["--entries", a.log] if a.log else []) + (["--off", "all"] if a.conservative else []) \
        + (["--plain", os.path.abspath(a.plain)] if a.plain else []) + (["--profile", os.path.abspath(a.profile)] if a.profile else [])
    h.update(b"literals read" if a.conservative else b"")
    done = os.path.join(recomp, ".done")
    try:
        with open(done) as f:
            same = f.read() == h.hexdigest()
    except OSError:
        same = False
    if same:
        print("== %s: already recompiled" % title, flush=True)
    else:
        print("== recompiling %s" % title, flush=True)
        if os.path.exists(done):
            os.remove(done)
        r = subprocess.run([program, "recompile", os.path.abspath(a.rom), "--out", recomp, "--jobs", str(a.jobs)] + extra)
        if r.returncode:
            sys.exit(r.returncode)
        with open(done, "w") as f:
            f.write(h.hexdigest())
    apart = buildid.contract(ROOT, recomp)
    if apart:
        sys.exit(apart)

    pic = a.icon
    if not pic and info["icon"]:
        pic = os.path.join(work, "icon.jpg")
        with open(pic, "wb") as f:
            f.write(icon.jpeg(icon.SIZE, icon.SIZE, icon.picture(info["icon"])))
    print("== building the .nro", flush=True)
    files = shaders(cc, work)
    extra = ["-DNDS_REPLAY"] * a.replay + ["-DNDS_SAMPLE", "-DNDS_SAMPLE_LAST=%d" % (1000 * a.sample_last)] * a.sample
    manifest = buildid.make(ROOT, h.hexdigest(), a.rom, recomp, a.opt, cc["gxx"], [cc["compile"] + extra, cc["link"], cc["before"], cc["libs"]])
    tools = hashlib.sha256("\n".join(buildid.tools_id(cc["gxx"], cc["link"] + cc["before"] + cc["libs"])).encode()).hexdigest()[:12]
    write_ninja(os.path.join(build, "build.ninja"), cc, recomp, a.opt, buildid.source(manifest), tools, extra)
    env = dict(os.environ, DEVKITPRO=slashes(cc["dir"]) if cc["kind"] == "devkitpro" else "", NINJA_STATUS="[%f/%t] ")
    r = subprocess.run([nj, "-C", build, "-j", str(a.jobs)], env=env)
    if r.returncode:
        sys.exit(r.returncode)
    if not a.no_rom:
        files["/game.nds"] = os.path.abspath(a.rom)
    game = os.path.join(os.path.abspath(a.out), name)
    os.makedirs(game, exist_ok=True)
    nro.write(os.path.join(build, "game.elf"), os.path.join(game, name + ".nro"), title, "nds-nx", VERSION, pic, files)
    with open(os.path.join(game, "cartridge.txt"), "w", encoding="ascii", errors="replace") as f:
        f.write(info["code"] + "\n")
    kept = buildid.archive(HOME, build, manifest, title)
    print("== build %s (its ELF: %s)" % (manifest["build_id"], kept))
    print("== done: %s" % os.path.join(game, name + ".nro"))
    print("   on the SD card: sdmc:/switch/%s.nro" % name)


if __name__ == "__main__":
    main()
