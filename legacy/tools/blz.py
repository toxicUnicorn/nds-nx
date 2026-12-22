"""Backward LZ (BLZ) decompression, used by the ARM9 binary and overlays of many DS games.

Format (read from the end of the buffer):
  u32 at -8: bits 0-23 = length of the compressed region (incl. footer), bits 24-31 = footer length
  u32 at -4: how many bytes longer the decompressed data is
Data is read and written backwards; a flag byte precedes 8 tokens (MSB first).
A set bit is a back-reference: 16-bit big-endian value, length = (v >> 12) + 3, distance = (v & 0xFFF) + 3.
"""
import struct


class BLZError(ValueError):
    pass


def decompress(data: bytes) -> bytes:
    if len(data) < 8:
        raise BLZError("buffer too small for a BLZ footer")
    hdr, inc_len = struct.unpack_from("<II", data, len(data) - 8)
    if inc_len == 0:
        return bytes(data)
    hdr_len = hdr >> 24
    enc_len = hdr & 0xFFFFFF
    if hdr_len < 8 or enc_len < hdr_len or enc_len > len(data):
        raise BLZError("bad BLZ footer")
    dec_len = len(data) - enc_len          # uncompressed prefix
    out = bytearray(len(data) + inc_len)
    out[:len(data)] = data
    pak = len(data) - hdr_len              # end of compressed stream
    raw = len(out)                         # end of output
    while raw > dec_len and pak > dec_len:
        pak -= 1
        flags = data[pak]
        for _ in range(8):
            if raw <= dec_len or pak <= dec_len:
                break
            if flags & 0x80:
                if pak - 2 < dec_len:
                    raise BLZError("truncated back-reference")
                v = (data[pak - 1] << 8) | data[pak - 2]
                pak -= 2
                length = (v >> 12) + 3
                dist = (v & 0xFFF) + 3
                for _ in range(length):
                    if raw <= dec_len:
                        break
                    raw -= 1
                    if raw + dist >= len(out):
                        raise BLZError("back-reference past the end")
                    out[raw] = out[raw + dist]
            else:
                pak -= 1
                raw -= 1
                out[raw] = data[pak]
            flags = (flags << 1) & 0xFF
    return bytes(out)
