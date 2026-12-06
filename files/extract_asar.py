#!/usr/bin/env python3
"""Extract an Electron app.asar (stdlib only). Unpacked entries are skipped
(they live in app.asar.unpacked and are copied separately).
Usage: extract_asar.py APP.asar OUTDIR"""
import json, os, struct, sys

src, dst = sys.argv[1], os.path.realpath(sys.argv[2])
f = open(src, 'rb')
d = f.read(16)
header_size = struct.unpack('<I', d[4:8])[0]
json_len = struct.unpack('<I', d[12:16])[0]
header = json.loads(f.read(json_len))
base = 8 + header_size

def walk(node, path):
    for name, v in node.get('files', {}).items():
        q = os.path.realpath(os.path.join(path, name))
        if not q.startswith(dst + os.sep):
            raise SystemExit('unsafe path in asar: ' + name)
        if 'files' in v:
            os.makedirs(q, exist_ok=True)
            walk(v, q)
        elif v.get('unpacked') or 'link' in v:
            continue
        else:
            f.seek(base + int(v['offset']))
            with open(q, 'wb') as o:
                o.write(f.read(v['size']))
            if v.get('executable'):
                os.chmod(q, 0o755)

os.makedirs(dst, exist_ok=True)
walk(header, dst)
