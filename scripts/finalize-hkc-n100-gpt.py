#!/usr/bin/env python3
"""Complete both GPT copies in the dedicated generated regular image file."""
from pathlib import Path
import stat
import struct
import sys
import uuid
import zlib

EXPECTED = {1: (512, 131072), 2: (132096, 1835008), 128: (34, 478)}


def finalize(path):
    path = Path(path)
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError('Only a generated regular image file is accepted')
    size = path.stat().st_size
    if size != (1967104 + 63) * 512:
        raise ValueError('Unexpected N100 image length')
    with path.open('r+b') as f:
        f.seek(512)
        header = bytearray(f.read(512))
        if header[:8] != b'EFI PART':
            raise ValueError('Missing primary GPT')
        saved_crc = struct.unpack_from('<I', header, 16)[0]
        struct.pack_into('<I', header, 16, 0)
        if zlib.crc32(header[:92]) != saved_crc:
            raise ValueError('Invalid primary GPT header CRC')
        if struct.unpack_from('<QIII', header, 72)[:3] != (2, 128, 128):
            raise ValueError('Unexpected GPT entries')
        f.seek(1024)
        entries = f.read(16384)
        if zlib.crc32(entries) != struct.unpack_from('<I', header, 88)[0]:
            raise ValueError('Invalid GPT entry CRC')
        parts = {}
        for i in range(128):
            e = entries[i * 128:(i + 1) * 128]
            if e[:16] != bytes(16):
                start, end = struct.unpack_from('<QQ', e, 32)
                parts[i + 1] = (start, end - start + 1)
        if parts != EXPECTED:
            raise ValueError('N100 partition geometry changed: ' + str(parts))
        for number, kind in ((1, 'c12a7328-f81f-11d2-ba4b-00a0c93ec93b'),
                             (2, 'ebd0a0a2-b9e5-4433-87c0-68b6b72699c7'),
                             (128, '21686148-6449-6e6f-744e-656564454649')):
            offset = (number - 1) * 128
            if entries[offset:offset + 16] != uuid.UUID(kind).bytes_le:
                raise ValueError('Unexpected GPT partition type')
        last = size // 512 - 1
        struct.pack_into('<QQQQ', header, 24, 1, last, 34, last - 33)
        struct.pack_into('<I', header, 16, zlib.crc32(header[:92]))
        f.seek(512)
        f.write(header)
        alternate = bytearray(header)
        struct.pack_into('<QQ', alternate, 24, last, 1)
        struct.pack_into('<Q', alternate, 72, last - 32)
        struct.pack_into('<I', alternate, 16, 0)
        struct.pack_into('<I', alternate, 16, zlib.crc32(alternate[:92]))
        f.seek((last - 32) * 512)
        f.write(entries)
        f.write(alternate)
        # Preserve the generated disk signature and GRUB embedding area.
        f.seek(458)
        f.write(struct.pack('<I', min(last, 0xffffffff)))
    return last


if __name__ == '__main__':
    print('Completed N100 primary/alternate GPT, final LBA', finalize(sys.argv[1]))
