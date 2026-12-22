"""Function discovery and C emission.

The discovery is static: it starts at the entry point (plus extra entries from functions.txt and the overlays'
static initialisers), follows every direct branch and call, and lowers each function it finds into one C function.
Code that can only be reached in ways the analysis does not see (function pointers built at run time, jump tables it
does not recognise) goes to the runtime's interpreter fallback, which records the address in missing_functions.txt
so the next build includes it.
"""
import os
import struct

from . import arm, thumb


class Image:
    """A block of guest code loaded at a fixed address (the static ARM9/ARM7 binary or one overlay)."""

    def __init__(self, name, base, data):
        self.name = name
        self.base = base
        self.data = data

    def contains(self, a, n=1):
        return self.base <= a and a + n <= self.base + len(self.data)

    def u32(self, a):
        return struct.unpack_from("<I", self.data, a - self.base)[0]

    def u16(self, a):
        return struct.unpack_from("<H", self.data, a - self.base)[0]


def fname(addr, is_thumb):
    return "f_%s_%08X" % ("T" if is_thumb else "A", addr)


def decode_at(img, addr, is_thumb):
    if is_thumb:
        nxt = img.u16(addr + 2) if img.contains(addr + 2, 2) else None
        return thumb.decode(img.u16(addr), addr, nxt)
    return arm.decode(img.u32(addr), addr)


class Function:
    def __init__(self, addr, is_thumb):
        self.addr = addr
        self.thumb = is_thumb
        self.insns = {}
        self.labels = set()

    @property
    def name(self):
        return fname(self.addr, self.thumb)


def discover(img, entries, max_insns_per_func=100000):
    """entries: iterable of (addr, is_thumb). Returns {(addr, thumb): Function}."""
    funcs = {}
    queue = list(entries)
    literals = set()
    while queue:
        key = queue.pop()
        addr, t = key
        if key in funcs or not img.contains(addr, 2 if t else 4):
            continue
        f = Function(addr, t)
        funcs[key] = f
        work = [addr]
        while work and len(f.insns) < max_insns_per_func:
            a = work.pop()
            while img.contains(a, 2 if t else 4) and a not in f.insns and a not in literals:
                ins = decode_at(img, a, t)
                f.insns[a] = ins
                lit = getattr(ins, "literal", None)
                if lit is not None:
                    literals.update((lit, lit + 2))
                if ins.call is not None:
                    queue.append((ins.call, ins.call_thumb))
                if ins.branch is not None:
                    if (ins.branch, t) in funcs and ins.branch != addr:
                        pass  # tail call into a known function
                    elif img.contains(ins.branch):
                        f.labels.add(ins.branch)
                        work.append(ins.branch)
                if ins.ends:
                    break
                a += ins.size
    return funcs


def emit_function(f, funcs, img):
    out = ["void %s(Cpu *c) {" % f.name]
    addrs = sorted(f.insns)
    for i, a in enumerate(addrs):
        ins = f.insns[a]
        nxt = a + ins.size
        if a in f.labels or a == f.addr:
            out.append("L_%08X:;" % a)
        out.append("    /* %08X */" % a)
        for line in ins.lines():
            s = line.strip()
            pad = line[:len(line) - len(line.lstrip())]
            if s == "@B":
                tgt = ins.branch
                if tgt in f.insns and tgt in f.labels | {f.addr}:
                    line = pad + "goto L_%08X;" % tgt
                elif (tgt, ins.thumb) in funcs:
                    line = pad + "%s(c); return;" % fname(tgt, ins.thumb)
                else:
                    line = pad + "nds_jump(c, 0x%08Xu); return;" % (tgt | ins.thumb)
            elif s == "@CALL":
                key = (ins.call, ins.call_thumb)
                if key in funcs:
                    call = "%s(c);" % fname(*key)
                else:
                    call = "nds_call_indirect(c, 0x%08Xu, 0x%08Xu);" % (ins.call | ins.call_thumb, nxt)
                line = pad + "%s if (c->r[15] != 0x%08Xu) return;" % (call, nxt)
            out.append("    " + line)
        # fall-through into code that was not decoded as part of this function
        if not ins.ends and (i + 1 == len(addrs) or addrs[i + 1] != nxt):
            out.append("    nds_jump(c, 0x%08Xu); return;" % (nxt | ins.thumb))
    out.append("}")
    return out


def emit_module(img, funcs, out_dir, chunk=500):
    """Writes <module>_N.c files and <module>_table.c (address -> function, sorted for binary search)."""
    os.makedirs(out_dir, exist_ok=True)
    keys = sorted(funcs)
    decls = ["void %s(Cpu *c);" % funcs[k].name for k in keys]
    head = ['#include "nds/recomp.h"', ""] + decls + [""]
    files = []
    for n in range(0, max(len(keys), 1), chunk):
        body = list(head)
        for k in keys[n:n + chunk]:
            body += emit_function(funcs[k], funcs, img) + [""]
        p = os.path.join(out_dir, "%s_%d.c" % (img.name, n // chunk))
        with open(p, "w") as fh:
            fh.write("\n".join(body))
        files.append(p)
    table = ['#include "nds/recomp.h"', ""] + decls + ["",
             "const NdsFunc %s_funcs[] = {" % img.name]
    for k in keys:
        table.append("    {0x%08Xu, %s}," % (k[0] | k[1], funcs[k].name))
    table += ["};", "const unsigned %s_func_count = %d;" % (img.name, len(keys)), ""]
    p = os.path.join(out_dir, "%s_table.c" % img.name)
    with open(p, "w") as fh:
        fh.write("\n".join(table))
    files.append(p)
    unknown = sum(1 for f in funcs.values() for i in f.insns.values() if i.unknown)
    return files, unknown
