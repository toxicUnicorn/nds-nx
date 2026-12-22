"""python -m tools.recomp games/<name> [--cpu arm9|arm7] [--out games/<name>/gen]

Recompiles the static binary and every overlay of one CPU into C.
Extra entry points: games/<name>/functions.txt, one "<hex address> [thumb]" per line.
"""
import argparse
import json
import os

from .gen import Image, discover, emit_module


def read_entries(path):
    entries = []
    if os.path.exists(path):
        for line in open(path):
            parts = line.split("#")[0].split()
            if parts:
                a = int(parts[0], 16)
                t = len(parts) > 1 and parts[1].lower().startswith("t") or bool(a & 1)
                entries.append((a & ~1, t))
    return entries


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("game")
    ap.add_argument("--cpu", choices=["arm9", "arm7"], default="arm9")
    ap.add_argument("--out")
    a = ap.parse_args()
    info = json.load(open(os.path.join(a.game, "info.json")))
    out = a.out or os.path.join(a.game, "gen", a.cpu)
    cpu = info[a.cpu]
    extra = read_entries(os.path.join(a.game, "functions.txt"))

    data = open(os.path.join(a.game, "%s.bin" % a.cpu), "rb").read()
    img = Image(a.cpu, cpu["ram"], data)
    funcs = discover(img, [(cpu["entry"], False)] + [e for e in extra if img.contains(e[0])])
    files, unk = emit_module(img, funcs, out)
    modules = [(a.cpu, cpu["ram"], len(data), 1)]
    print("%s: %d functions, %d instructions left to the interpreter" % (a.cpu, len(funcs), unk))

    # Overlays share RAM with each other: each one is its own module, registered when the game loads it.
    for ov in info["overlays"][a.cpu]:
        name = "ov%s_%04d" % (a.cpu[-1], ov["id"])
        data = open(os.path.join(a.game, "overlays", name + ".bin"), "rb").read()
        oimg = Image(name, ov["ram"], data)
        entries = [e for e in extra if oimg.contains(e[0])]
        # static initialisers: a table of function pointers between sinit_start and sinit_end
        for p in range(ov["sinit_start"], ov["sinit_end"], 4):
            if oimg.contains(p, 4):
                fp = oimg.u32(p)
                if fp:
                    entries.append((fp & ~1, bool(fp & 1)))
        ofuncs = discover(oimg, entries)
        _, ounk = emit_module(oimg, ofuncs, out)
        modules.append((name, ov["ram"], len(data), 0))
        print("%s: %d functions, %d instructions left to the interpreter" % (name, len(ofuncs), ounk))

    write_modules(out, a.cpu, modules)


def write_modules(out, cpu, modules):
    """modules.c: registers the static binary (active) and the overlays (inactive until loaded)."""
    lines = ['#include "nds/recomp.h"', ""]
    for name, _, _, _ in modules:
        lines += ["extern const NdsFunc %s_funcs[];" % name, "extern const unsigned %s_func_count;" % name]
    lines += ["", "void nds_register_%s(void) {" % cpu]
    for name, ram, size, active in modules:
        lines.append("    static NdsModule m_%s = {\"%s\", %s_funcs, 0, 0x%08Xu, 0x%Xu, %d};"
                     % (name, name, name, ram, size, active))
        lines.append("    m_%s.count = %s_func_count; nds_register_module(&m_%s);" % (name, name, name))
    lines.append("}")
    with open(os.path.join(out, "modules.c"), "w") as fh:
        fh.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
