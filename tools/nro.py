"""A linked program (.elf) → a Switch homebrew (.nro): what devkitPro's elf2nro, nacptool and
build_romfs do, here in Python so that a build needs none of them.

    write(elf, out, title, author, version, icon, files)      files: {"/path/in/romfs": path or bytes}
"""
import os
import struct


def up(n, to):
    return (n + to - 1) // to * to


def nacp(title, author, version):
    """What the Homebrew Menu shows: the title in all the languages, and the defaults of a homebrew."""
    b = bytearray(0x4000)

    def text(s, n):                                    # cut on a whole character, always ended by a zero
        return s.encode()[:n - 1].decode("utf-8", "ignore").encode().ljust(n, b"\0")
    for i in range(12):
        b[i * 0x300:i * 0x300 + 0x300] = text(title, 0x200) + text(author, 0x100)
    b[0x3024:0x3026], b[0x302C:0x302E] = b"\0\1", b"\xFF\x0B"
    b[0x3036] = 1
    b[0x3040:0x3060] = bytes.fromhex("0cffff0aff0c0c0c0c0c0d0d") + b"\xFF" * 20
    b[0x3060:0x3070] = text(version, 16)
    struct.pack_into("<Q", b, 0x3080, 0x3E00000)
    struct.pack_into("<Q", b, 0x3088, 0x180000)
    b[0x30F0:0x30F2] = b"\2\1"
    return bytes(b)


def romfs(files):
    """The image as a list of parts (bytes, or a file's path and size), and its size."""
    dirs = {"/": []}                                   # a directory: its subdirectories; the root first
    for f in sorted(files):
        d = "/"
        for part in f.strip("/").split("/")[:-1]:
            sub = d.rstrip("/") + "/" + part
            if sub not in dirs:
                dirs[sub] = []
                dirs[d].append(sub)
            d = sub

    def parent(p):
        return os.path.dirname(p.rstrip("/")) or "/"

    def buckets(n):
        if n < 3:
            return 3
        if n < 19:
            return n | 1
        while any(n % p == 0 for p in (2, 3, 5, 7, 11, 13, 17)):
            n += 1
        return n

    def key(at, name):
        h = at ^ 123456789
        for c in name:
            h = (h >> 5 | h << 27) & 0xFFFFFFFF ^ c
        return h

    none = 0xFFFFFFFF
    name = {p: os.path.basename(p.rstrip("/")).encode() for p in [*dirs, *files]}
    dorder, forder = sorted(dirs), sorted(files)
    dat, at = {}, 0
    for d in dorder:
        dat[d], at = at, at + 0x18 + up(len(name[d]), 4)
    dsize = at
    fat, at = {}, 0
    for f in forder:
        fat[f], at = at, at + 0x20 + up(len(name[f]), 4)
    fsize = at
    sizes = {f: len(v) if isinstance(v, bytes) else os.path.getsize(v) for f, v in files.items()}
    place, at = {}, 0
    for f in forder:
        at = up(at, 16)
        place[f], at = at, at + sizes[f]
    data = at

    def after(p, group):                               # the next one in the same directory
        i = group.index(p) + 1
        return group[i] if i < len(group) else None

    def table(order, offs, entry):
        heads, out = [none] * buckets(len(order)), b""
        for p in order:
            up_ = dat[parent(p)] if p != "/" else 0
            k = key(up_, name[p]) % len(heads)
            out += entry(p, up_, heads[k]) + name[p].ljust(up(len(name[p]), 4), b"\0")
            heads[k] = offs[p]
        return struct.pack("<%dI" % len(heads), *heads), out

    in_dir = {d: [f for f in forder if parent(f) == d] for d in dorder}
    subs = {d: sorted(dirs[d]) for d in dorder}

    def dir_entry(d, p, chain):
        s = after(d, subs[parent(d)]) if d != "/" else None
        return struct.pack("<6I", p, dat[s] if s else none, dat[subs[d][0]] if subs[d] else none,
                           fat[in_dir[d][0]] if in_dir[d] else none, chain, len(name[d]))

    def file_entry(f, p, chain):
        s = after(f, in_dir[parent(f)])
        return struct.pack("<IIQQII", p, fat[s] if s else none, place[f], sizes[f], chain, len(name[f]))

    dhash, dtable = table(dorder, dat, dir_entry)
    fhash, ftable = table(forder, fat, file_entry)
    assert (len(dtable), len(ftable)) == (dsize, fsize)
    o = up(0x200 + data, 4)
    head = [0x50]
    for t in (dhash, dtable, fhash, ftable):
        head += [o, len(t)]
        o += len(t)
    parts, at = [struct.pack("<10Q", *head, 0x200).ljust(0x200, b"\0")], 0
    for f in forder:
        parts += [bytes(place[f] - at), files[f]]
        at = place[f] + sizes[f]
    parts += [bytes(up(0x200 + data, 4) - 0x200 - at), dhash, dtable, fhash, ftable]
    return parts, o


def program(elf):
    """The .nro without its assets."""
    if elf[:6] != b"\x7fELF\2\1":
        raise ValueError("not a 64-bit little-endian ELF")
    phoff, shoff = struct.unpack_from("<QQ", elf, 0x20)
    phentsize, phnum, shentsize, shnum = struct.unpack_from("<4H", elf, 0x36)
    segs = []
    for i in range(phnum):
        kind, _, off, va, _, fsize, msize, _ = struct.unpack_from("<IIQQQQQQ", elf, phoff + i * phentsize)
        if kind == 1:
            segs.append((off, va, fsize, msize))
    if len(segs) != 3 or segs[0][1] != 0:
        raise ValueError("the program has not the three segments of a .nro")
    out = bytearray()
    where = []
    for off, va, fsize, _ in segs:
        out += bytes(va - len(out)) + elf[off:off + fsize]
        out += bytes(up(len(out), 0x1000) - len(out))
        where += [va, len(out) - va]
    bss = up(segs[2][1] + segs[2][3], 0x1000) - len(out)
    build = b""
    for i in range(shnum):
        _, kind, _, _, off, size = struct.unpack_from("<IIQQQQ", elf, shoff + i * shentsize)
        if kind == 7 and elf[off + 12:off + 16] == b"GNU\0" and struct.unpack_from("<I", elf, off + 8)[0] == 3:
            build = elf[off + 16:off + size][:32]
    out[0x10:0x80] = struct.pack("<4sIII6III32s32x", b"NRO0", 0, len(out), 0, *where, bss, 0, build)
    return bytes(out)


def write(elf, out, title, author, version, icon=None, files=None):
    with open(elf, "rb") as f:
        code = program(f.read())
    pic = b""
    if icon:
        with open(icon, "rb") as f:
            pic = f.read()
    info = nacp(title, author, version)
    parts, size = romfs(files) if files else ([], 0)
    a = 0x38
    b = a + len(pic)
    c = b + len(info)
    with open(out + ".part", "wb") as f:
        f.write(code)
        f.write(struct.pack("<4sI6Q", b"ASET", 0, a, len(pic), b, len(info), c, size) + pic + info)
        for p in parts:
            if isinstance(p, bytes):
                f.write(p)
                continue
            with open(p, "rb") as g:
                while chunk := g.read(1 << 20):
                    f.write(chunk)
        if f.tell() != len(code) + c + size:
            raise OSError("a file changed while the .nro was being written")
    os.replace(out + ".part", out)
