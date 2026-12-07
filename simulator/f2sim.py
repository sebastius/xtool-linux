#!/usr/bin/env python3
"""xTool F2 Ultra simulator for testing xTool Studio without a machine.

Speaks the machine's local network API as xTool Studio uses it:
  protocol V2 (default, what current firmware uses; see f2sim_v2.py):
  * UDP   :25353/:25454  encrypted discovery
  * WSS   :28900  framed JSON commands, file transfer, pairing
  protocol V1 (legacy, --protocol v1):
  * WS    :8081  status channel ("ping"/"pong" heartbeat, STATUS_CONTROLLER frames)
  always:
  * HTTP  :8080  REST API (/system, /device, /processing, ...); V2 also reads /system?action=version_v2 here
  * HTTP  :8329  camera (/snap returns a test image)

Uploaded jobs are saved to the output directory and drawn as SVG.
Python standard library only.

Usage:
  f2sim.py [--host 127.0.0.2] [--out ./f2sim-out] [--auto-start SECONDS]
Then in xTool Studio: connect device -> IP connection -> 127.0.0.2
Type 'help' in the simulator console for commands (start, pause, cover open, ...).
"""
import argparse, base64, hashlib, http.server, json, os, socket, socketserver, struct, sys
import threading, time, urllib.parse, zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gcode_render  # noqa: E402

DEVICE_CODE = 'GS004-CLASS-4'
STATUS_CONTROLLER = 'STATUS_CONTROLLER'


class Machine:
    """State of the simulated F2 Ultra."""

    def __init__(self, args):
        self.args = args
        self.lock = threading.RLock()
        self.sn = args.sn
        self.name = args.name
        self.firmware = args.firmware
        self.ip = args.host
        self.mode = 'P_IDLE'
        self.sub_mode = 0
        self.progress = 0.0
        self.line = 0
        self.total_lines = 0
        self.working = 0
        self.job = None          # path of the current job file
        self.job_lines = []
        self.paused = False
        self.cover_open = False
        self.usb_key = True
        self.estop = False
        self.focus_z = None      # laser head Z (mm); None = not homed/unknown
        self.config = {
            'workingMode': 0, 'gapCheck': True, 'beepEnable': True, 'flameAlarm': True,
            'flameLevelHLSelect': 0, 'fillLightBrightFront': 50, 'fillLightBrightBack': 50,
            'purifierTimeout': 0, 'purifierBeepEnable': False, 'autoSleepEnable': False,
            'laserTempAlarmEnable': True, 'mdMode': 0,
        }
        self.ws_clients = set()
        self.runner = None

    # ------------------------------------------------------------------ events
    def push(self, frame):
        data = json.dumps(frame, separators=(',', ':'))
        log('ws', '->', data)
        for c in list(self.ws_clients):
            c.send_text(data)
        if 'v2' in self.args.protocol:
            import f2sim_v2
            f2sim_v2.push(frame)

    def status_frame(self, typ, level=None, module=STATUS_CONTROLLER, info='working'):
        f = {'module': module, 'type': typ, 'info': info}
        if level:
            f = {'level': level, **f}
        self.push(f)

    # ------------------------------------------------------------------ job flow
    def load_job(self, path, lines):
        with self.lock:
            self.job, self.job_lines = path, lines
            self.total_lines = max(1, len(lines))
            self.progress, self.line, self.working = 0.0, 0, 0
            self.mode = 'P_WORK'
            self.status_frame('WORK_PREPARED')
        log('job', f'loaded {os.path.basename(path)} ({len(lines)} lines); '
                   f"waiting for the button press ('start' in the console)")
        if self.args.auto_start is not None:
            threading.Timer(self.args.auto_start, self.start).start()

    def start(self):
        with self.lock:
            if not self.job:
                log('job', 'no job loaded'); return
            if self.cover_open and self.config.get('gapCheck'):
                log('job', 'cover is open: refusing to start'); return
            if self.runner and self.runner.is_alive():
                if self.paused:
                    self.paused = False
                    self.mode = 'P_WORKING'
                    self.status_frame('WORK_STARTED')
                    log('job', 'resumed')
                return
            self.paused = False
            self.mode = 'P_WORKING'
            self.working = 1
            self.status_frame('WORK_STARTED')
            self.runner = threading.Thread(target=self._run, daemon=True)
            self.runner.start()
        log('job', 'started')

    def _run(self):
        duration = max(3.0, min(self.args.job_seconds, self.total_lines / 2000.0 + 3))
        step = 0.25
        t = 0.0
        while True:
            time.sleep(step)
            with self.lock:
                if self.job is None or self.working == 0:
                    return
                if self.paused:
                    continue
                t += step
                self.progress = min(100.0, round(t / duration * 100, 1))
                self.line = int(self.total_lines * self.progress / 100)
                if self.progress >= 100:
                    self.working = 0
                    self.mode = 'P_WORK_DONE'
                    self.status_frame('WORK_FINISHED')
                    log('job', 'finished')
                    threading.Timer(2.0, self._back_to_idle).start()
                    return

    def _back_to_idle(self):
        with self.lock:
            if self.mode == 'P_WORK_DONE':
                self.mode = 'P_IDLE'
                self.job = None

    def pause(self):
        with self.lock:
            if self.working and not self.paused:
                self.paused = True
                self.mode = 'P_WORK_PAUSE'
                self.status_frame('WORK_PAUSED')
                log('job', 'paused')

    def stop(self):
        with self.lock:
            if self.job:
                self.working = 0
                self.job = None
                self.paused = False
                self.mode = 'P_IDLE'
                self.status_frame('WORK_STOPED')
                log('job', 'stopped')

    def set_cover(self, is_open):
        with self.lock:
            self.cover_open = is_open
            for part in ('MCU', 'RK3562'):
                self.status_frame('OPEN' if is_open else 'CLOSE', level='notice', module='GAP', info=part)
            if is_open and self.working and not self.paused and self.config.get('gapCheck'):
                self.pause()


