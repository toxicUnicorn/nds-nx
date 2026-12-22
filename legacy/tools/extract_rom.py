#!/usr/bin/env python3
"""Unpack your own NDS dump (.nds) into games/<name>/.

Writes:
  header.bin, arm9.bin (decompressed), arm7.bin, overlays/ov9_XXXX.bin, overlays/ov7_XXXX.bin,
  nitrofs/ (the cartridge's file system), banner.bin, info.json (addresses, entry points, overlay table)

Usage: python tools/extract_rom.py <game.nds> games/<name>
"""
import argparse
import json
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import blz  # noqa: E402

NITROCODE = 0xDEC00621
MODULE_PARAMS_MAGIC = struct.pack("<II", 0x2106C0DE, 0xDEC00621)


def crc16(data: bytes, crc: int = 0xFFFF) -> int:
    """CRC-16/MODBUS, as used for the DS header checksum at 0x15E."""
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


class Header:
    def __init__(self, rom: bytes):
        if len(rom) < 0x200:
            raise ValueError("file too small to be an NDS ROM")
        h = rom[:0x200]
        self.raw = h
        self.title = h[0:12].rstrip(b"\0").decode("ascii", "replace")
        self.gamecode = h[12:16].decode("ascii", "replace")
        self.maker = h[16:18].decode("ascii", "replace")
        self.unitcode = h[0x12]
        (self.arm9_off, self.arm9_entry, self.arm9_ram, self.arm9_size,
         self.arm7_off, self.arm7_entry, self.arm7_ram, self.arm7_size,
         self.fnt_off, self.fnt_size, self.fat_off, self.fat_size,
         self.ov9_off, self.ov9_size, self.ov7_off, self.ov7_size) = struct.unpack_from("<16I", h, 0x20)
        self.banner_off = struct.unpack_from("<I", h, 0x68)[0]
        self.header_crc = struct.unpack_from("<H", h, 0x15E)[0]
        self.crc_ok = crc16(h[:0x15E]) == self.header_crc


def read_fat(rom, hdr):
    n = hdr.fat_size // 8
    return [struct.unpack_from("<II", rom, hdr.fat_off + i * 8) for i in range(n)]


def walk_fnt(rom, hdr, fat):
    """Yields (path, file_id) for every file in the NitroFS tree."""
    base = hdr.fnt_off
    if hdr.fnt_size == 0:
        return

    def walk(dir_id, prefix):
        entry = base + (dir_id & 0xFFF) * 8
        sub_off, first_file, _ = struct.unpack_from("<IHH", rom, entry)
        p = base + sub_off
        fid = first_file
        while True:
            t = rom[p]
            p += 1
            if t == 0:
                break
            name = rom[p:p + (t & 0x7F)].decode("latin-1")
            p += t & 0x7F
            if t & 0x80:
                sub = struct.unpack_from("<H", rom, p)[0]
                p += 2
                yield from walk(sub, prefix + name + "/")
            else:
                yield prefix + name, fid
                fid += 1

    yield from walk(0xF000, "")


