"""Protocol V2 for the F2 Ultra simulator (see f2sim.py).

What xTool Studio does with a V2 machine, as read from its own code:

* Discovery: encrypted UDP. The app sends {"type":"deviceFind","method":"request",...}, encrypted with
  AES-256-CBC (key PRIMARY_KEY, IV in front), to UDP 25353/25454 of the IP you type (IP connection) or
  to multicast groups. The machine answers with {"type":"deviceFind","method":"response","data":{...}},
  encrypted with COMMON_KEY, from the same IP address.
* Connection: three WebSockets over TLS on port 28900, all with the same id:
  /websocket?id=<uuid>&function=instruction | file_stream | media_stream
* Every WebSocket message is a binary frame:  BA BE | len (3 bytes) | type | crc16(body) | crc16(header[0:8]) | body
  type 4 = JSON, 33 = file transfer, 34 = media; bit 7 of type set = no body CRC. CRC-16/ARC, big-endian.
* JSON requests: {"type":"request","method":"GET","url":"/v1/...","params":{},"data":{},"transactionId":n}
  answered with {"type":"response","transactionId":n,"code":0,"data":{...}}.
  Heartbeat = GET /v1/user/ping with transactionId 65510. Status pushes are the same JSON objects as V1
  ({"module":"STATUS_CONTROLLER","type":"WORK_STARTED",...}).
* Pairing: first request GET /v1/user/parity {userID, userKey, token}. code 0 + {token, sessionToken} = paired;
  406 = "press the button on the machine", after which the app polls GET /v1/user/auth-status.
* File transfer (machine-driven): PUT /v1/filetransfer/upload {filename, filesize, digestdata (MD5), channel,
  packetsize} -> machine sends FILE_REQUEST [01, channel, offset(5), window(3)] on the file channel, the app
  answers with FILE_DATA [81, channel, offset(5), data...]; when complete the machine sends
  {"url":"/v1/filetransfer/finish","data":{"code":0,"channel":n}}. Downloads work the other way round.
  A job is then started with PUT /v1/processing/upload/config {fileType:"xf", autoStart}.
"""
import base64, hashlib, json, os, secrets, socket, ssl, struct, subprocess, threading, time, urllib.parse, uuid

PRIMARY_KEY = b'makeblockmakeblockmakeblock-2025'   # app -> machine
COMMON_KEY = b'makeblocsdbfjssjkkejqbcsdjfbqlla'    # machine -> app
UDP_PORTS = (25353, 25454)
WSS_PORT = 28900
PING_TID = 65510
T_JSON, T_FILE, T_MEDIA = 4, 33, 34
FILE_REQUEST, FILE_DATA, FILE_PING, FILE_PONG = 0x01, 0x81, 0x02, 0x82
WINDOW = 1024 * 1024

sim = None        # the f2sim module (set by start())
M = None          # the Machine
QUIET = {'/v1/user/ping', '/v1/device/runtime-infos', '/v1/processing/progress'}


def log(*parts):
    sim.log('v2', *parts)


# ---------------------------------------------------------------------- framing
def _crc16_table():
    t = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0xA001 if c & 1 else c >> 1
        t.append(c)
    return t


_CRC = _crc16_table()


def crc16(data):
    c = 0
    for b in data:
        c = _CRC[(c ^ b) & 0xFF] ^ (c >> 8)
    return c


def encode_frame(body, ptype=T_JSON, body_crc=True):
    if isinstance(body, str):
        body = body.encode()
    hdr = bytearray(b'\xba\xbe') + len(body).to_bytes(3, 'big')
    hdr.append((ptype & 0x7F) | (0 if body_crc else 0x80))
    hdr += (crc16(body) if body_crc else 0).to_bytes(2, 'big')
    hdr += crc16(hdr[:8]).to_bytes(2, 'big')
    return bytes(hdr) + body


def decode_frames(buf):
    """Split a bytearray into complete frames. Returns ([(type, body)], rest)."""
    out, i = [], 0
    while i + 10 <= len(buf):
        if buf[i] != 0xBA or buf[i + 1] != 0xBE:
            i += 1; continue
        n = int.from_bytes(buf[i + 2:i + 5], 'big')
        if i + 10 + n > len(buf):
            break
        if crc16(buf[i:i + 8]) != int.from_bytes(buf[i + 8:i + 10], 'big'):
            i += 1; continue
        t = buf[i + 5]
        body = bytes(buf[i + 10:i + 10 + n])
        if not (t & 0x80) and t & 0x7F != T_MEDIA and crc16(body) != int.from_bytes(buf[i + 6:i + 8], 'big'):
            i += 1; continue
        out.append((t & 0x7F, body))
        i += 10 + n
    return out, buf[i:]