MACHINE = None
LOG_LOCK = threading.Lock()
LOG_FILE = None


def log(chan, *parts):
    line = time.strftime('%H:%M:%S') + f' [{chan}] ' + ' '.join(str(p) for p in parts)
    with LOG_LOCK:
        print(line, flush=True)
        if LOG_FILE:
            LOG_FILE.write(line + '\n'); LOG_FILE.flush()


# ---------------------------------------------------------------------- HTTP API
def ok(data=None, **extra):
    body = {'code': 0, 'msg': 'ok', 'result': 'ok'}
    if data is not None:
        body['data'] = data
    body.update(extra)
    return body


def machine_info(m):
    return {
        'deviceName': m.name, 'sn': m.sn, 'deviceSnCode': m.sn, 'deviceCode': DEVICE_CODE,
        'mac': '02:00:00:00:f2:01',
        'ip': {'wlan0-ip': m.ip, 'usb0-ip': '', 'eth0-0-ip': ''},
        'machineType': 0, 'machineSubType': 0, 'sku': '',
        'laserPower': [60, 40], 'laserType': 0,
        'firmware': {'package_version': m.firmware, 'master_h3_laserservice': m.firmware},
        'workTime': 0, 'workTimes': 0, 'standByTime': 0, 'gcodeFormat': [],
    }


def jbody(body):
    try:
        v = json.loads(body or b'{}')
        return v if isinstance(v, dict) else {}
    except ValueError:
        return {}