def read_overlays(rom, table_off, table_size, fat):
    ovs = []
    for i in range(table_size // 32):
        ov_id, ram, size, bss, sinit_s, sinit_e, file_id, flags = struct.unpack_from("<8I", rom, table_off + i * 32)
        start, end = fat[file_id]
        ovs.append({
            "id": ov_id, "ram": ram, "ram_size": size, "bss_size": bss,
            "sinit_start": sinit_s, "sinit_end": sinit_e, "file_id": file_id,
            "compressed": bool(flags & 0x01000000), "compressed_size": flags & 0xFFFFFF,
            "data": rom[start:end],
        })
    return ovs


def decompress_arm9(arm9: bytes, ram: int) -> (bytes, bool):
    """The SDK's module params tell whether the static ARM9 binary is BLZ-compressed."""
    # ModuleParams: +0x14 compressed static end, +0x18 SDK version, +0x1C magic (2106C0DE DEC00621)
    i = arm9.find(MODULE_PARAMS_MAGIC)
    if i < 0x1C:
        return arm9, False
    comp_end = struct.unpack_from("<I", arm9, i - 8)[0]
    if comp_end == 0:
        return arm9, False
    end = comp_end - ram
    if not (0 < end <= len(arm9)):
        return arm9, False
    out = blz.decompress(arm9[:end]) + arm9[end:]
    # mark as decompressed so the game's own startup does not decompress again
    out = bytearray(out)
    j = out.find(MODULE_PARAMS_MAGIC)
    struct.pack_into("<I", out, j - 8, 0)
    return bytes(out), True


def extract(rom_path, out_dir):
    with open(rom_path, "rb") as f:
        rom = f.read()
    hdr = Header(rom)
    os.makedirs(os.path.join(out_dir, "overlays"), exist_ok=True)
    os.makedirs(os.path.join(out_dir, "nitrofs"), exist_ok=True)

    def write(name, data):
        with open(os.path.join(out_dir, name), "wb") as f:
            f.write(data)

    write("header.bin", hdr.raw)
    arm9 = rom[hdr.arm9_off:hdr.arm9_off + hdr.arm9_size]
    # the 12-byte nitrocode footer (with the module params offset) follows the ARM9 binary
    tail = rom[hdr.arm9_off + hdr.arm9_size:hdr.arm9_off + hdr.arm9_size + 12]
    if len(tail) == 12 and struct.unpack_from("<I", tail)[0] == NITROCODE:
        write("arm9_footer.bin", tail)
    arm9, arm9_was_compressed = decompress_arm9(arm9, hdr.arm9_ram)
    write("arm9.bin", arm9)
    write("arm7.bin", rom[hdr.arm7_off:hdr.arm7_off + hdr.arm7_size])
    if hdr.banner_off:
        write("banner.bin", rom[hdr.banner_off:hdr.banner_off + 0x840])

    fat = read_fat(rom, hdr)
    info_ovs = {}
    for cpu, off, size in (("arm9", hdr.ov9_off, hdr.ov9_size), ("arm7", hdr.ov7_off, hdr.ov7_size)):
        lst = []
        for ov in read_overlays(rom, off, size, fat) if size else []:
            data = ov.pop("data")
            if ov["compressed"]:
                data = blz.decompress(data)
            write(os.path.join("overlays", "ov%s_%04d.bin" % (cpu[-1], ov["id"])), data)
            lst.append(ov)
        info_ovs[cpu] = lst

    files = 0
    for path, fid in walk_fnt(rom, hdr, fat):
        start, end = fat[fid]
        dst = os.path.join(out_dir, "nitrofs", *path.split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "wb") as f:
            f.write(rom[start:end])
        files += 1

    info = {
        "title": hdr.title, "gamecode": hdr.gamecode, "maker": hdr.maker,
        "unitcode": hdr.unitcode, "header_crc_ok": hdr.crc_ok,
        "arm9": {"entry": hdr.arm9_entry, "ram": hdr.arm9_ram, "size": len(arm9),
                 "was_compressed": arm9_was_compressed},
        "arm7": {"entry": hdr.arm7_entry, "ram": hdr.arm7_ram, "size": hdr.arm7_size},
        "overlays": info_ovs, "nitrofs_files": files,
    }
    with open(os.path.join(out_dir, "info.json"), "w") as f:
        json.dump(info, f, indent=2)
    return info


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("rom")
    ap.add_argument("out")
    a = ap.parse_args()
    info = extract(a.rom, a.out)
    print("%s [%s]: ARM9 %d bytes @ %08X, ARM7 %d bytes @ %08X, %d+%d overlays, %d files" % (
        info["title"], info["gamecode"], info["arm9"]["size"], info["arm9"]["ram"],
        info["arm7"]["size"], info["arm7"]["ram"], len(info["overlays"]["arm9"]),
        len(info["overlays"]["arm7"]), info["nitrofs_files"]))
    if not info["header_crc_ok"]:
        print("warning: header CRC does not match; is this a good dump?")


if __name__ == "__main__":
    main()
