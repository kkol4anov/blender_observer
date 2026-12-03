"""Minimal binary SDNA fixture. Exercises real Blendlib, not a renderable Blender scene."""
import gzip
import struct


def make_blend(path, libraries=(), compressed=False, version=b'279'):
    def pad(data):
        return data + b'\0' * (-len(data) % 4)
    dna = b'SDNANAME' + struct.pack('<I', 2) + b'name[1024]\0filepath[1024]\0'
    dna = pad(dna) + b'TYPE' + struct.pack('<I', 2) + b'char\0Library\0'
    dna = pad(dna) + b'TLEN' + struct.pack('<HH', 1, 2048)
    dna = pad(dna) + b'STRC' + struct.pack('<IHHHHHH', 1, 1, 2, 0, 0, 0, 1)
    def block(code, payload, pointer=0):
        return struct.pack('<4sIQII', code, len(payload), pointer, 0, 1) + payload
    data = b'BLENDER-v' + version
    for i, raw in enumerate(libraries):
        data += block(b'LI\0\0', raw.encode().ljust(1024, b'\0') + b'\0' * 1024, 4096 * (i + 1))
    data += block(b'DNA1', dna) + struct.pack('<4sIQII', b'ENDB', 0, 0, 0, 0)
    path.write_bytes(gzip.compress(data) if compressed else data)
    return path