# ---------------------------------------------------------------------- AES (via the openssl command)
def _openssl(args, data):
    r = subprocess.run(['openssl', 'enc', '-aes-256-cbc'] + args, input=data, capture_output=True)
    if r.returncode != 0:
        raise ValueError(r.stderr.decode(errors='replace').strip())
    return r.stdout


def aes_decrypt(blob, key):
    if len(blob) < 32:
        raise ValueError('too short')
    return _openssl(['-d', '-K', key.ljust(32, b'\0')[:32].hex(), '-iv', blob[:16].hex()], blob[16:])


def aes_encrypt(data, key):
    iv = secrets.token_bytes(16)
    return iv + _openssl(['-K', key.ljust(32, b'\0')[:32].hex(), '-iv', iv.hex()], data)


# ---------------------------------------------------------------------- discovery
def device_id():
    return str(uuid.uuid5(uuid.NAMESPACE_OID, 'f2sim-' + M.sn))


def udp_responder(host, port):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind((host, port))
    except OSError as e:
        log(f'cannot listen on UDP {host}:{port}: {e}'); return
    while True:
        pkt, addr = s.recvfrom(65535)
        try:
            req = json.loads(aes_decrypt(pkt, PRIMARY_KEY))
        except (ValueError, UnicodeDecodeError) as e:
            log(f'UDP {port}: undecodable packet from {addr[0]} ({e})'); continue
        if req.get('type') != 'deviceFind' or req.get('method') != 'request':
            log('UDP: ignored', req); continue
        d = req.get('data') or {}
        resp = {'type': 'deviceFind', 'method': 'response', 'data': {
            'requestId': d.get('requestId'), 'ip': M.ip, 'deviceIp': M.ip, 'deviceName': M.name,
            'version': '1.0', 'deviceCode': sim.DEVICE_CODE, 'deviceId': device_id(), 'deviceSn': M.sn,
            'netType': 'WIFI', 'firmwareVersion': M.firmware, 'platformVersion': '', 'wifiSignal': -40,
            'key': COMMON_KEY.decode()}}
        key = (d.get('key') or COMMON_KEY.decode()).encode()
        s.sendto(aes_encrypt(json.dumps(resp).encode(), key), addr)
        log(f'discovery request from {addr[0]}:{addr[1]} (port {port}) -> answered')


# ---------------------------------------------------------------------- sessions
class Session:
    def __init__(self, sid):
        self.sid = sid
        self.main = self.file = self.media = None
        self.uploads = {}       # channel -> Upload
        self.downloads = {}     # channel -> bytes


SESSIONS = {}
SLOCK = threading.Lock()
LAST_UPLOAD = {}                # filename -> bytes
PAIR = {'tokens': set(), 'pressed': False, 'file': None}


def load_tokens(out):
    PAIR['file'] = os.path.join(out, 'v2-pairing-tokens.json')
    try:
        with open(PAIR['file']) as f:
            PAIR['tokens'] = set(json.load(f))
    except (OSError, ValueError):
        pass


def new_token():
    t = secrets.token_hex(16)
    PAIR['tokens'].add(t)
    try:
        with open(PAIR['file'], 'w') as f:
            json.dump(sorted(PAIR['tokens']), f)
    except OSError:
        pass
    return t


def press_button():
    PAIR['pressed'] = True
    log('pairing button pressed on the machine')


class Upload:
    def __init__(self, d):
        self.name = os.path.basename(str(d.get('filename') or d.get('fileName') or 'upload.bin'))
        self.size = int(d.get('filesize') or 0)
        self.md5 = (d.get('digestdata') or '').lower()
        self.channel = int(d.get('channel') or 0)
        self.buf = bytearray(self.size)
        self.got = 0
        self.window_end = 0