def route(method, path, query, body):
    """Return (status, content_type, payload) for a request."""
    m = MACHINE
    q = {k: v[-1] for k, v in query.items()}
    action = q.get('action', '')

    if path == '/system':
        if action == 'version_v2':
            return 200, 'json', {'package_version': m.firmware, 'machine_type': m.sn,
                                 'sn': m.sn, 'version': m.firmware, 'result': 'ok'}
        if action == 'version':
            return 200, 'json', {'version': m.firmware, 'sn': m.sn, 'result': 'ok'}
        if action == 'get_dev_name':
            return 200, 'json', {'name': m.name, 'result': 'ok'}
        return 200, 'json', ok({})

    if path == '/device/machineInfo':
        if method == 'POST':
            try:
                name = json.loads(body or b'{}').get('deviceName') or json.loads(body or b'{}').get('name')
                if name:
                    m.name = name; log('dev', 'renamed to', name)
            except ValueError:
                pass
            return 200, 'json', ok({})
        return 200, 'json', ok(machine_info(m))

    if path == '/device/runningStatus':
        return 200, 'json', ok({'curMode': {'mode': m.mode, 'desc': '', 'subMode': m.sub_mode}})

    if path == '/device/workingInfo':
        return 200, 'json', ok({'numOfflineWorking': 0, 'numOnlineWorking': 0,
                                '_localFileGoProcessing': 0, '_flashDriveGoProcessing': 0})

    if path == '/device/modeSwitch':
        try:
            mode = json.loads(body or b'{}').get('mode')
            if mode:
                m.mode = mode; log('dev', 'mode ->', mode)
        except ValueError:
            pass
        return 200, 'json', ok({})

    if path == '/processing/upload':
        return 200, 'json', handle_upload(q, body)
    if path == '/processing/progress':
        return 200, 'json', ok({'progress': m.progress, 'line': m.line, 'working': m.working})
    if path == '/processing/pause':
        m.pause(); return 200, 'json', ok({})
    if path == '/processing/stop':
        m.stop(); return 200, 'json', ok({})
    if path in ('/processing/start', '/processing/resume'):
        m.start(); return 200, 'json', ok({})

    if path == '/config/get':
        return 200, 'json', ok(dict(m.config))
    if path == '/config/set':
        try:
            kv = json.loads(body or b'{}').get('kv') or {}
            m.config.update(kv); log('cfg', 'set', kv)
        except ValueError:
            pass
        return 200, 'json', ok({})

    if path == '/peripheral/gap':
        st = 'on' if m.cover_open else 'off'
        return 200, 'json', ok({'stateRK3562': st, 'stateMCU': st})
    if path == '/peripheral/machine_lock':
        return 200, 'json', ok({'state': 'on' if m.usb_key else 'off'})
    if path == '/peripheral/smoking_fan':
        return 200, 'json', ok({'state': 'install'})
    if path == '/peripheral/emergency_stop':
        return 200, 'json', ok({'state': 'on' if m.estop else 'off'})

    if path == '/focus/control':
        data = jbody(body)
        action = data.get('action')
        if action == 'coord':
            # Z of the laser head. xTool Studio accepts it when Z == material thickness + 6 mm;
            # null (unknown, e.g. not homed) makes it skip that check.
            return 200, 'json', ok({'value': m.focus_z})
        if action == 'goTo' and data.get('z') is not None:
            try:
                m.focus_z = round(float(data['z']), 2)
                log('dev', f'laser head Z -> {m.focus_z} mm')
            except (TypeError, ValueError):
                pass
        threading.Timer(1.0, lambda: m.status_frame('FOCUS_FINISHED', level='notice', info='')).start()
        return 200, 'json', ok({'value': m.focus_z})

    if path == '/peripheral/laser_head':
        data = jbody(body)
        if data.get('action') == 'laser_ready':
            return 200, 'json', ok({'laserReady': not (m.estop or m.cover_open)})
        return 200, 'json', ok({})
    if path in ('/peripheral/ir_led', '/peripheral/fill_light', '/light', '/display/control',
                '/camera/resetFireRecord', '/processing/backup', '/net/set_wifi'):
        return 200, 'json', ok({})
    if path == '/peripheral/motion_control':
        delays = {k: 0 for k in ('openLaserDelay', 'closeLocationDelay', 'closeLaserDelay', 'cornerDelay',
                                 'jumpLocationDelay', 'jumpDistanceDelay', 'dotLocationFinish')}
        return 200, 'json', ok([{'type': 'red', 'para': dict(delays)}, {'type': 'blue', 'para': dict(delays)}])
    if path == '/processing/powerResume':
        return 200, 'json', ok({'state': 'off', 'enable': False})
    if path == '/processing/batch':
        return 200, 'json', ok({'state': 'off', 'mode': 0})
    if path == '/passthrough':
        # raw bytes for an internal module (uart485); there is no module to answer
        return 200, 'json', ok({'data_b64': ''})
    if path == '/file':
        # factory calibration files (camera, IR height measurement) only exist on a real machine
        log('http', f"calibration file '{q.get('filename')}' requested: not available in the simulator")
        return 404, 'json', {'code': 404, 'msg': 'file not found', 'result': 'failed'}

    if path == '/net/ifconfig':
        return 200, 'json', ok([{'iface': 'wlan0', 'ip': m.ip}])
    if path == '/net/get_ap_list':
        return 200, 'json', ok([{'ssid': 'F2-Simulator-WiFi', 'level': -40}])
    if path == '/alarm/getRecord':
        return 200, 'json', ok([])
    if path in ('/camera/fireRecord',):
        return 200, 'json', ok({'record': 0})
    if path == '/time/sync':
        return 200, 'json', ok({})

    return 200, 'json', ok({}, _unhandled=True)


