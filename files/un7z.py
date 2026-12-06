#!/usr/bin/env python3
"""Minimal 7z extractor (stdlib only): supports LZMA/LZMA2/BCJ(x86)/Copy coders.
Usage: un7z.py ARCHIVE OFFSET OUTDIR [--list]"""
import lzma, os, struct, sys, zlib, io

class R:
    def __init__(s, b): s.b = b; s.p = 0
    def byte(s): v = s.b[s.p]; s.p += 1; return v
    def bytes(s, n): v = s.b[s.p:s.p+n]; s.p += n; return v
    def u32(s): return struct.unpack('<I', s.bytes(4))[0]
    def u64(s): return struct.unpack('<Q', s.bytes(8))[0]
    def num(s):
        first = s.byte(); mask = 0x80; val = 0
        for i in range(8):
            if first & mask == 0:
                high = first & (mask - 1)
                return val | (high << (8 * i))
            val |= s.byte() << (8 * i); mask >>= 1
        return val
    def bits(s, n):
        out = []; m = 0; c = 0
        for _ in range(n):
            if m == 0: c = s.byte(); m = 0x80
            out.append(bool(c & m)); m >>= 1
        return out
    def defbits(s, n):
        a = s.byte()
        return [True]*n if a else s.bits(n)

def digests(r, n):
    d = r.defbits(n)
    return [r.u32() if x else None for x in d]

def pack_info(r):
    pos = r.num(); n = r.num(); sizes = []
    while True:
        t = r.byte()
        if t == 0: break
        if t == 9: sizes = [r.num() for _ in range(n)]
        elif t == 10: digests(r, n)
    return pos, sizes

def folder(r):
    nc = r.num(); coders = []
    for _ in range(nc):
        f = r.byte(); cid = r.bytes(f & 0xF)
        ni, no = (r.num(), r.num()) if f & 0x10 else (1, 1)
        props = r.bytes(r.num()) if f & 0x20 else b''
        coders.append(dict(id=cid.hex(), ni=ni, no=no, props=props))
    tout = sum(c['no'] for c in coders); tin = sum(c['ni'] for c in coders)
    bps = [(r.num(), r.num()) for _ in range(tout - 1)]
    npk = tin - len(bps)
    packed = [r.num() for _ in range(npk)] if npk > 1 else \
        [next(i for i in range(tin) if i not in [b[0] for b in bps])]
    return dict(coders=coders, bps=bps, packed=packed, tout=tout)

def unpack_info(r):
    assert r.byte() == 11
    n = r.num(); assert r.byte() == 0
    fs = [folder(r) for _ in range(n)]
    assert r.byte() == 12
    for f in fs: f['usizes'] = [r.num() for _ in range(f['tout'])]
    while True:
        t = r.byte()
        if t == 0: break
        if t == 10:
            for f, c in zip(fs, digests(r, n)): f['crc'] = c
    for f in fs:
        bound = {b[1] for b in f['bps']}
        f['usize'] = next(f['usizes'][i] for i in range(f['tout']) if i not in bound)
    return fs

def substreams(r, fs):
    nums = [1] * len(fs); sizes = []; t = r.byte()
    if t == 13: nums = [r.num() for _ in fs]; t = r.byte()
    have = t == 9
    for f, k in zip(fs, nums):
        if k == 0: continue
        s = 0; ss = []
        for _ in range(k - 1):
            v = r.num() if have else 0; ss.append(v); s += v
        ss.append(f['usize'] - s); sizes.append(ss)
    if have: t = r.byte()
    while t != 0:
        if t == 10:
            nd = sum(k for f, k in zip(fs, nums) if not (k == 1 and f.get('crc') is not None))
            digests(r, nd)
        t = r.byte()
    return nums, sizes

def streams_info(r):
    pi = None; fs = []; ss = None
    while True:
        t = r.byte()
        if t == 0: break
        if t == 6: pi = pack_info(r)
        elif t == 7: fs = unpack_info(r)
        elif t == 8: ss = substreams(r, fs)
        else: raise ValueError('streams type %d' % t)
    if ss is None: ss = ([1]*len(fs), [[f['usize']] for f in fs])
    return pi, fs, ss

import re
_cand = re.compile(rb'[\xe8\xe9\x80-\x8f]')
def bcj2(main, call, jump, rc, outsize):
    out = bytearray(); prob = [1024]*258
    ci = ji = 0; code = int.from_bytes(rc[0:5], 'big'); ri = 5; rng = 0xFFFFFFFF
    pos = 0; prev = 0; n = len(main)
    while pos < n and len(out) < outsize:
        m = _cand.search(main, pos)
        while m:
            i = m.start(); b = main[i]; pb = main[i-1] if i > pos else prev
            if b in (0xE8, 0xE9) or pb == 0x0F: break
            m = _cand.search(main, i + 1)
        if not m:
            out += main[pos:]; break
        i = m.start(); out += main[pos:i+1]; b = main[i]
        pb = main[i-1] if i > pos else prev; pos = i + 1
        idx = pb if b == 0xE8 else (256 if b == 0xE9 else 257)
        if len(out) >= outsize: break
        p = prob[idx]; bound = (rng >> 11) * p
        if code < bound:
            rng = bound; prob[idx] = p + ((2048 - p) >> 5); bit = 0
        else:
            rng -= bound; code -= bound; prob[idx] = p - (p >> 5); bit = 1
        if rng < (1 << 24):
            rng = (rng << 8) & 0xFFFFFFFF; code = ((code << 8) | rc[ri]) & 0xFFFFFFFF; ri += 1
        if bit:
            if b == 0xE8: src = int.from_bytes(call[ci:ci+4], 'big'); ci += 4
            else: src = int.from_bytes(jump[ji:ji+4], 'big'); ji += 4
            dest = (src - (len(out) + 4)) & 0xFFFFFFFF
            out += dest.to_bytes(4, 'little'); prev = dest >> 24
        else:
            prev = b
    return bytes(out[:outsize])

