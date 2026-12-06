#!/usr/bin/env python3
"""Convert the largest image in a Windows .ico file to PNG (stdlib only).
Usage: ico2png.py INPUT.ico OUTPUT.png"""
import struct, sys, zlib

data = open(sys.argv[1], 'rb').read()
count = struct.unpack('<H', data[4:6])[0]
best = None
for i in range(count):
    e = data[6 + 16 * i: 22 + 16 * i]
    w, h = e[0] or 256, e[1] or 256
    size, off = struct.unpack('<II', e[8:16])
    if best is None or w * h > best[0] * best[1]:
        best = (w, h, data[off:off + size])
w, h, img = best
if img[:8] == b'\x89PNG\r\n\x1a\n':
    open(sys.argv[2], 'wb').write(img)
    sys.exit(0)

hdr = struct.unpack('<IiiHHI', img[:20])
bpp = hdr[4]
if bpp != 32:
    sys.exit('unsupported icon bit depth %d' % bpp)
pix = img[hdr[0]:]
stride = w * 4
raw = bytearray()
for y in range(h):
    row = pix[(h - 1 - y) * stride:(h - y) * stride]  # bottom-up BGRA
    raw.append(0)
    for x in range(w):
        b, g, r, a = row[4 * x:4 * x + 4]
        raw += bytes((r, g, b, a))

def chunk(t, d):
    return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)

png = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0)) \
    + chunk(b'IDAT', zlib.compress(bytes(raw), 9)) + chunk(b'IEND', b'')
open(sys.argv[2], 'wb').write(png)