def handle_upload(q, body):
    m = MACHINE
    gtype = q.get('gcodeType', 'processing')
    ftype = q.get('fileType', 'txt')
    stamp = time.strftime('%Y%m%d-%H%M%S')
    name = f'{stamp}-{gtype}.{ftype}'
    path = os.path.join(m.args.out, name)
    with open(path, 'wb') as f:
        f.write(body or b'')
    log('job', f'upload {gtype} ({ftype}), {len(body or b"")} bytes -> {path}')
    members = gcode_render.unpack_job(body or b'')
    if members:
        d = path + '.d'
        os.makedirs(d, exist_ok=True)
        for mname, mdata in members:
            safe = os.path.basename(mname)
            with open(os.path.join(d, safe), 'wb') as f:
                f.write(mdata)
            if safe.endswith('.gcode') and safe != 'motion.gcode':
                t = gcode_render.decode_job(mdata)
                if t:
                    svg, st = gcode_render.render_svg(t, title=safe)
                    with open(os.path.join(d, safe + '.svg'), 'w', encoding='utf-8') as f:
                        f.write(svg)
        log('job', f"archive contents: {', '.join(os.path.basename(n) for n, _ in members)} -> {d}")
    text = gcode_render.decode_job(body or b'')
    if text is None:
        log('job', 'job is not readable text; saved as-is (unknown container format)')
        lines = []
    else:
        lines = text.splitlines()
        with open(path + '.gcode', 'w', encoding='utf-8') as f:
            f.write(text)
        try:
            svg, stats = gcode_render.render_svg(text, title=f'{gtype} {stamp}')
            with open(path + '.svg', 'w', encoding='utf-8') as f:
                f.write(svg)
            log('job', f'drawn -> {path}.svg  ({stats})')
        except Exception as e:  # rendering must never break the API
            log('job', 'render failed:', repr(e))
    if gtype == 'frame':
        log('job', 'framing (walk border) running on the simulated machine')
        m.status_frame('WORK_STARTED')
    else:
        m.load_job(path, lines)
    return ok({})


class ApiHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'f2sim/0.1'

    def log_message(self, *a):
        pass

    def _handle(self, method):
        u = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(u.query)
        n = int(self.headers.get('Content-Length') or 0)
        body = self.rfile.read(n) if n else b''
        status, ctype, payload = route(method, u.path, query, body)
        short = body[:160].decode('utf-8', 'replace').replace('\n', ' ') if body and u.path != '/processing/upload' else (f'<{len(body)} bytes>' if body else '')
        mark = ' (UNHANDLED)' if isinstance(payload, dict) and payload.pop('_unhandled', False) else ''
        if u.path not in ('/device/runningStatus', '/processing/progress') or MACHINE.args.verbose:
            log('http', method, self.path, short, mark)
        data = json.dumps(payload).encode() if ctype == 'json' else payload
        self.send_response(status)
        self.send_header('Content-Type', 'application/json' if ctype == 'json' else ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self): self._handle('GET')
    def do_POST(self): self._handle('POST')
    def do_PUT(self): self._handle('PUT')
    def do_DELETE(self): self._handle('DELETE')

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, PUT, DELETE, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', '*')
        self.send_header('Content-Length', '0')
        self.end_headers()


class CameraHandler(ApiHandler):
    def _handle(self, method):
        u = urllib.parse.urlsplit(self.path)
        log('cam', method, self.path)
        if u.path.startswith('/snap'):
            data, ctype = test_image(), 'image/png'
        else:
            data, ctype = json.dumps(ok({})).encode(), 'application/json'
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


_IMG = None


def test_image(w=640, h=480):
    """A grey grid 'camera picture' as PNG."""
    global _IMG
    if _IMG:
        return _IMG
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        for x in range(w):
            v = 70 if (x % 40 == 0 or y % 40 == 0) else 200
            raw += bytes((v, v, v))

    def chunk(t, d):
        return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
    _IMG = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(bytes(raw), 6)) + chunk(b'IEND', b''))
    return _IMG


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