def make_conn_class():
    class V2Conn(sim.WsClient):
        def __init__(self, conn, addr, path, sess, func):
            super().__init__(conn, addr, path)
            self.sess, self.func = sess, func
            self.buf = bytearray()

        def send_raw(self, body, ptype, body_crc=True):
            self.send_frame(0x2, encode_frame(body, ptype, body_crc))

        def send_json(self, obj):
            self.send_raw(json.dumps(obj, separators=(',', ':')), T_JSON)

        def on_message(self, data):
            self.buf += data
            frames, rest = decode_frames(self.buf)
            self.buf = bytearray(rest)
            for ptype, body in frames:
                try:
                    if ptype == T_JSON:
                        self.on_json(json.loads(body))
                    elif ptype == T_FILE:
                        self.on_file(body)
                except Exception as e:  # a bad message must not kill the connection
                    log(f'error handling {self.func} frame: {e!r}')

        # --------------------------------------------------------- JSON
        def on_json(self, msg):
            # the app's requests carry url + transactionId; "type":"request" is optional
            if msg.get('type') == 'response' or 'url' not in msg:
                log(f'<- ({self.func})', json.dumps(msg)[:300]); return
            url, method = msg.get('url', ''), msg.get('method', 'GET')
            params, data = msg.get('params') or {}, msg.get('data') or {}
            tid = msg.get('transactionId')
            code, out = handle_request(self, method, url, params, data)
            resp = {'type': 'response', 'transactionId': tid, 'code': code, 'url': url}
            if code == 0:
                resp['data'] = out if out is not None else {}
            else:
                resp['message'] = (out or {}).get('message', 'error') if isinstance(out, dict) else str(out)
                resp['data'] = out if isinstance(out, dict) else {}
            if url not in QUIET or M.args.verbose:
                short = json.dumps({'params': params, 'data': data})[:200]
                mark = ' (UNHANDLED)' if isinstance(out, dict) and out.pop('_unhandled', False) else ''
                log(f'<- {method} {url} {short} -> code {code}{mark}')
            self.send_json(resp)
            after = getattr(self, '_after', None)
            if after:
                self._after = None
                after()

        # --------------------------------------------------------- file channel
        def on_file(self, body):
            if not body:
                return
            kind = body[0]
            if kind == FILE_PING and len(body) == 1:
                self.send_raw(bytes([FILE_PONG]), T_FILE); return
            if kind == FILE_DATA and len(body) >= 7:
                ch, off = body[1], int.from_bytes(body[2:7], 'big')
                up = self.sess.uploads.get(ch)
                if not up:
                    log(f'file data for unknown channel {ch}'); return
                chunk = body[7:]
                up.buf[off:off + len(chunk)] = chunk
                up.got += len(chunk)
                if up.got >= up.size:
                    finish_upload(self.sess, up)
                elif off + len(chunk) >= up.window_end:
                    request_window(self.sess, up)
                return
            if kind == FILE_REQUEST and len(body) >= 10:
                ch, off, win = body[1], int.from_bytes(body[2:7], 'big'), int.from_bytes(body[7:10], 'big')
                blob = self.sess.downloads.get(ch)
                if blob is None:
                    log(f'file request for unknown channel {ch}'); return
                end = min(len(blob), off + win)
                step = 64 * 1024
                for p in range(off, end, step):
                    piece = blob[p:min(end, p + step)]
                    self.send_raw(bytes([FILE_DATA, ch]) + p.to_bytes(5, 'big') + piece, T_FILE, False)
                return
            log(f'unknown file-channel packet type {kind:#x}')
    return V2Conn


def file_conn(sess):
    return sess.file or sess.main


def request_window(sess, up):
    win = min(WINDOW, up.size - up.got)
    up.window_end = up.got + win
    pkt = bytes([FILE_REQUEST, up.channel]) + up.got.to_bytes(5, 'big') + win.to_bytes(3, 'big')
    file_conn(sess).send_raw(pkt, T_FILE)


def finish_upload(sess, up):
    sess.uploads.pop(up.channel, None)
    data = bytes(up.buf)
    md5 = hashlib.md5(data).hexdigest()
    ok = not up.md5 or up.md5 == md5
    log(f'file received: {up.name}, {up.size} bytes, MD5 {"ok" if ok else "MISMATCH"}')
    if ok:
        LAST_UPLOAD['last'] = (up.name, data)
    msg = {'type': 'request', 'method': 'PUT', 'url': '/v1/filetransfer/finish',
           'data': {'code': 0 if ok else -2, 'channel': up.channel,
                    'message': 'ok' if ok else 'md5 mismatch'}}
    file_conn(sess).send_json(msg)


# ---------------------------------------------------------------------- request handling
def v1(method, path, query=None, body=None):
    """Ask the V1 route of the simulator, return its 'data' part."""
    q = {k: [str(v)] for k, v in (query or {}).items()}
    raw = json.dumps(body).encode() if body is not None else b''
    status, _, payload = sim.route(method, path, q, raw)
    if status != 200 or not isinstance(payload, dict):
        return 404, {'message': 'not found'}
    if payload.get('_unhandled'):
        return 0, {'_unhandled': True}
    return 0, payload.get('data', {k: v for k, v in payload.items() if k not in ('code', 'msg', 'result')})


