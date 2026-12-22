"""Builds a tiny synthetic NDS ROM (no Nintendo code) for the tests: ARM9 code that calls a Thumb function,
runs a loop and exits with 5 + 7 + (10 + 9 + ... + 1) = 67 through the test-only SWI 0xFF."""
import os
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
from extract_rom import crc16  # noqa: E402

EXPECTED_EXIT = 67

ARM9 = struct.pack("<15I",
    0xE3A00005,  # 00 mov r0, #5
    0xE3A01007,  # 04 mov r1, #7
    0xFA00000A,  # 08 blx 0x38 (Thumb)
    0xE3A02000,  # 0C mov r2, #0
    0xE3A0300A,  # 10 mov r3, #10
    0xE0822003,  # 14 loop: add r2, r2, r3
    0xE2533001,  # 18 subs r3, r3, #1
    0x1AFFFFFC,  # 1C bne loop
    0xE0800002,  # 20 add r0, r0, r2
    0xEF0000FF,  # 24 swi 0xFF (test exit)
    0xEAFFFFFE,  # 28 b .
    0, 0, 0,     # 2C..34
    0x47701840,  # 38 Thumb: adds r0, r0, r1 ; bx lr
)
ARM7 = struct.pack("<I", 0xEAFFFFFE)  # b .


def build():
    rom = bytearray(0x200)
    arm9_off = 0x200
    rom += ARM9
    arm7_off = len(rom)
    rom += ARM7
    # NitroFS: root dir with one subdir "data" holding "hello.txt"
    fnt_off = len(rom)
    root_sub = bytes([0x84]) + b"data" + struct.pack("<H", 0xF001) + b"\0"
    data_sub = bytes([9]) + b"hello.txt" + b"\0"
    fnt_main = 2 * 8
    fnt = struct.pack("<IHH", fnt_main, 0, 2) + struct.pack("<IHH", fnt_main + len(root_sub), 0, 0xF000) + root_sub + data_sub
    rom += fnt
    file_data = b"hello from nitrofs\n"
    fat_off = len(rom)
    file_off = fat_off + 8
    rom += struct.pack("<II", file_off, file_off + len(file_data)) + file_data
    struct.pack_into("<12s4s2s", rom, 0, b"TESTROM", b"TEST", b"00")
    struct.pack_into("<16I", rom, 0x20,
                     arm9_off, 0x02000000, 0x02000000, len(ARM9),
                     arm7_off, 0x02380000, 0x02380000, len(ARM7),
                     fnt_off, len(fnt), fat_off, 8, 0, 0, 0, 0)
    struct.pack_into("<H", rom, 0x15E, crc16(bytes(rom[:0x15E])))
    return bytes(rom)


if __name__ == "__main__":
    with open(sys.argv[1], "wb") as f:
        f.write(build())