# ---------------------------------------------------------------------- WebSocket
class WsClient:
    def __init__(self, conn, addr, path):
        self.conn, self.addr, self.path = conn, addr, path
        self.wlock = threading.Lock()

    def send_frame(self, opcode, payload):
        hdr = bytearray([0x80 | opcode])
        n = len(payload)
        if n < 126:
            hdr.append(n)
        elif n < 65536:
            hdr.append(126); hdr += struct.pack('>H', n)
        else:
            hdr.append(127); hdr += struct.pack('>Q', n)
        try:
            with self.wlock:
                self.conn.sendall(bytes(hdr) + payload)
        except OSError:
            MACHINE.ws_clients.discard(self)

    def send_text(self, s):
        self.send_frame(0x1, s.encode())

    def recv_exact(self, n):
        buf = b''
        while len(buf) < n:
            c = self.conn.recv(n - len(buf))
            if not c:
                raise ConnectionError
            buf += c
        return buf

    def serve(self):
        while True:
            b1, b2 = self.recv_exact(2)
            op = b1 & 0x0F
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack('>H', self.recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack('>Q', self.recv_exact(8))[0]
            mask = self.recv_exact(4) if b2 & 0x80 else b'\0\0\0\0'
            data = bytes(c ^ mask[i % 4] for i, c in enumerate(self.recv_exact(n)))
            if op == 0x8:
                self.send_frame(0x8, data[:2]); return
            if op == 0x9:
                self.send_frame(0xA, data); continue
            if op in (0x1, 0x2):
                self.on_message(data)

    def on_message(self, data):
        text = data.decode('utf-8', 'replace')
        if text.strip() == 'ping' or '"ping"' in text:
            self.send_text('pong')
            if MACHINE.args.verbose:
                log('ws', '<- ping')
            return
        log('ws', '<-', text[:300])


def ws_server(host, port):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((host, port))
    srv.listen(16)
    while True:
        conn, addr = srv.accept()
        threading.Thread(target=ws_handshake, args=(conn, addr), daemon=True).start()


def ws_handshake(conn, addr):
    try:
        req = b''
        while b'\r\n\r\n' not in req:
            c = conn.recv(4096)
            if not c:
                return
            req += c
        lines = req.decode('latin-1').split('\r\n')
        path = lines[0].split(' ')[1] if ' ' in lines[0] else '/'
        headers = {l.split(':', 1)[0].strip().lower(): l.split(':', 1)[1].strip() for l in lines[1:] if ':' in l}
        key = headers.get('sec-websocket-key')
        if not key:
            conn.sendall(b'HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n'); return
        accept = base64.b64encode(hashlib.sha1((key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
        resp = ('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                f'Sec-WebSocket-Accept: {accept}\r\n\r\n')
        conn.sendall(resp.encode())
        client = WsClient(conn, addr, path)
        MACHINE.ws_clients.add(client)
        log('ws', 'client connected', path)
        client.serve()
    except (ConnectionError, OSError):
        pass
    finally:
        MACHINE.ws_clients = {c for c in MACHINE.ws_clients if c.conn is not conn}
        try: conn.close()
        except OSError: pass
        log('ws', 'client disconnected')


# ---------------------------------------------------------------------- console
HELP = """commands:
  start | pause | stop          press the machine button / pause / cancel the job
  cover open | cover close      open/close the lid (pauses a running job)
  usbkey on | usbkey off        insert/remove the safety key
  estop on | estop off          emergency stop
  z <mm> | z none               set the laser head height (thickness + 6 = in focus)
  pair                          press the button on the machine to accept pairing (V2, --pairing button)
  status                        show machine state
  send <json>                   push a raw frame on the WebSocket
  quit"""


def console(m):
    print(HELP)
    for raw in sys.stdin:
        cmd = raw.strip().split(maxsplit=1)
        if not cmd:
            continue
        c, arg = cmd[0].lower(), (cmd[1] if len(cmd) > 1 else '')
        if c == 'start': m.start()
        elif c == 'pause': m.pause()
        elif c == 'stop': m.stop()
        elif c == 'cover': m.set_cover(arg == 'open')
        elif c == 'usbkey':
            m.usb_key = arg == 'on'
            m.status_frame('CLOSE' if m.usb_key else 'OPEN', level='notice', module='MACHINE_LOCK', info='')
        elif c == 'estop':
            m.estop = arg == 'on'
            m.status_frame('EMERGENCY_STOP' if m.estop else 'EMERGENCY_STOP_RELEASE', level='warning',
                           module='EMERGENCY_STOP', info='')
        elif c == 'z':
            try:
                m.focus_z = None if arg in ('', 'none') else float(arg)
                log('dev', f'laser head Z -> {m.focus_z}')
            except ValueError:
                print('usage: z <mm> | z none')
        elif c == 'pair':
            import f2sim_v2
            f2sim_v2.press_button()
        elif c == 'status':
            print(json.dumps({'mode': m.mode, 'progress': m.progress, 'job': m.job, 'paused': m.paused,
                              'cover_open': m.cover_open, 'focus_z': m.focus_z, 'usb_key': m.usb_key, 'estop': m.estop,
                              'ws_clients': len(m.ws_clients)}, indent=1))
        elif c == 'send':
            try: m.push(json.loads(arg))
            except ValueError as e: print('bad json:', e)
        elif c in ('quit', 'exit'): os._exit(0)
        else: print(HELP)


def main():
    global MACHINE, LOG_FILE
    ap = argparse.ArgumentParser(description='xTool F2 Ultra simulator')
    ap.add_argument('--host', default='127.0.0.2', help='address to listen on (default 127.0.0.2)')
    ap.add_argument('--out', default='f2sim-out', help='directory for uploaded jobs and drawings')
    ap.add_argument('--sn', default='SIMGS004C4000000001', help='serial number to report')
    ap.add_argument('--name', default='F2 Ultra Simulator')
    ap.add_argument('--firmware', default='V40.54.012',
                    help='firmware version; the middle number (54) identifies the F2 Ultra')
    ap.add_argument('--auto-start', type=float, metavar='SEC',
                    help='press the start button automatically SEC seconds after an upload')
    ap.add_argument('--job-seconds', type=float, default=20, help='max simulated job duration')
    ap.add_argument('--protocol', choices=('v2', 'v1', 'both'), default='v2',
                    help='machine protocol: v2 (current firmware, default), v1 (legacy) or both')
    ap.add_argument('--pairing', choices=('auto', 'button'), default='auto',
                    help="V2 pairing: accept at once, or wait for 'pair' in the console (like the real button)")
    ap.add_argument('--no-console', action='store_true', help='do not read commands from stdin')
    ap.add_argument('-v', '--verbose', action='store_true', help='also log polling and heartbeats')
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    args.out = os.path.abspath(args.out)
    LOG_FILE = open(os.path.join(args.out, 'f2sim.log'), 'a', encoding='utf-8')
    MACHINE = Machine(args)

    servers, ports = [], ['camera 8329']
    try:
        servers.append(ThreadingHTTPServer((args.host, 8329), CameraHandler))
        # HTTP 8080 is also used by V2: the app reads /system?action=version_v2 there
        servers.append(ThreadingHTTPServer((args.host, 8080), ApiHandler))
        ports.insert(0, 'HTTP 8080')
        if args.protocol in ('v1', 'both'):
            threading.Thread(target=ws_server, args=(args.host, 8081), daemon=True).start()
            ports.insert(0, 'V1: WebSocket 8081')
    except OSError as e:
        sys.exit(f'cannot listen on {args.host}: {e}')
    for srv in servers:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    if args.protocol in ('v2', 'both'):
        import f2sim_v2
        f2sim_v2.start(sys.modules[__name__], MACHINE, args)
        ports.insert(0, f'V2: UDP {"/".join(map(str, f2sim_v2.UDP_PORTS))} + WSS {f2sim_v2.WSS_PORT}')
    log('sim', f'F2 Ultra simulator "{args.name}" (SN {args.sn}, firmware {args.firmware})')
    log('sim', f'listening on {args.host}: {", ".join(ports)}; output in {args.out}')
    log('sim', f'xTool Studio: connect device -> IP connection -> {args.host}')
    if args.no_console or not sys.stdin.isatty():
        while True:
            time.sleep(3600)
    console(MACHINE)


if __name__ == '__main__':
    main()