def handle_request(conn, method, url, params, data):
    m, sess = M, conn.sess
    path = url.split('?')[0]

    if path == '/v1/user/ping':
        return 0, {}
    if path == '/v1/user/parity':
        token = data.get('token') or ''
        if M.args.pairing == 'auto' or token in PAIR['tokens']:
            log('pairing: accepted' + (' (known token)' if token in PAIR['tokens'] else ''))
            return 0, {'token': token if token in PAIR['tokens'] else new_token(),
                       'sessionToken': secrets.token_hex(8)}
        PAIR['pressed'] = False
        log("pairing: the app waits for the button on the machine -> type 'pair' in the console")
        return 406, {'message': 'need button press'}
    if path == '/v1/user/auth-status':
        if PAIR['pressed']:
            PAIR['pressed'] = False
            return 0, {'token': new_token(), 'sessionToken': secrets.token_hex(8)}
        return 202, {'message': 'waiting for button press'}

    if path == '/v1/device/machineInfo':
        if method == 'PUT':
            return v1('POST', '/device/machineInfo', body=data)
        info = sim.machine_info(m)
        info['deviceId'] = device_id()
        return 0, info
    if path == '/v1/device/runtime-infos':
        return v1('GET', '/device/runningStatus')
    if path == '/v1/device/statistics':
        return v1('GET', '/device/workingInfo')
    if path == '/v1/device/mode':
        return v1('POST', '/device/modeSwitch', body=data)
    if path == '/v1/device/configs':
        if method == 'GET':
            return 0, dict(m.config)
        kv = data.get('kv') if isinstance(data.get('kv'), dict) else {
            k: v for k, v in data.items() if k not in ('alias', 'type')}
        m.config.update(kv); sim.log('cfg', 'set', kv)
        return 0, {}
    if path in ('/v1/device/alarms',):
        return 0, []

    if path == '/v1/processing/state':
        action = params.get('action') or data.get('action')
        {'start': m.start, 'resume': m.start, 'pause': m.pause, 'stop': m.stop}.get(action, lambda: None)()
        return 0, {}
    if path == '/v1/processing/progress':
        return v1('GET', '/processing/progress')
    if path == '/v1/processing/upload/config':
        last = LAST_UPLOAD.pop('last', None)
        if not last:
            return 404, {'message': 'no file uploaded'}
        name, blob = last
        ftype = str(data.get('fileType') or name.rsplit('.', 1)[-1])
        sim.handle_upload({'gcodeType': 'processing', 'fileType': ftype}, blob)
        if data.get('autoStart'):
            conn._after = m.start
        return 0, {}
    if path == '/v1/processing/frame/replace':
        last = LAST_UPLOAD.pop('last', None)
        if last:
            sim.handle_upload({'gcodeType': 'frame', 'fileType': 'gcode'}, last[1])
        return 0, {}
    if path == '/v1/processing/powerResume':
        return v1('POST', '/processing/powerResume')
    if path == '/v1/processing/batch':
        return v1('POST', '/processing/batch')

    if path == '/v1/peripheral/param':
        typ = params.get('type') or data.get('type') or ''
        if method == 'GET':
            return v1('POST', '/peripheral/' + typ, body=data)
        return 0, {}
    if path == '/v1/laser-head/parameter':
        if method == 'GET':
            return 0, {'laserReady': not (m.estop or m.cover_open)}
        return 0, {}
    if path == '/v1/laser-head/focus/control':
        return v1('POST', '/focus/control', body=data)
    if path == '/v1/laser-head/focus/parameter':
        if (data.get('action') or params.get('action')) == 'coord':
            # null = unknown height: the app then skips its "thickness + 6 mm" check
            return 0, {'value': m.focus_z}
        return 0, {}
    if path == '/v1/parts/control':
        return v1('POST', '/passthrough', body=data)
    if path == '/v1/motion_control/paramter':
        return v1('POST', '/peripheral/motion_control')

    if path == '/v1/filetransfer/upload':
        up = Upload(data)
        sess.uploads[up.channel] = up
        log(f'file upload starting: {up.name}, {up.size} bytes, channel {up.channel}')
        if up.size == 0:
            conn._after = lambda: finish_upload(sess, up)
        else:
            conn._after = lambda: request_window(sess, up)
        return 0, {'packetsize': int(data.get('packetsize') or WINDOW)}
    if path == '/v1/filetransfer/download':
        name = os.path.basename(str(data.get('filename') or ''))
        blob = sim.test_image() if name.startswith('snap') else None
        if blob is None:
            log(f"file '{name}' requested: not available in the simulator (calibration data only exists on a real machine)")
            return 404, {'message': 'file not found'}
        ch = int(data.get('channel') or 0)
        sess.downloads[ch] = blob
        return 0, {'filesize': len(blob), 'digesttype': 1, 'digestdata': hashlib.md5(blob).hexdigest(),
                   'packetsize': int(data.get('packetsize') or WINDOW)}
    if path == '/v1/filetransfer/finish':
        sess.downloads.pop(int(data.get('channel') or 0), None)
        sess.uploads.pop(int(data.get('channel') or 0), None)
        return 0, {}

    if path == '/v1/camera/snap':
        return 0, {'filename': 'snap.png'}
    if path == '/v1/wifi/interfaces':
        return 0, [{'iface': 'wlan0', 'ip': m.ip}]
    if path == '/v1/wifi/connected-ssid':
        return 0, {'ssid': 'F2-Simulator-WiFi'}
    if path == '/v1/wifi/ap-list':
        return 0, [{'ssid': 'F2-Simulator-WiFi', 'level': -40}]
    if path == '/v1/net/wifi_signal_strength':
        return 0, {'wifi_signal_strength': -40}
    if path in ('/v1/display/control', '/v1/camera/fire-record/clear', '/v1/device/bind', '/v1/env/domain',
                '/v1/file-backups', '/v1/camera', '/v1/cnc/cmd', '/v1/wifi/credentials'):
        return 0, {}
    if path == '/v1/camera/fire-record':
        return 0, {'path': ''}
    return 0, {'_unhandled': True}