def lzma_filter(c):
    cid = c['id']; p = c['props']
    if cid == '030101':
        d = p[0]; lc = d % 9; d //= 9; lp = d % 5; pb = d // 5
        return {'id': lzma.FILTER_LZMA1, 'lc': lc, 'lp': lp, 'pb': pb,
                'dict_size': struct.unpack('<I', p[1:5])[0]}
    if cid == '21':
        b = p[0]; ds = 0xFFFFFFFF if b == 40 else (2 | (b & 1)) << (b // 2 + 11)
        return {'id': lzma.FILTER_LZMA2, 'dict_size': ds}
    if cid == '03030103': return {'id': lzma.FILTER_X86}
    raise ValueError('unsupported coder ' + cid)

def decode_folder(fh, base, f, packpos, psizes):
    offs = []; o = packpos
    for s in psizes: offs.append(o); o += s
    def packed(j):
        fh.seek(base + 32 + offs[j]); return fh.read(psizes[j])
    ins = []; outs = []
    for ci_, c in enumerate(f['coders']):
        ins += [ci_]*c['ni']; outs += [ci_]*c['no']
    def first_in(ci_): return ins.index(ci_)
    def first_out(ci_): return outs.index(ci_)
    def get_in(ii):
        for a, b in f['bps']:
            if a == ii: return get_out(b)
        return packed(f['packed'].index(ii))
    def get_out(oi):
        ci_ = outs[oi]; c = f['coders'][ci_]; size = f['usizes'][oi]
        fi = first_in(ci_)
        data = [get_in(fi + k) for k in range(c['ni'])]
        if c['id'] == '0303011b': return bcj2(*data, size)
        if c['id'] == '00': return data[0][:size]
        d = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[lzma_filter(c)])
        return d.decompress(data[0], max_length=size)
    bound = {b for _, b in f['bps']}
    main_out = next(i for i in range(f['tout']) if i not in bound)
    return get_out(main_out)

def folder_stream(fh, base, f, packpos, psizes=None):
    yield decode_folder(fh, base, f, packpos, psizes)

def read_all(gen): return b''.join(gen)

def main():
    path, base, outdir = sys.argv[1], int(sys.argv[2]), sys.argv[3]
    fh = open(path, 'rb'); fh.seek(base)
    sh = fh.read(32); assert sh[:6] == b'7z\xbc\xaf\x27\x1c'
    nho, nhs = struct.unpack('<QQ', sh[12:28])
    fh.seek(base + 32 + nho); hdr = fh.read(nhs)
    while hdr[0] == 0x17:
        r = R(hdr); r.byte(); pi, fs, _ = streams_info(r)
        hdr = decode_folder(fh, base, fs[0], pi[0], pi[1][:len(fs[0]['packed'])])
    r = R(hdr); assert r.byte() == 1
    t = r.byte()
    if t == 2:  # archive properties
        while r.byte(): r.bytes(r.num())
        t = r.byte()
    if t == 3: raise ValueError('additional streams unsupported')
    pi, fs, (nums, sizes) = (None, [], ([], []))
    if t == 4: pi, fs, (nums, sizes) = streams_info(r); t = r.byte()
    files = []
    if t == 5:
        n = r.num(); empty = [False]*n; emptyfile = None; names = []; attrs = [None]*n
        while True:
            pt = r.byte()
            if pt == 0: break
            sz = r.num(); sub = R(r.bytes(sz))
            if pt == 14: empty = sub.bits(n)
            elif pt == 15: emptyfile = sub.bits(sum(empty))
            elif pt == 17:
                assert sub.byte() == 0
                names = sub.b[1:].decode('utf-16-le').split('\0')[:n]
            elif pt == 21:
                d = sub.defbits(n); sub.byte()
                attrs = [sub.u32() if x else None for x in d]
        ei = 0
        for i in range(n):
            isdir = False
            if empty[i]:
                isdir = not (emptyfile and emptyfile[ei]); ei += 1
            if attrs[i] is not None and attrs[i] & 0x10: isdir = True
            files.append(dict(name=names[i].replace('\\', '/'), empty=empty[i], dir=isdir))
    if '--list' in sys.argv:
        for f in fs: print('folder coders:', [c['id'] for c in f['coders']], 'usize', f['usize'])
        for f in files[:40]: print(f)
        print(len(files), 'entries'); return
    outdir = os.path.realpath(outdir)
    def target(name):
        p = os.path.realpath(os.path.join(outdir, name))
        if not p.startswith(outdir + os.sep): raise ValueError('unsafe path ' + name)
        return p
    for f in files:
        if f['dir']: os.makedirs(target(f['name']), exist_ok=True)
        elif f['empty']:
            p = target(f['name']); os.makedirs(os.path.dirname(p), exist_ok=True); open(p, 'wb').close()
    nonempty = iter([f for f in files if not f['empty']])
    packpos = pi[0] if pi else 0; psizes = pi[1] if pi else []; pk = 0
    for fi, f in enumerate(fs):
        pos = packpos + sum(psizes[:pk]); pk += len(f['packed'])
        gen = folder_stream(fh, base, f, pos, psizes[pk-len(f['packed']):pk]); buf = b''
        for size in (sizes[fi] if nums[fi] else []):
            ent = next(nonempty); p = target(ent['name'])
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, 'wb') as o:
                left = size
                while left:
                    if not buf: buf = next(gen)
                    c = buf[:left]; buf = buf[len(c):]; o.write(c); left -= len(c)
            print(ent['name'], file=sys.stderr)
    print('done', file=sys.stderr)

main()
