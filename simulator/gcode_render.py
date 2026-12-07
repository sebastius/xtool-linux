#!/usr/bin/env python3
"""Decode an uploaded xTool job and draw its G-code as SVG (stdlib only).

Usage as a tool:  gcode_render.py JOBFILE [OUT.svg]
"""
import gzip, io, re, sys, tarfile, zipfile

WORD = re.compile(r'([A-Za-z])\s*([-+]?(?:\d+\.?\d*|\.\d+))')


def unpack_job(data):
    """Members [(name, bytes)] of a tar job archive, or None if it is not one."""
    if len(data) > 262 and data[257:262] == b'ustar':
        try:
            with tarfile.open(fileobj=io.BytesIO(data)) as t:
                return [(m.name, t.extractfile(m).read()) for m in t.getmembers() if m.isfile()]
        except tarfile.TarError:
            return None
    return None


def decode_job(data):
    """Return the G-code text of a job upload, or None if the format is unknown."""
    if not data:
        return ''
    if data[:2] == b'\x1f\x8b':
        try:
            return decode_job(gzip.decompress(data))
        except OSError:
            return None
    members = unpack_job(data)
    if members is not None:
        # xTool's .xf job is a tar archive: motion.gcode (the job), border.gcode (framing),
        # description.json and preview.jpg
        gcodes = [(n, b) for n, b in members if n.lower().endswith(('.gcode', '.nc', '.txt'))]
        gcodes.sort(key=lambda nb: (not nb[0].endswith('motion.gcode'), nb[0]))
        texts = [decode_job(b) for _, b in gcodes[:1]]
        return texts[0] if texts and texts[0] is not None else None
    if data[:4] == b'PK\x03\x04':
        try:
            z = zipfile.ZipFile(io.BytesIO(data))
            names = sorted(z.namelist(), key=lambda n: (not n.lower().endswith(('.gcode', '.nc', '.txt')), n))
            parts = [z.read(n).decode('utf-8', 'replace') for n in names if not n.endswith('/')]
            return '\n'.join(parts)
        except zipfile.BadZipFile:
            return None
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        return None
    printable = sum(ch.isprintable() or ch in '\r\n\t' for ch in text[:4096])
    return text if printable > 0.95 * min(len(text), 4096) else None


def parse(text):
    """Yield segments (x0, y0, x1, y1, power, rapid) from G-code."""
    x = y = 0.0
    absolute = True
    power = 0.0
    laser_on = False
    feed_cmd = 0
    for raw in text.splitlines():
        line = raw.split(';', 1)[0].strip()
        if not line or line.startswith('#'):   # xTool writes comments as '# ...'
            continue
        words = WORD.findall(line)
        if not words:
            continue
        vals = {}
        cmds = []
        for letter, num in words:
            letter = letter.upper()
            if letter in 'GM':
                cmds.append(f'{letter}{int(float(num))}')
            else:
                vals[letter] = float(num)
        for c in cmds:
            if c == 'G90': absolute = True
            elif c == 'G91': absolute = False
            elif c in ('M3', 'M4'): laser_on = True
            elif c == 'M5': laser_on = False
            elif c in ('G0', 'G1', 'G2', 'G3'): feed_cmd = int(c[1:])
        if 'S' in vals:
            power = vals['S']
        if 'X' in vals or 'Y' in vals:
            nx = vals.get('X', 0 if not absolute else x)
            ny = vals.get('Y', 0 if not absolute else y)
            if not absolute:
                nx, ny = x + nx, y + ny
            rapid = feed_cmd == 0
            yield (x, y, nx, ny, power if (laser_on or not rapid) else 0.0, rapid)
            x, y = nx, ny


def color(p, pmax):
    t = 0 if pmax <= 0 else max(0.0, min(1.0, p / pmax))
    r = int(255 * t)
    g = int(80 * (1 - t))
    b = int(200 * (1 - t))
    return f'#{r:02x}{g:02x}{b:02x}'


def render_svg(text, title='job'):
    segs = list(parse(text))
    if not segs:
        return ('<svg xmlns="http://www.w3.org/2000/svg" width="400" height="80">'
                f'<text x="10" y="40">{title}: no moves found</text></svg>'), 'no moves'
    xs = [s[0] for s in segs] + [s[2] for s in segs]
    ys = [s[1] for s in segs] + [s[3] for s in segs]
    minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
    w, h = max(maxx - minx, 1.0), max(maxy - miny, 1.0)
    pad = max(w, h) * 0.05
    pmax = max((s[4] for s in segs), default=0) or 1
    burn = [s for s in segs if not s[5] and s[4] > 0]
    travel = [s for s in segs if s[5] or s[4] <= 0]
    sw = max(w, h) / 800
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{minx - pad} {miny - pad} {w + 2 * pad} {h + 2 * pad}" '
           f'width="900" height="{int(900 * (h + 2 * pad) / (w + 2 * pad))}" style="background:#fff">',
           f'<title>{title}</title>',
           f'<g fill="none" stroke-linecap="round">']  # xTool machines: origin top-left, Y down
    if travel:
        d = ''.join(f'M{a:.3f} {b:.3f}L{c:.3f} {e:.3f}' for a, b, c, e, _, _ in travel)
        out.append(f'<path d="{d}" stroke="#bbb" stroke-width="{sw:.4f}" stroke-dasharray="{sw * 4:.4f}"/>')
    groups = {}
    for s in burn:
        groups.setdefault(color(s[4], pmax), []).append(s)
    for col, ss in groups.items():
        d = ''.join(f'M{a:.3f} {b:.3f}L{c:.3f} {e:.3f}' for a, b, c, e, _, _ in ss)
        out.append(f'<path d="{d}" stroke="{col}" stroke-width="{sw * 2:.4f}"/>')
    out.append('</g></svg>')
    stats = (f'{len(burn)} laser moves, {len(travel)} travel moves, '
             f'area {w:.1f} x {h:.1f} mm, max power S{pmax:g}')
    return '\n'.join(out), stats


if __name__ == '__main__':
    data = open(sys.argv[1], 'rb').read()
    text = decode_job(data)
    if text is None:
        sys.exit('unknown job format')
    svg, stats = render_svg(text, title=sys.argv[1])
    out = sys.argv[2] if len(sys.argv) > 2 else sys.argv[1] + '.svg'
    open(out, 'w', encoding='utf-8').write(svg)
    print(stats, '->', out)