# ---------------------------------------------------------------------- TLS WebSocket server
def make_cert(out):
    crt, key = os.path.join(out, 'f2sim-v2-cert.pem'), os.path.join(out, 'f2sim-v2-key.pem')
    if not (os.path.exists(crt) and os.path.exists(key)):
        r = subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', key,
                            '-out', crt, '-days', '3650', '-subj', '/CN=f2sim'], capture_output=True)
        if r.returncode != 0:
            raise SystemExit('openssl could not create a certificate: ' + r.stderr.decode(errors='replace'))
    return crt, key


def wss_server(host, port, out):
    crt, key = make_cert(out)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(crt, key)
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((host, port))
    srv.listen(16)
    conn_cls = make_conn_class()
    while True:
        raw, addr = srv.accept()
        threading.Thread(target=serve_conn, args=(ctx, raw, addr, conn_cls), daemon=True).start()


def serve_conn(ctx, raw, addr, conn_cls):
    conn = sess = client = None
    try:
        raw.settimeout(10)
        conn = ctx.wrap_socket(raw, server_side=True)
        conn.settimeout(None)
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
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(path).query))
        sid, func = q.get('id', '?'), q.get('function', 'instruction')
        accept = base64.b64encode(hashlib.sha1((key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
        conn.sendall(('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                      f'Sec-WebSocket-Accept: {accept}\r\n\r\n').encode())
        with SLOCK:
            sess = SESSIONS.setdefault(sid, Session(sid))
        client = conn_cls(conn, addr, path, sess, func)
        if func == 'file_stream':
            sess.file = client
        elif func == 'media_stream':
            sess.media = client
        else:
            sess.main = client
        log(f'{func} channel connected (session {sid[:8]})')
        client.serve()
    except (ConnectionError, OSError, ssl.SSLError) as e:
        if not isinstance(e, ConnectionError):
            log('connection error:', repr(e))
    finally:
        if sess and client:
            for attr in ('main', 'file', 'media'):
                if getattr(sess, attr) is client:
                    setattr(sess, attr, None)
            log(f'{client.func} channel closed (session {sess.sid[:8]})')
            with SLOCK:
                if not (sess.main or sess.file or sess.media):
                    SESSIONS.pop(sess.sid, None)
        try:
            (conn or raw).close()
        except OSError:
            pass


def push(frame):
    """Send a status object to every connected V2 app."""
    body = json.dumps(frame, separators=(',', ':'))
    for sess in list(SESSIONS.values()):
        if sess.main:
            sess.main.send_raw(body, T_JSON)


def start(sim_module, machine, args):
    global sim, M
    sim, M = sim_module, machine
    load_tokens(args.out)
    for port in UDP_PORTS:
        threading.Thread(target=udp_responder, args=(args.host, port), daemon=True).start()
    threading.Thread(target=wss_server, args=(args.host, WSS_PORT, args.out), daemon=True).start()
